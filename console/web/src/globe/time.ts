/** Time labels for the Visualize views: elapsed sim time and, with an epoch, the calendar time. */

/** `T+` elapsed time: `T+42.0 s`, `T+12:03`, `T+3:04:05` or `T+2d 03:04:05`. */
export function formatElapsed(seconds: number): string {
  const sign = seconds < 0 ? '−' : '+'
  const s = Math.abs(seconds)
  if (s < 60) return `T${sign}${s.toFixed(1)} s`
  const days = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = Math.floor(s % 60)
  const pad = (n: number) => String(n).padStart(2, '0')
  if (days) return `T${sign}${days}d ${pad(h)}:${pad(m)}:${pad(sec)}`
  if (h) return `T${sign}${h}:${pad(m)}:${pad(sec)}`
  return `T${sign}${m}:${pad(sec)}`
}

const EPOCH = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2}(?:\.\d+)?)\s*([A-Za-z]+)?/

/** An epoch such as `2026-09-22 00:00:00.0 TDB` as a Date; its time scale is not applied. */
export function epochDate(epoch: string | null): Date | null {
  const m = epoch ? EPOCH.exec(epoch.trim()) : null
  if (!m) return null
  const [, y, mo, d, h, mi, s] = m
  const ms = Date.UTC(+y, +mo - 1, +d, +h, +mi, 0) + Number(s) * 1000
  return Number.isFinite(ms) ? new Date(ms) : null
}

/**
 * The epoch plus `seconds`, as `YYYY-MM-DD HH:MM:SS` followed by the epoch's own time
 * scale (TDB, UTC, ...). Null without a readable epoch.
 */
export function epochLabel(epoch: string | null, seconds: number): string | null {
  const start = epochDate(epoch)
  if (!start || !epoch) return null
  const text = new Date(start.getTime() + seconds * 1000).toISOString().slice(0, 19).replace('T', ' ')
  const scale = EPOCH.exec(epoch.trim())?.[7]
  return scale ? `${text} ${scale.toUpperCase()}` : text
}
