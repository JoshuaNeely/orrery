// Filtering and the current entry of a debrief timeline; no Vue and no drawing.
import type { Severity, TimelineEntry } from '@/api/types'

export const SEVERITIES: Severity[] = ['info', 'warning', 'critical']

/** Category labels in the order the filter lists them; unknown categories follow. */
export const CATEGORY_LABELS: Record<string, string> = {
  fault: 'Faults',
  safe: 'Safe mode',
  protection: 'Fault protection',
  health: 'Health and safety',
  reset: 'Resets',
  mode: 'Modes',
  slew: 'Slews',
  command: 'Commands',
  reject: 'Rejects',
  link: 'Link',
  limit: 'Limits',
  grade: 'Grade',
  table: 'Tables',
  equipment: 'Equipment',
  time: 'Pause and pace',
  note: 'Notes',
}

export interface TimelineFilter {
  /** Show only this spacecraft's entries, and entries for the whole run; null shows all. */
  vehicle: string | null
  /** Categories hidden. */
  hidden: string[]
  /** The least severity shown. */
  least: Severity
}

export const NO_FILTER: TimelineFilter = { vehicle: null, hidden: [], least: 'info' }

/** The categories present, in label order. */
export function categoriesOf(entries: TimelineEntry[]): string[] {
  const present = new Set(entries.map((e) => e.category))
  const known = Object.keys(CATEGORY_LABELS).filter((c) => present.has(c))
  return [...known, ...[...present].filter((c) => !(c in CATEGORY_LABELS)).sort()]
}

export function filterEntries(entries: TimelineEntry[], filter: TimelineFilter): TimelineEntry[] {
  const least = SEVERITIES.indexOf(filter.least)
  const hidden = new Set(filter.hidden)
  return entries.filter(
    (e) =>
      (filter.vehicle === null || e.vehicle === null || e.vehicle === filter.vehicle) &&
      !hidden.has(e.category) &&
      SEVERITIES.indexOf(e.severity) >= least,
  )
}

/** Index of the last entry at or before `t` (entries sorted by time), or -1 before the first. */
export function currentIndex(entries: TimelineEntry[], t: number): number {
  let lo = 0
  let hi = entries.length - 1
  let found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (entries[mid].t <= t + 1e-6) {
      found = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  return found
}

/** `12.3 s` under a minute, else `m:ss` or `h:mm:ss`. */
export function formatT(t: number): string {
  if (t < 60) return `${t.toFixed(1)} s`
  const h = Math.floor(t / 3600)
  const m = Math.floor((t % 3600) / 60)
  const s = Math.floor(t % 60)
  const pad = (n: number) => String(n).padStart(2, '0')
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`
}
