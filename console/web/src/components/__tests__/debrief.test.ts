import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import type { DebriefSeries, FlightTimeline, TimelineEntry } from '@/api/types'
import { categoriesOf, currentIndex, filterEntries, formatT, NO_FILTER } from '@/components/debrief/debrief'
import { plotPanels } from '@/components/debrief/plots'

// ECharts draws to a canvas jsdom lacks; the stand-in maps x pixels to sim seconds one to one.
const fake = {
  setOption: vi.fn(),
  resize: vi.fn(),
  dispose: vi.fn(),
  handlers: {} as Record<string, (e: { offsetX: number; offsetY: number }) => void>,
  getZr() {
    return { on: (name: string, fn: (e: { offsetX: number; offsetY: number }) => void) => (fake.handlers[name] = fn) }
  },
  containPixel: (finder: { gridIndex: number }, [, y]: number[]) => finder.gridIndex === Math.floor(y / 100),
  convertFromPixel: (_: unknown, [x, y]: number[]) => [x, y],
}
vi.mock('echarts/core', () => ({ use: vi.fn(), init: vi.fn(() => fake) }))
vi.mock('echarts/charts', () => ({ LineChart: {} }))
vi.mock('echarts/components', () => ({ GridComponent: {}, MarkAreaComponent: {}, MarkLineComponent: {}, TooltipComponent: {} }))
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }))

const { api } = await import('@/api/client')
const { default: DebriefTimeline } = await import('@/components/debrief/DebriefTimeline.vue')
const { default: DebriefPlots } = await import('@/components/debrief/DebriefPlots.vue')
const { default: DebriefPanel } = await import('@/components/debrief/DebriefPanel.vue')

function entry(id: number, t: number, category: string, severity: TimelineEntry['severity'], vehicle: string | null = 'chief'): TimelineEntry {
  return { id, t, vehicle, category, severity, title: `${category} at ${t}`, detail: '', source: 'events' }
}

const ENTRIES: TimelineEntry[] = [
  entry(0, 0, 'command', 'info'),
  entry(1, 25, 'protection', 'critical'),
  entry(2, 26, 'safe', 'critical'),
  entry(3, 40, 'note', 'info', null),
  entry(4, 50, 'mode', 'info', 'deputy'),
  entry(5, 60, 'grade', 'warning'),
]

const SERIES: DebriefSeries = {
  t: [0, 1, 2],
  attitude_error_deg: [10, 5, 1],
  attitude_reference: 'pointing mode',
  rate_dps: [1, 0.5, 0.1],
  wheel_rads: [10, 20, 30],
  wheels_rads: [
    [10, -1, 0],
    [20, -2, 0],
    [30, -3, 0],
  ],
  battery_percent: [60, 59, 58],
  fcs_mode: [0, 1, 1],
  pointing_mode: ['sun_safe', 'sun_safe', 'nadir'],
}

describe('debrief helpers', () => {
  it('filters by spacecraft, keeping whole-run entries, by category and by severity', () => {
    const ids = (f: Partial<typeof NO_FILTER>) => filterEntries(ENTRIES, { ...NO_FILTER, ...f }).map((e) => e.id)
    expect(ids({})).toEqual([0, 1, 2, 3, 4, 5])
    expect(ids({ vehicle: 'deputy' })).toEqual([3, 4])
    expect(ids({ hidden: ['safe', 'note'] })).toEqual([0, 1, 4, 5])
    expect(ids({ least: 'warning' })).toEqual([1, 2, 5])
    expect(ids({ least: 'critical' })).toEqual([1, 2])
  })

  it('finds the last entry at or before a time', () => {
    expect(currentIndex(ENTRIES, -1)).toBe(-1)
    expect(currentIndex(ENTRIES, 25)).toBe(1)
    expect(currentIndex(ENTRIES, 39.9)).toBe(2)
    expect(currentIndex(ENTRIES, 1e9)).toBe(5)
  })

  it('lists categories in label order and formats times', () => {
    expect(categoriesOf(ENTRIES)).toEqual(['safe', 'protection', 'mode', 'command', 'grade', 'note'])
    expect(formatT(12.34)).toBe('12.3 s')
    expect(formatT(125)).toBe('2:05')
    expect(formatT(3725)).toBe('1:02:05')
  })

  it('plots every wheel with symmetric limits and the battery with in-range limits only', () => {
    const limits = {
      wheel_rads: { bounds: [-95, -80, 80, 95] as [number, number, number, number], label: 'w', unit: 'rad/s', source: '' },
      battery: { bounds: [0.15, 0.3, 1.001, 1.01] as [number, number, number, number], label: 'b', unit: '', source: '' },
    }
    const panels = plotPanels(SERIES, limits)
    expect(panels.map((p) => p.key)).toEqual(['attitude', 'rate', 'wheels', 'battery'])
    expect(panels[2].lines.map((l) => l.data[2][1])).toEqual([30, -3, 0])
    expect(panels[2].limits.map((l) => l.value).sort((a, b) => a - b)).toEqual([-95, -80, 80, 95])
    expect(panels[3].limits.map((l) => l.value).sort((a, b) => a - b)).toEqual([15, 30])
  })

  it('plots the wheel momentum after the wheels, shading each unload span', () => {
    const panels = plotPanels({ ...SERIES, momentum_nms: [0.9, 0.6, 0.3], unload_spans: [[0.5, 2]] }, {})
    expect(panels.map((p) => p.key)).toEqual(['attitude', 'rate', 'wheels', 'momentum', 'battery'])
    const momentum = panels[3]
    expect(momentum.lines[0].data).toEqual([
      [0, 0.9],
      [1, 0.6],
      [2, 0.3],
    ])
    expect(momentum.bands).toEqual([{ from: 0.5, to: 2, label: 'unloading' }])
  })

  it('plots each module telemetry set with its units and the limits of its fields', () => {
    const modules = {
      nav_att: {
        module: 'nav.attOutMsg',
        items: { 'omega_BN_B[0]': [0.05, 0.01, 0.0], 'omega_BN_B[1]': [0.02, 0.0, 0.0], 'sigma_BN[0]': [null, null, null] },
        units: { 'omega_BN_B[0]': 'rad/s', 'omega_BN_B[1]': 'rad/s', 'sigma_BN[0]': '' },
      },
    }
    const limits = {
      'module:nav_att.omega_BN_B': { bounds: [-0.05, -0.02, 0.02, 0.05] as [number, number, number, number], label: 'n', unit: 'rad/s', source: '' },
    }
    const panel = plotPanels({ ...SERIES, modules }, limits).find((p) => p.key === 'module:nav_att')
    expect(panel?.title).toBe('nav_att (rad/s)')
    expect(panel?.lines.map((l) => l.name)).toEqual(['omega_BN_B[0]', 'omega_BN_B[1]'])
    expect(panel?.lines[0].data[1]).toEqual([1, 0.01])
    expect(panel?.limits.map((l) => l.value).sort((a, b) => a - b)).toEqual([-0.05, -0.02, 0.02, 0.05])
  })

  it('leaves the momentum panel out of a record without momentum samples', () => {
    expect(plotPanels(SERIES, {}).some((p) => p.key === 'momentum')).toBe(false)
  })

  it('falls back to the fastest wheel when the samples carry no wheel list', () => {
    const panels = plotPanels({ ...SERIES, wheels_rads: null }, {})
    expect(panels.find((p) => p.key === 'wheels')?.title).toBe('Fastest wheel (rad/s)')
  })
})

describe('DebriefTimeline', () => {
  it('asks to seek to an entry when it is selected', async () => {
    const w = mount(DebriefTimeline, { props: { entries: ENTRIES, vehicles: ['chief', 'deputy'], t: 0 } })
    await w.findAll('[data-test="entry"]')[2].trigger('click')
    expect(w.emitted('seek')).toEqual([[26]])
  })

  it('highlights the entry at the time shown and moves the highlight as time passes', async () => {
    const w = mount(DebriefTimeline, { props: { entries: ENTRIES, vehicles: ['chief'], t: 25.5 } })
    expect(w.find('.current').attributes('data-id')).toBe('1')
    await w.setProps({ t: 45 })
    expect(w.find('.current').attributes('data-id')).toBe('3')
  })

  it('hides a category when its chip is toggled and reports what it shows', async () => {
    const w = mount(DebriefTimeline, { props: { entries: ENTRIES, vehicles: ['chief'], t: 0 } })
    const safe = w.findAll('[data-test="category"]').find((b) => b.text() === 'Safe mode')!
    await safe.trigger('click')
    expect(w.findAll('[data-test="entry"]').map((e) => e.attributes('data-id'))).toEqual(['0', '1', '3', '4', '5'])
    const last = w.emitted('filtered')!.at(-1)![0] as TimelineEntry[]
    expect(last.map((e) => e.id)).not.toContain(2)
  })
})

describe('DebriefPlots', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        disconnect() {}
      },
    )
    fake.setOption.mockClear()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('marks warnings and critical entries, not info, and moves only the cursor with time', async () => {
    const w = mount(DebriefPlots, { props: { series: SERIES, limits: {}, entries: ENTRIES, t: 0, span: [0, 60] } })
    const full = fake.setOption.mock.calls[0][0] as { series: { id: string; markLine?: { data: { xAxis: number }[] } }[] }
    const marks = full.series.find((s) => s.id === 'marks-0')!.markLine!.data.map((d) => d.xAxis)
    expect(marks).toEqual([25, 26, 60])
    await w.setProps({ t: 30 })
    const moved = fake.setOption.mock.calls.at(-1)![0] as { series: { id: string; markLine: { data: { xAxis: number }[] } }[] }
    expect(moved.series.every((s) => s.id.startsWith('now-') && s.markLine.data[0].xAxis === 30)).toBe(true)
  })

  it('asks to seek to the time under a click on a plot', () => {
    const w = mount(DebriefPlots, { props: { series: SERIES, limits: {}, entries: [], t: 0, span: [0, 60] } })
    fake.handlers.click({ offsetX: 42, offsetY: 150 })
    expect(w.emitted('seek')).toEqual([[42]])
  })
})

describe('DebriefPanel', () => {
  beforeEach(() =>
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        disconnect() {}
      },
    ),
  )
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('converts between the track clock and the timeline clock both ways', async () => {
    const timeline: FlightTimeline = {
      vehicles: ['chief'],
      time_origin_s: 100,
      span: [0, 60],
      entries: ENTRIES.filter((e) => e.vehicle !== 'deputy'),
      grade: { met: 1, total: 1, passed: true },
      series: { chief: SERIES },
      limits: { chief: {} },
    }
    vi.spyOn(api, 'flightTimeline').mockResolvedValue(timeline)
    const w = mount(DebriefPanel, { props: { flight: 'drill-20261217T000000Z', time: 126 } })
    await flushPromises()
    await nextTick()
    expect(w.find('.current').attributes('data-id')).toBe('2')
    await w.findAll('[data-test="entry"]')[1].trigger('click')
    expect(w.emitted('seek')).toEqual([[125]])
    expect(w.text()).toContain('grade passed 1/1')
  })
})
