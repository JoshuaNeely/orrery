import { describe, expect, it } from 'vitest'
import type { Vec3 } from '../math'
import { formatDistance, niceTicks, relativeHistory, relativeNow, relativeTo, roundLimit, tickLabel } from '../relative'
import { Track, type TrackHeader, type TrackSample } from '../track'

const MU = 3.986004418e14
const R0 = 7_000_000
const N = Math.sqrt(MU / R0 ** 3)
/** The deputy leads the chief by this angle on the same circular orbit. */
const LEAD = 1e-3

function circular(t: number, phase: number): number[] {
  const a = N * t + phase
  const speed = N * R0
  return [R0 * Math.cos(a), R0 * Math.sin(a), 0, -speed * Math.sin(a), speed * Math.cos(a), 0, 0, 0, 0]
}

const HEADER: TrackHeader = {
  format: 'orrery-track',
  version: 1,
  scenario: 'pair',
  central_body: 'earth',
  radius_m: 6378136.6,
  epoch: null,
  period_s: 5,
  spacecraft: ['chief', 'deputy', 'third'],
  stations: [],
}

function sample(t: number): TrackSample {
  return {
    t,
    pfix: [1, 0, 0, 0, 1, 0, 0, 0, 1],
    sun: [1.5e11, 0, 0],
    sc: [circular(t, 0), circular(t, LEAD), circular(t, -LEAD)],
    access: [],
  }
}

function pair(): Track {
  const track = new Track(HEADER)
  track.append(Array.from({ length: 21 }, (_, i) => sample(i * 5)))
  return track
}

const close = (got: Vec3, want: Vec3, digits: number) => got.forEach((x, i) => expect(x).toBeCloseTo(want[i], digits))

describe('relative motion', () => {
  it('puts a leading spacecraft ahead in-track, just below, with no range rate', () => {
    const now = relativeNow(pair(), 0, 1, 50)
    close(now.ric, [R0 * (Math.cos(LEAD) - 1), R0 * Math.sin(LEAD), 0], 3)
    expect(now.range).toBeCloseTo(2 * R0 * Math.sin(LEAD / 2), 3)
    expect(Math.abs(now.rate), 'range rate of a co-orbiting spacecraft').toBeLessThan(1e-6)
  })

  it('records history from the window start to the current time', () => {
    const path = relativeHistory(pair(), 0, 1, 20, 62)
    expect(path.map((p) => p.t)).toEqual([25, 30, 35, 40, 45, 50, 55, 60, 62])
  })

  it('thins history to the point budget and keeps the current point', () => {
    const path = relativeHistory(pair(), 0, 1, 0, 100, 4)
    expect(path.length).toBeLessThanOrEqual(6)
    expect(path[path.length - 1].t).toBe(100)
  })

  it('lists every other spacecraft and draws history only for the shown ones', () => {
    const rel = relativeTo(pair(), 0, 50, 30, ['#a', '#b'], (k) => k === 1)
    expect(rel.map((r) => r.name)).toEqual(['deputy', 'third'])
    expect(rel[0].path.length).toBeGreaterThan(1)
    expect(rel[1].path).toEqual([])
    expect(rel[1].color).toBe('#a')
  })
})

describe('chart scales', () => {
  it('chooses round ticks that cover the range', () => {
    expect(niceTicks(-1000, 1000, 4)).toEqual([-1000, -500, 0, 500, 1000])
    expect(niceTicks(0, 7, 7)).toEqual([0, 1, 2, 3, 4, 5, 6, 7])
  })

  it('rounds a limit up past the extent', () => {
    expect(roundLimit(17_900)).toBe(25_000)
    expect(roundLimit(0)).toBe(2)
  })

  it('labels distances in the unit that reads best', () => {
    expect(formatDistance(-386.3)).toBe('-386.3 m')
    expect(formatDistance(17_900)).toBe('17.9 km')
    expect(tickLabel(5000, 25_000)).toBe('5 km')
    expect(tickLabel(250, 500)).toBe('250 m')
  })
})
