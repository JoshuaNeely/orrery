import type { Mat3 } from '../math'
import { Track, type TrackHeader } from '../track'

/** A track header for `spacecraft`, one row every `dt` seconds. */
export function header(spacecraft: string[], dt = 0.1, extra: Partial<TrackHeader> = {}): TrackHeader {
  return {
    format: 'orrery-track',
    version: 2,
    scenario: 'test',
    central_body: 'earth',
    radius_m: 6378136.6,
    epoch: null,
    dt_s: dt,
    spacecraft,
    stations: [],
    moon: false,
    row: { width: 16 + 9 * spacecraft.length, leading: 16, per_spacecraft: 9 },
    ...extra,
  }
}

/** Rows at `times`: rotation `pfix(t)`, the Sun on +x and `state(t, k)` (r, v, sigma) per spacecraft. */
export function rows(
  head: TrackHeader,
  times: number[],
  state: (t: number, k: number) => number[],
  pfix: (t: number) => Mat3 = () => [1, 0, 0, 0, 1, 0, 0, 0, 1],
): Float64Array {
  const w = head.row.width
  const out = new Float64Array(times.length * w).fill(Number.NaN)
  times.forEach((t, i) => {
    out[i * w] = t
    out.set(pfix(t), i * w + 1)
    out.set([1.5e11, 0, 0], i * w + 10)
    head.spacecraft.forEach((_, k) => out.set(state(t, k), i * w + 16 + 9 * k))
  })
  return out
}

/** A track holding rows at `times`, its span set to them. */
export function trackOf(head: TrackHeader, times: number[], state: (t: number, k: number) => number[], pfix?: (t: number) => Mat3): Track {
  const track = new Track(head)
  track.span = [times[0], times[times.length - 1]]
  track.addRows(rows(head, times, state, pfix), times.length, times[0])
  return track
}
