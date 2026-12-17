import type { GradeSummary, ObjectiveResult } from '@/api/types'

/** A grade summary in a few words: `PASSED 6/7`, or '' for a flight with no objectives. */
export function gradeLabel(summary: GradeSummary | null | undefined): string {
  if (!summary || summary.passed === null) return ''
  return `${summary.passed ? 'PASSED' : 'FAILED'} ${summary.met}/${summary.total}`
}

/** The badge class for a grade or an objective status. */
export function gradeTone(passed: boolean | null | undefined): string {
  if (passed === null || passed === undefined) return 'badge-warning'
  return passed ? 'badge-success' : 'badge-danger'
}

/** The badge class for one objective's status. */
export function objectiveTone(status: ObjectiveResult['status']): string {
  return gradeTone(status === 'no data' ? null : status === 'met')
}

/** An objective's measured value with its unit, or a dash when nothing was measured. */
export function formatMeasured(result: ObjectiveResult): string {
  if (result.measured === null) return '—'
  const value = Number.isInteger(result.measured) ? String(result.measured) : result.measured.toPrecision(4)
  return result.unit ? `${value} ${result.unit}` : value
}

/** The simulated time a result was decided, as `t=12.0 s`, or ''. */
export function formatDecided(result: ObjectiveResult): string {
  return result.decided_s === null ? '' : `t=${result.decided_s.toFixed(1)} s`
}

/** The flight record name a run's `flight_dir` points at. */
export function flightName(flightDir: string | null | undefined): string | null {
  if (!flightDir) return null
  return flightDir.replace(/\/+$/, '').split('/').at(-1) ?? null
}
