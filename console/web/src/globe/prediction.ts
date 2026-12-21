// What a forward prediction says comes next, as lines for the Visualize panel.
import type { PredictionSummary } from '@/api/types'
import { formatElapsed } from './time'

/** One line of a prediction's outlook: what happens, to whom, and when in run time. */
export interface Outlook {
  what: string
  who: string
  /** Run time the event starts, or null when it was under way at the snapshot. */
  at: number | null
  /** Run time it ends, or null when it outlasts the prediction. */
  until: number | null
}

/** A run time as `T+…`, or the edge of the prediction it falls past. */
export function when(t: number | null, edge: string): string {
  return t === null ? edge : formatElapsed(t)
}

/** A distance in metres as `m` or `km`. */
function distance(m: number): string {
  return m < 10_000 ? `${m.toFixed(0)} m` : `${(m / 1000).toFixed(1)} km`
}

/**
 * Every pass and umbra in the window, in start order, then each pair's closest approach.
 * Penumbra-only intervals are left out: an umbra always sits inside one.
 */
export function outlook(summary: PredictionSummary): Outlook[] {
  const passes: Outlook[] = summary.passes.map((p) => ({
    what: `pass over ${p.station}`,
    who: p.spacecraft,
    at: p.aos,
    until: p.los,
  }))
  const shadows: Outlook[] = summary.eclipses
    .filter((e) => e.kind === 'umbra')
    .map((e) => ({ what: 'eclipse', who: e.spacecraft, at: e.entry, until: e.exit }))
  const timed = [...passes, ...shadows].sort((a, b) => (a.at ?? -Infinity) - (b.at ?? -Infinity))
  const closest: Outlook[] = summary.closest.map((c) => ({
    what: `closest approach ${distance(c.range_m)}`,
    who: `${c.a} – ${c.b}`,
    at: c.t,
    until: c.t,
  }))
  return [...timed, ...closest]
}
