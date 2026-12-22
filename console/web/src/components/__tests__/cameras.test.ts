import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import type { Frame } from '@/api/types'
import CameraPanel from '@/components/globe/CameraPanel.vue'
import { frameAt, timed } from '@/components/globe/cameras'

const frame = (name: string, sim_time: number | null): Frame => ({ camera: '1', name, sim_time })

describe('frameAt', () => {
  const frames = timed([frame('b', 20), frame('x', null), frame('a', 10), frame('c', 30)])

  it('places only timed frames, in sim-time order', () => {
    expect(frames.map((f) => f.name)).toEqual(['a', 'b', 'c'])
  })

  it('picks the newest frame at or before the time', () => {
    expect(frameAt(frames, 5)).toBe(-1)
    expect(frameAt(frames, 10)).toBe(0)
    expect(frameAt(frames, 29.9)).toBe(1)
    expect(frameAt(frames, 1e9)).toBe(2)
    expect(frameAt([], 10)).toBe(-1)
  })
})

describe('CameraPanel', () => {
  it('shows each camera at the time given', () => {
    const feeds = [
      { id: '1', label: 'camera 1 · chief', frames: [frame('000-t10.000-cam1.png', 10), frame('002-t20.000-cam1.png', 20)] },
      { id: '2', label: 'camera 2', frames: [frame('001-t30.000-cam2.png', 30)] },
    ]
    const panel = mount(CameraPanel, { props: { feeds, time: 25, urlFor: (n: string) => `/f/${n}` } })
    const captions = panel.findAll('figcaption').map((c) => c.text())
    expect(captions[0]).toContain('camera 1 · chief')
    expect(captions[0]).toContain('20')
    expect(panel.findAll('.placeholder').map((p) => p.text())).toEqual(['no frame yet at this time'])
  })
})
