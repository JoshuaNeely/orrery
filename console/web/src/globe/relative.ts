// Relative motion in a reference spacecraft's RIC frame: values, history and chart scales.
// A RIC vector is [radial, in-track, cross-track] in metres.
import { dot, norm, ricBasis, sub, toRic, type Vec3 } from './math'
import type { Track, TrackSample } from './track'

/** One spacecraft's RIC position relative to the reference at sim time `t`. */
export interface RelPoint {
  t: number
  ric: Vec3
}

/** Another spacecraft as seen from the reference: now, and over the history window. */
export interface Relative {
  index: number
  name: string
  color: string
  ric: Vec3
  range: number
  /** Range rate, m/s; positive when opening. */
  rate: number
  /** Oldest first, ending at the current point; empty for a spacecraft left out. */
  path: RelPoint[]
}

/** Spacecraft `k` relative to `ref` at `t`: RIC position, range and range rate. */
export function relativeNow(track: Track, ref: number, k: number, t: number): Omit<RelPoint, 't'> & { range: number; rate: number } {
  const a = track.state(ref, t)
  const b = track.state(k, t)
  const rho = sub(b.r, a.r)
  const range = norm(rho)
  return { ric: toRic(ricBasis(a.r, a.v), rho), range, rate: range > 0 ? dot(rho, sub(b.v, a.v)) / range : 0 }
}

/** RIC positions already computed, per sample and per `ref * count + k`; samples never change. */
const sampleCache = new WeakMap<TrackSample, Map<number, Vec3>>()

/** Spacecraft `k` relative to `ref` at sample `i`, computed once per sample. */
export function relativeAtSample(track: Track, ref: number, k: number, i: number): Vec3 {
  const sample = track.samples[i]
  let known = sampleCache.get(sample)
  if (!known) sampleCache.set(sample, (known = new Map()))
  const key = ref * track.header.spacecraft.length + k
  let ric = known.get(key)
  if (!ric) {
    const a = track.stateAt(ref, i)
    ric = toRic(ricBasis(a.r, a.v), sub(track.stateAt(k, i).r, a.r))
    known.set(key, ric)
  }
  return ric
}

/** Spacecraft `k` relative to `ref` at the samples between `t0` and `t`, at most `maxPoints` of them. */
export function relativeHistory(track: Track, ref: number, k: number, t0: number, t: number, maxPoints = 400): RelPoint[] {
  const [first, last] = track.between(t0, t)
  // A power-of-two stride on fixed indices picks the same samples as the window slides.
  const step = 2 ** Math.ceil(Math.log2(Math.max(1, (last - first) / maxPoints)))
  const out: RelPoint[] = []
  for (let i = Math.ceil(first / step) * step; i < last; i += step)
    out.push({ t: track.samples[i].t, ric: relativeAtSample(track, ref, k, i) })
  out.push({ t, ric: relativeNow(track, ref, k, t).ric })
  return out
}

/** Points per trail for `shown` trails: a fleet-wide budget, between 60 and 400 each. */
export function trailPoints(shown: number, budget = 60_000): number {
  return Math.max(60, Math.min(400, Math.floor(budget / Math.max(1, shown))))
}

/** Every spacecraft but `ref`, with history only for those `shown` accepts. */
export function relativeTo(
  track: Track,
  ref: number,
  t: number,
  history: number,
  colors: string[],
  shown: (k: number) => boolean,
): Relative[] {
  const points = trailPoints(track.header.spacecraft.filter((_, k) => k !== ref && shown(k)).length)
  return track.header.spacecraft.flatMap((name, k) => {
    if (k === ref) return []
    const now = relativeNow(track, ref, k, t)
    return [
      {
        index: k,
        name,
        color: colors[k % colors.length],
        ...now,
        path: shown(k) ? relativeHistory(track, ref, k, t - history, t, points) : [],
      },
    ]
  })
}

/** About `count` round tick values covering `[lo, hi]`. */
export function niceTicks(lo: number, hi: number, count = 6): number[] {
  if (!(hi > lo)) return [lo]
  const raw = (hi - lo) / Math.max(1, count)
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * magnitude >= raw) ?? 10) * magnitude
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v)
  return out
}

/** A symmetric round limit at least 15% beyond `extent`, never below 1 m. */
export function roundLimit(extent: number): number {
  const raw = Math.max(extent, 1) * 1.15
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  return ([1, 2, 2.5, 5, 10].find((m) => m * magnitude >= raw) ?? 10) * magnitude
}

/** A distance in metres or kilometres, signed. */
export function formatDistance(meters: number): string {
  const a = Math.abs(meters)
  if (a >= 10_000) return `${(meters / 1000).toFixed(1)} km`
  if (a >= 1000) return `${(meters / 1000).toFixed(2)} km`
  if (a >= 10) return `${meters.toFixed(1)} m`
  return `${meters.toFixed(2)} m`
}

/** A tick label: kilometres once the axis spans 2 km, else metres. */
export function tickLabel(value: number, limit: number): string {
  if (limit >= 2000) {
    const km = value / 1000
    return `${Number.isInteger(km) ? km : km.toFixed(Math.abs(km) < 10 ? 1 : 0)} km`
  }
  return `${Number.isInteger(value) ? value : value.toFixed(1)} m`
}
