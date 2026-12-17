// Scales and hit-testing for the RIC plane charts; no drawing library involved.
import { roundLimit, type RelPoint, type Relative } from './relative'

export type Plane = 'ir' | 'ic'

/** RIC components on each axis: in-track across, radial or cross-track up. */
export function planeAxes(plane: Plane): { x: number; y: number; yName: string; yLetter: string } {
  return plane === 'ir' ? { x: 1, y: 0, yName: 'Radial', yLetter: 'R' } : { x: 1, y: 2, yName: 'Cross-track', yLetter: 'C' }
}

/** Symmetric axis limits in metres; `equal` gives both axes the same metres per pixel. */
export function planeLimits(
  series: Relative[],
  plane: Plane,
  equal: boolean,
  plotW: number,
  plotH: number,
): { x: number; y: number } {
  const { x: ix, y: iy } = planeAxes(plane)
  let x = 0
  let y = 0
  for (const s of series)
    for (const p of s.path) {
      x = Math.max(x, Math.abs(p.ric[ix]))
      y = Math.max(y, Math.abs(p.ric[iy]))
    }
  if (!equal || plotW <= 0 || plotH <= 0) return { x: roundLimit(x), y: roundLimit(y) }
  const perPx = Math.max(roundLimit(x) / (plotW / 2), roundLimit(y) / (plotH / 2))
  return { x: (perPx * plotW) / 2, y: (perPx * plotH) / 2 }
}

export interface Hit {
  series: Relative
  point: RelPoint
  /** Pixel offset of the point from the cursor. */
  dx: number
  dy: number
}

/**
 * The plotted point nearest the cursor within `maxPx` pixels. The cursor is `cx, cy` in data
 * units and `sx, sy` are pixels per metre on each axis; ties go to the later point.
 */
export function nearestPoint(
  series: Relative[],
  plane: Plane,
  cx: number,
  cy: number,
  sx: number,
  sy: number,
  maxPx: number,
): Hit | null {
  const { x: ix, y: iy } = planeAxes(plane)
  let best: Hit | null = null
  let bestD = maxPx * maxPx
  for (const s of series)
    for (const p of s.path) {
      const dx = (p.ric[ix] - cx) * sx
      const dy = (p.ric[iy] - cy) * sy
      const d = dx * dx + dy * dy
      if (d <= bestD) {
        bestD = d
        best = { series: s, point: p, dx, dy }
      }
    }
  return best
}
