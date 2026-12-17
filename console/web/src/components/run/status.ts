import type { RunRecord, RunStatus } from '@/api/types'

const LABELS: Record<RunStatus, string> = {
  preparing: 'preparing',
  building: 'building',
  booting: 'booting',
  flying: 'flying',
  collecting: 'collecting',
  finishing: 'tearing down',
  succeeded: 'succeeded',
  failed: 'failed',
  stopped: 'stopped',
  interrupted: 'interrupted',
}

export function statusLabel(status: RunStatus): string {
  return LABELS[status] ?? status
}

/** The badge class for a run status. */
export function statusTone(status: RunStatus): string {
  switch (status) {
    case 'succeeded':
      return 'badge-success'
    case 'failed':
      return 'badge-danger'
    case 'stopped':
    case 'interrupted':
      return 'badge-warning'
    case 'flying':
      return 'badge-teal'
    default:
      return 'badge-accent'
  }
}

/** Format seconds as `1h 02m`, `3m 05s` or `42s`. */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  const s = Math.max(0, Math.round(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (h) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m) return `${m}m ${String(sec).padStart(2, '0')}s`
  return `${sec}s`
}

/** Format an ISO time as a short local date and time. */
export function formatTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/** Seconds between two ISO times, or from `start` until now. */
export function secondsBetween(start: string | null | undefined, end?: string | null): number | null {
  if (!start) return null
  const a = new Date(start).getTime()
  const b = end ? new Date(end).getTime() : Date.now()
  return Number.isNaN(a) || Number.isNaN(b) ? null : (b - a) / 1000
}

/** Pace choices for a flying run, in simulated seconds per wall second; 0 stands for unpaced. */
export const PACE_CHOICES = [0.25, 0.5, 1, 2, 5, 10, 20, 50, 100, 0] as const

/** A pace as the console shows it: `4×` or `unpaced`. */
export function paceLabel(pace: number | null | undefined): string {
  return pace === null || pace === undefined || pace === 0 ? 'unpaced' : `${pace}×`
}

/** The run's current pace: the last applied time command's, else the launch pace. */
export function currentPace(run: RunRecord): number | null {
  if (run.clock) return run.clock.pace
  return run.options.pace === undefined ? 1 : run.options.pace
}

/**
 * Simulated seconds flown at `nowMs`, estimated from the last time command (or the start of
 * flight) and the pace since; null when the run is unpaced or not yet flying.
 */
export function estimateSimSeconds(run: RunRecord, nowMs: number): number | null {
  const clock = run.clock
  const end = run.phases.collecting ?? run.finished ?? null
  const until = end ? Math.min(new Date(end).getTime(), nowMs) : nowMs
  if (clock?.at && clock.sim_time_s !== null) {
    if (clock.paused) return clock.sim_time_s
    if (clock.pace === null) return null
    return clock.sim_time_s + Math.max(0, (until - new Date(clock.at).getTime()) / 1000) * clock.pace
  }
  const pace = currentPace(run)
  if (!run.phases.flying || pace === null) return null
  return Math.max(0, (until - new Date(run.phases.flying).getTime()) / 1000) * pace
}
