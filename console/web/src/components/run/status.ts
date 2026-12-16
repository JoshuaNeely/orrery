import type { RunStatus } from '@/api/types'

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
