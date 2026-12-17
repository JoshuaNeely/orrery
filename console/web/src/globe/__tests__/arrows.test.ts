import { describe, expect, it } from 'vitest'
import { arrowsFor } from '../arrows'
import type { TrackHeader } from '../track'

const header: TrackHeader = {
  format: 'orrery-track',
  version: 1,
  scenario: 'pair',
  central_body: 'earth',
  radius_m: 6378136.6,
  epoch: null,
  period_s: 5,
  spacecraft: ['chief', 'deputy'],
  stations: [],
  cameras: [
    { name: 'camera 1', spacecraft: 0, boresight_B: [0, 0, 1], fov_rad: Math.PI / 4 },
    { name: 'nav cam', spacecraft: 1, boresight_B: [1, 0, 0], fov_rad: 0.2 },
  ],
}

describe('arrowsFor', () => {
  it('lists the body and RIC axes, the Sun and only the selected spacecraft’s cameras', () => {
    const keys = arrowsFor(header, 0, false).map((a) => a.key)
    expect(keys).toEqual(['body-x', 'body-y', 'body-z', 'ric-r', 'ric-i', 'ric-c', 'sun', 'camera:0'])
    expect(arrowsFor(header, 1, false).map((a) => a.key)).toContain('camera:1')
  })

  it('lists the Moon only when the track records it', () => {
    expect(arrowsFor(header, 0, true).map((a) => a.key)).toContain('moon')
    expect(arrowsFor(header, 0, false).map((a) => a.key)).not.toContain('moon')
  })

  it('names a camera’s field of view in degrees', () => {
    const cam = arrowsFor(header, 0, false).find((a) => a.key === 'camera:0')
    expect(cam?.label).toBe('camera 1')
    expect(cam?.meaning).toContain('45°')
  })

  it('accepts a track header with no camera list', () => {
    const { cameras: _, ...bare } = header
    expect(arrowsFor(bare, 0, false)).toHaveLength(7)
  })
})
