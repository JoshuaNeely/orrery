/**
 * A flight track (sim/track.py) held in the browser: the exact recorded rows of a window
 * around the time shown, interpolated within one step. Positions are inertial relative to
 * the central body; `pfix` rotates them into the Earth-fixed frame the simulation modelled.
 */
import type { AccessEvent } from '@/api/types'
import {
  apply,
  hermite,
  hermiteVelocity,
  lerpRotation,
  mrpToQuat,
  quatToDcm,
  slerp,
  type Mat3,
  type Vec3,
} from './math'

export interface TrackStation {
  name: string
  lat_deg: number
  lon_deg: number
  alt_m: number
  min_elevation_deg: number
}

/** A camera on a spacecraft: its boresight in that spacecraft's body frame. */
export interface TrackCamera {
  name: string
  /** Index into `spacecraft`. */
  spacecraft: number
  boresight_B: [number, number, number]
  fov_rad: number
}

export interface TrackHeader {
  format: string
  version: number
  scenario: string
  central_body: string
  radius_m: number
  epoch: string | null
  /** The simulation's dynamics step: one row each. */
  dt_s: number
  /** Set when the track holds samples this many seconds apart rather than every step. */
  sampled_s?: number
  spacecraft: string[]
  stations: TrackStation[]
  cameras?: TrackCamera[]
  /** Whether the rows carry the Moon. */
  moon: boolean
  row: { width: number; leading: number; per_spacecraft: number }
}

/** One spacecraft's interpolated state. */
export interface SpacecraftState {
  /** Inertial position and velocity, relative to the central body [m, m/s]. */
  r: Vec3
  v: Vec3
  /** [BN]: maps inertial vectors into the body frame. */
  dcm: Mat3
}

/** The most row bytes the browser holds; rows far from the time shown go first. */
export const HELD_BYTES = 64 << 20

export class Track {
  /** The recorded time span of the whole flight; it grows while a run flies. */
  span: [number, number] | null = null
  private data: Float64Array = new Float64Array(0)
  /** Rows held; `data` has room for more so appending rarely copies. */
  private n = 0
  private events: AccessEvent[] = []
  readonly width: number

  constructor(readonly header: TrackHeader) {
    this.width = header.row.width
  }

  get start(): number | null {
    return this.span ? this.span[0] : null
  }

  get end(): number | null {
    return this.span ? this.span[1] : null
  }

  /** Rows held. */
  get held(): number {
    return this.n
  }

  get heldStart(): number | null {
    return this.n ? this.data[0] : null
  }

  get heldEnd(): number | null {
    return this.n ? this.data[(this.n - 1) * this.width] : null
  }

  /** Whether the held rows bracket `t`, so every value at `t` comes from recorded steps. */
  holds(t: number): boolean {
    return this.n > 0 && t >= this.data[0] - 1e-9 && t <= this.data[(this.n - 1) * this.width] + 1e-9
  }

  /** Sim time of held row `i`. */
  rowTime(i: number): number {
    return this.data[i * this.width]
  }

  /** The most rows the browser keeps for this track's row width. */
  get capacity(): number {
    return Math.max(64, Math.floor(HELD_BYTES / (8 * this.width)))
  }

  /**
   * Add `count` rows from `values`. Rows joining or overlapping the held window merge into
   * it; a window apart from it replaces it. The rows nearest `near` stay within capacity.
   */
  addRows(values: Float64Array, count: number, near: number): void {
    if (!count) return
    const w = this.width
    const a = values[0]
    const b = values[(count - 1) * w]
    const gap = 1.5 * (this.header.sampled_s ?? this.header.dt_s)
    const held = this.n > 0
    if (held && a >= this.heldStart! && a <= this.heldEnd! + gap && b > this.heldEnd!) {
      // Appending after the held rows, the usual case in playback: no copy of what is held.
      const last = this.heldEnd!
      let first = 0
      while (first < count && values[first * w] <= last) first++
      this.reserve(this.n + count - first)
      this.data.set(values.subarray(first * w, count * w), this.n * w)
      this.n += count - first
    } else if (held && a <= this.heldEnd! + gap && b >= this.heldStart! - gap) {
      const before = this.index(a) + (this.rowTime(this.index(a)) < a ? 1 : 0)
      let after = this.index(b)
      if (this.rowTime(after) <= b) after++
      const head = this.data.subarray(0, before * w)
      const tail = this.data.subarray(after * w, this.n * w)
      const merged = new Float64Array(head.length + count * w + tail.length)
      merged.set(head, 0)
      merged.set(values.subarray(0, count * w), head.length)
      merged.set(tail, head.length + count * w)
      this.data = merged
      this.n = merged.length / w
    } else {
      this.data = values.slice(0, count * w)
      this.n = count
    }
    const cap = this.capacity
    if (this.n > cap) {
      const at = this.index(near)
      const keep = Math.min(Math.max(0, at - Math.floor(cap * 0.3)), this.n - cap)
      this.data.copyWithin(0, keep * w, (keep + cap) * w)
      this.n = cap
    }
  }

  /** Make room for `rows` rows, growing by half so appends stay cheap. */
  private reserve(rows: number): void {
    const w = this.width
    if (rows * w <= this.data.length) return
    const room = Math.min(Math.max(rows, Math.ceil((this.data.length / w) * 1.5), 1024), this.capacity + 4096)
    const next = new Float64Array(Math.max(room, rows) * w)
    next.set(this.data.subarray(0, this.n * w))
    this.data = next
  }

  /** Add access changes; times already held are replaced. */
  addAccess(events: AccessEvent[]): void {
    if (!events.length) return
    const byTime = new Map(this.events.map((e) => [e.t, e]))
    for (const e of events) byTime.set(e.t, e)
    this.events = [...byTime.values()].sort((x, y) => x.t - y.t)
  }

  /** Index of the last held row at or before `t`, clamped to the held rows. */
  index(t: number): number {
    const n = this.n
    if (!n || t <= this.data[0]) return 0
    if (t >= this.rowTime(n - 1)) return n - 1
    let lo = 0
    let hi = n - 1
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1
      if (this.rowTime(mid) <= t) lo = mid
      else hi = mid
    }
    return lo
  }

  /** Indices `[first, last)` of the held rows strictly inside `(t0, t1)`. */
  between(t0: number, t1: number): [number, number] {
    if (!this.n || t1 <= t0) return [0, 0]
    let first = this.index(t0)
    if (this.rowTime(first) <= t0) first++
    let last = this.index(t1)
    if (this.rowTime(last) >= t1) last--
    return [first, Math.max(first, last + 1)]
  }

  private bracket(t: number): { a: number; b: number; f: number } {
    const a = this.index(t)
    const b = Math.min(a + 1, this.n - 1)
    const ta = this.rowTime(a)
    const tb = this.rowTime(b)
    const f = tb > ta ? Math.min(Math.max((t - ta) / (tb - ta), 0), 1) : 0
    return { a, b, f }
  }

  private vec(i: number, column: number): Vec3 {
    const at = i * this.width + column
    return [this.data[at], this.data[at + 1], this.data[at + 2]]
  }

  private column(k: number): number {
    return this.header.row.leading + this.header.row.per_spacecraft * k
  }

  /** Spacecraft `k`'s state at `t`, held at the nearest end outside the held rows. */
  state(k: number, t: number): SpacecraftState {
    const { a, b, f } = this.bracket(t)
    const c = this.column(k)
    const ta = this.rowTime(a)
    const tb = this.rowTime(b)
    const tc = ta + f * (tb - ta)
    const args = [ta, this.vec(a, c), this.vec(a, c + 3), tb, this.vec(b, c), this.vec(b, c + 3), tc] as const
    const q = slerp(mrpToQuat(this.vec(a, c + 6)), mrpToQuat(this.vec(b, c + 6)), f)
    return { r: hermite(...args), v: hermiteVelocity(...args), dcm: quatToDcm(q) }
  }

  /** Spacecraft `k`'s recorded state at held row `i`. */
  stateAt(k: number, i: number): SpacecraftState {
    const c = this.column(k)
    return { r: this.vec(i, c), v: this.vec(i, c + 3), dcm: quatToDcm(mrpToQuat(this.vec(i, c + 6))) }
  }

  /** The inertial-to-Earth-fixed rotation at held row `i`. */
  pfixAt(i: number): Mat3 {
    return Array.from(this.data.subarray(i * this.width + 1, i * this.width + 10)) as Mat3
  }

  /** The inertial-to-Earth-fixed rotation at `t`. */
  pfix(t: number): Mat3 {
    const { a, b, f } = this.bracket(t)
    return lerpRotation(this.pfixAt(a), this.pfixAt(b), f)
  }

  private lerp(t: number, column: number): Vec3 {
    const { a, b, f } = this.bracket(t)
    const p = this.vec(a, column)
    const q = this.vec(b, column)
    return [0, 1, 2].map((i) => p[i] + (q[i] - p[i]) * f) as Vec3
  }

  /** The Sun's inertial position relative to the central body at `t`. */
  sun(t: number): Vec3 {
    return this.lerp(t, 10)
  }

  /** The Moon relative to the central body at `t`, or null when the track has none. */
  moon(t: number): Vec3 | null {
    if (!this.header.moon) return null
    const m = this.lerp(t, 13)
    return m.every(Number.isFinite) ? m : null
  }

  /** `[station, spacecraft]` pairs in view at `t`, from the last change at or before it. */
  access(t: number): [number, number][] {
    const e = this.events
    let lo = 0
    let hi = e.length - 1
    if (hi < 0 || t < e[0].t) return []
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (e[mid].t <= t) lo = mid
      else hi = mid - 1
    }
    return e[lo].pairs
  }

  /** Spacecraft `k`'s Earth-fixed position at `t`. */
  fixed(k: number, t: number): Vec3 {
    return apply(this.pfix(t), this.state(k, t).r)
  }
}
