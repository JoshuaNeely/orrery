import { describe, expect, it } from 'vitest'
import {
  apply,
  densify,
  splitAtSeams,
  fromRic,
  geodetic,
  hermite,
  lerpRotation,
  mrpToQuat,
  norm,
  quatToDcm,
  ricBasis,
  slerp,
  sub,
  toRic,
  type Mat3,
  type Vec3,
} from '../math'
import { epochLabel, formatElapsed } from '../time'
import { Track, type TrackHeader, type TrackSample } from '../track'

const MU = 3.986004418e14
const R0 = 7_000_000
const N = Math.sqrt(MU / R0 ** 3)

/** A circular equatorial orbit sampled every `dt` seconds. */
function circular(t: number): { r: Vec3; v: Vec3 } {
  const a = N * t
  const speed = N * R0
  return {
    r: [R0 * Math.cos(a), R0 * Math.sin(a), 0],
    v: [-speed * Math.sin(a), speed * Math.cos(a), 0],
  }
}

function rotZ(theta: number): Mat3 {
  const c = Math.cos(theta)
  const s = Math.sin(theta)
  return [c, s, 0, -s, c, 0, 0, 0, 1]
}

const HEADER: TrackHeader = {
  format: 'orrery-track',
  version: 1,
  scenario: 'test',
  central_body: 'earth',
  radius_m: 6378136.6,
  epoch: null,
  period_s: 5,
  spacecraft: ['chief'],
  stations: [],
}

function sample(t: number, sigma: Vec3 = [0, 0, 0]): TrackSample {
  const { r, v } = circular(t)
  return { t, pfix: rotZ(7.2921159e-5 * t), sun: [1.5e11, 0, 0], sc: [[...r, ...v, ...sigma]], access: [] }
}

describe('interpolation', () => {
  it('reproduces a circular orbit between 5 s samples to well under a millimetre', () => {
    const track = new Track(HEADER)
    track.append([0, 5, 10, 15].map((t) => sample(t)))
    for (const t of [1.3, 7.7, 12.2]) {
      const err = norm(sub(track.state(0, t).r, circular(t).r))
      expect(err).toBeLessThan(1e-3)
    }
  })

  it('hermite passes through both end points', () => {
    const p0: Vec3 = [1, 2, 3]
    const p1: Vec3 = [4, 5, 6]
    expect(hermite(0, p0, [1, 1, 1], 2, p1, [0, 0, 0], 0)).toEqual(p0)
    expect(hermite(0, p0, [1, 1, 1], 2, p1, [0, 0, 0], 2)).toEqual(p1)
  })

  it('keeps an interpolated Earth rotation orthonormal and between its ends', () => {
    const m = lerpRotation(rotZ(0), rotZ(0.2), 0.5)
    const x = apply(m, [1, 0, 0])
    expect(norm(x)).toBeCloseTo(1, 12)
    expect(Math.atan2(-x[1], x[0])).toBeCloseTo(0.1, 9)
  })

  it('crosses an MRP shadow-set switch without flipping the attitude', () => {
    // sigma and its shadow describe the same attitude; slerp must see no rotation between them.
    const s: Vec3 = [0.9, 0, 0]
    const shadow: Vec3 = [-s[0] / 0.81, 0, 0]
    const mid = quatToDcm(slerp(mrpToQuat(s), mrpToQuat(shadow), 0.5))
    const ends = quatToDcm(mrpToQuat(s))
    mid.forEach((x, i) => expect(x).toBeCloseTo(ends[i], 9))
  })

  it('holds the end state outside the recorded span', () => {
    const track = new Track(HEADER)
    track.append([sample(0), sample(5)])
    expect(track.state(0, 99).r).toEqual(circular(5).r)
    expect(track.state(0, -3).r).toEqual(circular(0).r)
  })
})

describe('the store', () => {
  it('ignores repeated times and samples that do not match the header', () => {
    const track = new Track(HEADER)
    expect(track.append([sample(0), sample(5), sample(5), sample(3)])).toBe(2)
    expect(track.append([{ ...sample(10), sc: [] }])).toBe(0)
    expect(track.end).toBe(5)
  })

  it('drops the oldest samples past its cap', () => {
    const track = new Track(HEADER, 3)
    track.append([0, 5, 10, 15, 20].map((t) => sample(t)))
    expect(track.samples.map((s) => s.t)).toEqual([10, 15, 20])
    expect(track.dropped).toBe(2)
  })

  it('lists the samples strictly inside a window', () => {
    const track = new Track(HEADER)
    track.append([0, 5, 10, 15, 20].map((t) => sample(t)))
    const [a, b] = track.between(5, 20)
    expect(track.samples.slice(a, b).map((s) => s.t)).toEqual([10, 15])
    expect(track.between(6, 9)).toEqual([2, 2])
  })
})

describe('frames', () => {
  it('builds the RIC frame from position and velocity', () => {
    const { r, v } = circular(0)
    const b = ricBasis(r, v)
    const close = (got: Vec3, want: Vec3) => got.forEach((x, i) => expect(x).toBeCloseTo(want[i], 12))
    close(b.r, [1, 0, 0])
    close(b.i, [0, 1, 0])
    close(b.c, [0, 0, 1])
  })

  it('round-trips a vector through RIC components', () => {
    const b = ricBasis([1e6, 2e6, 3e6], [-7000, 1000, 500])
    const d: Vec3 = [12.5, -40, 3]
    const back = fromRic(b, toRic(b, d))
    back.forEach((x, i) => expect(x).toBeCloseTo(d[i], 9))
  })

  it('maps an equatorial point to latitude zero at the WGS84 radius', () => {
    const g = geodetic([6378137 + 500_000, 0, 0])
    expect(g.lat).toBeCloseTo(0, 9)
    expect(g.lon).toBeCloseTo(0, 9)
    expect(g.alt).toBeCloseTo(500_000, 3)
  })

  it('handles a point over the pole', () => {
    const g = geodetic([0, 0, 6356752.3142 + 1000])
    expect(g.lat).toBeCloseTo(90, 6)
    expect(g.alt).toBeCloseTo(1000, 1)
  })
})

describe('time labels', () => {
  it('formats elapsed time at each scale', () => {
    expect(formatElapsed(42)).toBe('T+42.0 s')
    expect(formatElapsed(723)).toBe('T+12:03')
    expect(formatElapsed(11045)).toBe('T+3:04:05')
    expect(formatElapsed(2 * 86400 + 11045)).toBe('T+2d 03:04:05')
  })

  it('adds elapsed time to the epoch and keeps its time scale', () => {
    expect(epochLabel('2026-09-22 00:00:00.0 TDB', 3661.4)).toBe('2026-09-22 01:01:01 TDB')
    expect(epochLabel(null, 5)).toBeNull()
    expect(epochLabel('next tuesday', 5)).toBeNull()
  })
})

describe('ground lines', () => {
  it('splits long segments so none spans more than a degree', () => {
    const line = densify([[-120, 49], [-95, 49], [-95, 49.5]])
    expect(line[0]).toEqual([-120, 49])
    expect(line[line.length - 1]).toEqual([-95, 49.5])
    for (let i = 1; i < line.length; i++) {
      expect(Math.abs(line[i][0] - line[i - 1][0])).toBeLessThanOrEqual(1 + 1e-9)
      expect(Math.abs(line[i][1] - line[i - 1][1])).toBeLessThanOrEqual(1 + 1e-9)
    }
    expect(line.length).toBe(27)
  })
  it('cuts a line where it crosses the antimeridian instead of circling the globe', () => {
    const parts = splitAtSeams([[179, 69], [179.9, 69], [-180, 68.9], [-179, 68.8]])
    expect(parts).toEqual([
      [[179, 69], [179.9, 69]],
      [[-180, 68.9], [-179, 68.8]],
    ])
  })

  it('drops the edge that runs along a pole', () => {
    expect(splitAtSeams([[-180, -84], [-180, -90], [178.6, -90], [178.6, -84]])).toEqual([
      [[-180, -84], [-180, -90]],
      [[178.6, -90], [178.6, -84]],
    ])
  })
})
