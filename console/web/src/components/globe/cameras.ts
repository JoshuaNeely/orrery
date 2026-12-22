import type { Frame } from '@/api/types'

/** Frames to load ahead of the one shown, so playback does not wait on the network. */
export const AHEAD = 3

/** The frames a timeline can place: those with a sim time, in sim-time order. */
export function timed(frames: readonly Frame[]): Frame[] {
  return frames.filter((f) => f.sim_time !== null).sort((a, b) => a.sim_time! - b.sim_time!)
}

/** Index of the newest of `frames` (from `timed`) taken at or before `time`; -1 when none is. */
export function frameAt(frames: readonly Frame[], time: number): number {
  let lo = 0
  let hi = frames.length - 1
  let found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (frames[mid].sim_time! <= time) {
      found = mid
      lo = mid + 1
    } else {
      hi = mid - 1
    }
  }
  return found
}
