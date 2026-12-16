import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import RicChart from '@/components/globe/RicChart.vue'
import type { Relative } from '@/globe/relative'

const series: Relative[] = [
  {
    index: 1,
    name: 'deputy',
    color: '#ffb454',
    ric: [-5, 100, 2],
    range: 100.1,
    rate: 0,
    path: [
      { t: 0, ric: [-5, 100, 2] },
      { t: 60, ric: [-5, 100, 2] },
    ],
  },
  {
    index: 2,
    name: 'trailer',
    color: '#7ee787',
    ric: [10, -150, -40],
    range: 155,
    rate: 0.1,
    path: [
      { t: 0, ric: [8, -120, -30] },
      { t: 60, ric: [10, -150, -40] },
    ],
  },
]

/** Hover at the centre of the `i`-th current-position marker. */
async function hoverMarker(w: ReturnType<typeof mount>, i: number): Promise<void> {
  const dot = w.findAll('circle.now')[i]
  const x = Number(dot.attributes('cx'))
  const y = Number(dot.attributes('cy'))
  await w.find('svg').trigger('mousemove', { clientX: x + 2, clientY: y - 1 })
}

describe('RicChart', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe(): void {}
        disconnect(): void {}
      },
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('shows the values of the point under the cursor', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief' } })
    await hoverMarker(w, 1)
    const tip = w.find('.tip')
    expect(tip.exists(), 'a tooltip near the trailer marker').toBe(true)
    expect(tip.text()).toContain('trailer')
    expect(tip.text()).toContain('relative to chief')
    expect(tip.text()).toContain('-150.0 m')
    expect(tip.text()).toContain('-40.0 m')
  })

  it('reads the newest sample when a spacecraft holds station', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ic', reference: 'chief' } })
    await hoverMarker(w, 0)
    expect(w.find('.tip').text()).toContain('T+1:00')
  })

  it('shows no tooltip away from every point and clears it on leave', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief' } })
    await w.find('svg').trigger('mousemove', { clientX: 80, clientY: 30 })
    expect(w.find('.tip').exists(), 'no tooltip far from the points').toBe(false)
    await hoverMarker(w, 0)
    expect(w.find('.tip').exists()).toBe(true)
    await w.find('svg').trigger('mouseleave')
    expect(w.find('.tip').exists(), 'tooltip after mouseleave').toBe(false)
  })

  it('emits expand from the full-screen button', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief', compact: true, expandable: true } })
    await w.find('button.expand').trigger('click')
    expect(w.emitted('expand')).toHaveLength(1)
  })
})
