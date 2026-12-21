import { describe, expect, it } from 'vitest'
import type { PredictionSummary } from '@/api/types'
import { outlook, when } from '../prediction'

const summary: PredictionSummary = {
  from: { tick: 100, t: 100 },
  until: 5500,
  horizon_s: 5400,
  coast: true,
  wall_s: 1.2,
  passes: [
    { station: 'hq', spacecraft: 'chief', aos: 4347.3, los: 5035.3 },
    { station: 'hq', spacecraft: 'deputy', aos: null, los: 200 },
  ],
  eclipses: [
    { spacecraft: 'chief', kind: 'penumbra', entry: 3284, exit: 3293 },
    { spacecraft: 'chief', kind: 'umbra', entry: 3293, exit: 5400 },
  ],
  closest: [{ a: 'chief', b: 'deputy', t: 100, range_m: 2800 }],
}

describe('a prediction outlook', () => {
  it('lists passes and umbras by start, then the closest approach', () => {
    const lines = outlook(summary)
    expect(lines.map((l) => l.what)).toEqual(['pass over hq', 'eclipse', 'pass over hq', 'closest approach 2800 m'])
    expect(lines[0]).toEqual({ what: 'pass over hq', who: 'deputy', at: null, until: 200 })
  })

  it('names the window edge for an event the snapshot or the horizon cuts', () => {
    expect(when(null, 'under way')).toBe('under way')
    expect(when(4347.3, 'x')).toBe('T+1:12:27')
  })

  it('writes long ranges in kilometres', () => {
    const far = outlook({ ...summary, closest: [{ a: 'a', b: 'b', t: 0, range_m: 80_000 }] })
    expect(far.at(-1)?.what).toBe('closest approach 80.0 km')
  })
})
