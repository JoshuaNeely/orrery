/**
 * A flight track (sim/track.py) held in the browser: appended as samples arrive and
 * interpolated to any time between them. Positions are inertial relative to the central
 * body; `pfix` rotates them into the Earth-fixed frame the simulation modelled.
 */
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
  period_s: number
  spacecraft: string[]
  stations: TrackStation[]
  /** Optional: a track may omit it. */
  cameras?: TrackCamera[]
}

export interface TrackSample {
  t: number
  pfix: number[]
  sun: number[]
  /** Present only when the world's ephemeris has the Moon. */
  moon?: number[]
  /** Per spacecraft, in header order: r (3), v (3), MRP (3). */
  sc: number[][]
  access: [number, number][]
}

/** One spacecraft's interpolated state. */
export interface SpacecraftState {
  /** Inertial position and velocity, relative to the central body [m, m/s]. */
  r: Vec3
  v: Vec3
  /** [BN]: maps inertial vectors into the body frame. */
  dcm: Mat3
}

/** The most samples the browser keeps; the oldest go first on a long live run. */
export const MAX_SAMPLES = 150_000

const vec = (row: number[], at: number): Vec3 => [row[at], row[at + 1], row[at + 2]]

export class Track {
  readonly samples: TrackSample[] = []
  dropped = 0

  constructor(
    readonly header: TrackHeader,
    private readonly cap = MAX_SAMPLES,
  ) {}

  get start(): number | null {
    return this.samples.length ? this.samples[0].t : null
  }

  get end(): number | null {
    return this.samples.length ? this.samples[this.samples.length - 1].t : null
  }

  /** Add samples newer than the last one held; earlier or repeated times are ignored. */
  append(incoming: TrackSample[]): number {
    let added = 0
    for (const s of incoming) {
      const last = this.end
      if (last !== null && s.t <= last) continue
      if (s.sc.length !== this.header.spacecraft.length) continue
      this.samples.push(s)
      added++
    }
    const excess = this.samples.length - this.cap
    if (excess > 0) {
      this.samples.splice(0, excess)
      this.dropped += excess
    }
    return added
  }

  /** Index of the last sample at or before `t`, clamped to the held range. */
  index(t: number): number {
    const s = this.samples
    if (!s.length || t <= s[0].t) return 0
    if (t >= s[s.length - 1].t) return s.length - 1
    let lo = 0
    let hi = s.length - 1
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1
      if (s[mid].t <= t) lo = mid
      else hi = mid
    }
    return lo
  }

  private bracket(t: number): { a: TrackSample; b: TrackSample; f: number } {
    const i = this.index(t)
    const a = this.samples[i]
    const b = this.samples[Math.min(i + 1, this.samples.length - 1)]
    const f = b.t > a.t ? Math.min(Math.max((t - a.t) / (b.t - a.t), 0), 1) : 0
    return { a, b, f }
  }

  /** Spacecraft `k`'s state at `t`, held at the nearest end outside the track. */
  state(k: number, t: number): SpacecraftState {
    const { a, b, f } = this.bracket(t)
    const ra = a.sc[k]
    const rb = b.sc[k]
    const tc = a.t + f * (b.t - a.t)
    const args = [a.t, vec(ra, 0), vec(ra, 3), b.t, vec(rb, 0), vec(rb, 3), tc] as const
    const q = slerp(mrpToQuat(vec(ra, 6)), mrpToQuat(vec(rb, 6)), f)
    return { r: hermite(...args), v: hermiteVelocity(...args), dcm: quatToDcm(q) }
  }

  /** Spacecraft `k`'s recorded state at sample `i`. */
  stateAt(k: number, i: number): SpacecraftState {
    const row = this.samples[i].sc[k]
    return { r: vec(row, 0), v: vec(row, 3), dcm: quatToDcm(mrpToQuat(vec(row, 6))) }
  }

  /** The inertial-to-Earth-fixed rotation at `t`. */
  pfix(t: number): Mat3 {
    const { a, b, f } = this.bracket(t)
    return lerpRotation(a.pfix, b.pfix, f)
  }

  /** The Sun's inertial position relative to the central body at `t`. */
  sun(t: number): Vec3 {
    const { a, b, f } = this.bracket(t)
    return [0, 1, 2].map((i) => a.sun[i] + (b.sun[i] - a.sun[i]) * f) as Vec3
  }

  /** The Moon relative to the central body at `t`, or null when the track has none. */
  moon(t: number): Vec3 | null {
    const { a, b, f } = this.bracket(t)
    if (!a.moon || !b.moon) return null
    return [0, 1, 2].map((i) => a.moon![i] + (b.moon![i] - a.moon![i]) * f) as Vec3
  }

  /** `[station, spacecraft]` pairs in view at the last sample at or before `t`. */
  access(t: number): [number, number][] {
    return this.samples.length ? this.samples[this.index(t)].access : []
  }

  /** Spacecraft `k`'s Earth-fixed position at `t`. */
  fixed(k: number, t: number): Vec3 {
    return apply(this.pfix(t), this.state(k, t).r)
  }

  /** Indices of the samples strictly inside `(t0, t1)`. */
  between(t0: number, t1: number): [number, number] {
    const s = this.samples
    if (!s.length || t1 <= t0) return [0, 0]
    let first = this.index(t0)
    if (s[first].t <= t0) first++
    let last = this.index(t1)
    if (s[last].t >= t1) last--
    return [first, Math.max(first, last + 1)]
  }
}
