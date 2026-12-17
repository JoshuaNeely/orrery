// The arrows the globe draws at the selected spacecraft, as the scene and the legend share them.
import type { TrackHeader } from './track'

export type ArrowGroup = 'body' | 'ric' | 'direction'

export interface ArrowSpec {
  /** Stable key, stored in the hidden list. */
  key: string
  group: ArrowGroup
  label: string
  color: string
  /** What the arrow points along, in a few words. */
  meaning: string
}

export const BODY_ARROWS: ArrowSpec[] = [
  { key: 'body-x', group: 'body', label: 'X', color: '#ff6b7a', meaning: 'Body +X axis' },
  { key: 'body-y', group: 'body', label: 'Y', color: '#7ee787', meaning: 'Body +Y axis' },
  { key: 'body-z', group: 'body', label: 'Z', color: '#5fb3ff', meaning: 'Body +Z axis' },
]

/** R, I and C share these colours wherever the console draws a RIC frame. */
export const RIC_COLORS = { r: '#ff9f43', i: '#2dd4bf', c: '#a78bfa' } as const

export const RIC_ARROWS: ArrowSpec[] = [
  { key: 'ric-r', group: 'ric', label: 'R', color: RIC_COLORS.r, meaning: 'Radial: away from the central body' },
  { key: 'ric-i', group: 'ric', label: 'I', color: RIC_COLORS.i, meaning: 'In-track: along the velocity' },
  { key: 'ric-c', group: 'ric', label: 'C', color: RIC_COLORS.c, meaning: 'Cross-track: the orbit normal' },
]

export const SUN_ARROW: ArrowSpec = { key: 'sun', group: 'direction', label: 'Sun', color: '#ffd84d', meaning: 'Towards the Sun' }
export const MOON_ARROW: ArrowSpec = { key: 'moon', group: 'direction', label: 'Moon', color: '#d6dde8', meaning: 'Towards the Moon' }
const CAMERA_COLORS = ['#f472b6', '#22d3ee', '#fb923c', '#a3e635']

/** The arrow for camera `index` in the track header. */
export function cameraArrow(header: TrackHeader, index: number): ArrowSpec {
  const cam = header.cameras![index]
  const fov = ((cam.fov_rad * 180) / Math.PI).toFixed(0)
  return {
    key: `camera:${index}`,
    group: 'direction',
    label: cam.name,
    color: CAMERA_COLORS[index % CAMERA_COLORS.length],
    meaning: `Camera boresight, ${fov}° field of view`,
  }
}

/** Every arrow spacecraft `k` can show: its frames, the Sun, the Moon when tracked, its cameras. */
export function arrowsFor(header: TrackHeader, k: number, hasMoon: boolean): ArrowSpec[] {
  const cameras = (header.cameras ?? []).flatMap((c, i) => (c.spacecraft === k ? [cameraArrow(header, i)] : []))
  return [...BODY_ARROWS, ...RIC_ARROWS, SUN_ARROW, ...(hasMoon ? [MOON_ARROW] : []), ...cameras]
}
