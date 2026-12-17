<script setup lang="ts">
import { LineChart } from 'echarts/charts'
import { GridComponent, MarkAreaComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import type { DebriefLimit, DebriefSeries, TimelineEntry } from '@/api/types'
import { plotPanels, type Panel } from './plots'

echarts.use([LineChart, GridComponent, MarkAreaComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

/** Attitude error, rate, wheels, momentum and battery of one spacecraft, marked with its events. */
const props = defineProps<{
  series: DebriefSeries
  limits: Record<string, DebriefLimit>
  /** Entries to mark; info entries are left out. */
  entries: TimelineEntry[]
  /** Sim seconds from the start of the run shown now. */
  t: number
  span: [number, number] | null
}>()
const emit = defineEmits<{ seek: [t: number] }>()

const TEXT = '#8b93a7'
const GRID_LINE = 'rgba(255, 255, 255, 0.06)'
const SEVERITY_COLORS: Record<string, string> = { warning: '#f5b84a', critical: '#ff6b7a' }
const WHEEL_COLORS = ['#8ab4ff', '#7ee787', '#ffb454', '#d2a8ff', '#ff7b72', '#79c0ff']
const LIMIT_COLORS = { yellow: 'rgba(245, 184, 74, 0.6)', red: 'rgba(255, 107, 122, 0.7)' }
const BAND_COLOR = 'rgba(126, 231, 135, 0.14)'

const host = ref<HTMLElement | null>(null)
const chart = shallowRef<echarts.ECharts | null>(null)
let observer: ResizeObserver | null = null

const panels = computed<Panel[]>(() => plotPanels(props.series, props.limits))
const marks = computed(() => props.entries.filter((e) => e.severity !== 'info'))

function layout(count: number): { top: string; height: string }[] {
  const gap = 4
  const each = (100 - 4 - gap * (count - 1)) / count
  return Array.from({ length: count }, (_, i) => ({ top: `${2 + i * (each + gap)}%`, height: `${each}%` }))
}

function option(): echarts.EChartsCoreOption {
  const ps = panels.value
  const boxes = layout(ps.length)
  const [min, max] = props.span ?? [undefined, undefined]
  const series: Record<string, unknown>[] = []
  ps.forEach((p, i) => {
    p.lines.forEach((line, k) => {
      series.push({
        id: `${p.key}-${k}`,
        name: line.name,
        type: 'line',
        xAxisIndex: i,
        yAxisIndex: i,
        showSymbol: false,
        sampling: 'lttb',
        animation: false,
        lineStyle: { width: 1.3, color: p.lines.length > 1 ? WHEEL_COLORS[k % WHEEL_COLORS.length] : '#8ab4ff' },
        itemStyle: { color: p.lines.length > 1 ? WHEEL_COLORS[k % WHEEL_COLORS.length] : '#8ab4ff' },
        data: line.data,
        markLine:
          k === 0 && p.limits.length
            ? {
                silent: true,
                symbol: 'none',
                label: { show: false },
                data: p.limits.map((l) => ({ yAxis: l.value, lineStyle: { color: LIMIT_COLORS[l.zone], type: 'dashed', width: 1 } })),
              }
            : undefined,
        markArea:
          k === 0 && p.bands?.length
            ? {
                silent: true,
                itemStyle: { color: BAND_COLOR },
                label: { show: false },
                data: p.bands.map((b) => [{ name: b.label, xAxis: b.from }, { xAxis: b.to }]),
              }
            : undefined,
      })
    })
    series.push({
      id: `marks-${i}`,
      type: 'line',
      xAxisIndex: i,
      yAxisIndex: i,
      data: [],
      markLine: {
        symbol: 'none',
        animation: false,
        label: { show: false },
        emphasis: { label: { show: true, formatter: '{b}', color: '#e7eaf2', fontSize: 11 } },
        data: marks.value.map((e) => ({
          name: e.title,
          xAxis: e.t,
          lineStyle: { color: SEVERITY_COLORS[e.severity], width: 1, type: 'solid', opacity: 0.55 },
        })),
      },
    })
    series.push(nowSeries(i))
  })
  return {
    animation: false,
    tooltip: { trigger: 'axis', axisPointer: { type: 'line' }, valueFormatter: (v: unknown) => (typeof v === 'number' ? v.toPrecision(4) : String(v)) },
    grid: boxes.map((b) => ({ left: 64, right: 12, top: b.top, height: b.height })),
    xAxis: ps.map((_, i) => ({
      type: 'value',
      gridIndex: i,
      min,
      max,
      axisLabel: { show: i === ps.length - 1, color: TEXT, fontSize: 10 },
      axisTick: { show: false },
      splitLine: { lineStyle: { color: GRID_LINE } },
    })),
    yAxis: ps.map((p, i) => ({
      type: 'value',
      gridIndex: i,
      name: p.title,
      nameLocation: 'middle',
      nameGap: 48,
      nameTextStyle: { color: '#aab2c5', fontSize: 10 },
      scale: true,
      splitNumber: 2,
      axisLabel: { color: TEXT, fontSize: 10 },
      splitLine: { lineStyle: { color: GRID_LINE } },
    })),
    series,
  }
}

function nowSeries(i: number): Record<string, unknown> {
  return {
    id: `now-${i}`,
    type: 'line',
    xAxisIndex: i,
    yAxisIndex: i,
    data: [],
    markLine: {
      silent: true,
      symbol: 'none',
      animation: false,
      label: { show: false },
      lineStyle: { color: '#e7eaf2', width: 1.5, type: 'solid' },
      data: [{ xAxis: props.t }],
    },
  }
}

function draw(): void {
  chart.value?.setOption(option(), { notMerge: true })
}

/** Move only the time cursor, which happens every frame during playback. */
function moveCursor(): void {
  chart.value?.setOption({ series: panels.value.map((_, i) => nowSeries(i)) })
}

/** The sim time under a click on any plot, or null outside them. */
function timeAt(x: number, y: number): number | null {
  const c = chart.value
  if (!c) return null
  for (let i = 0; i < panels.value.length; i++) {
    if (!c.containPixel({ gridIndex: i }, [x, y])) continue
    const value = c.convertFromPixel({ gridIndex: i }, [x, y]) as number[] | null
    if (value && Number.isFinite(value[0])) return value[0]
  }
  return null
}

onMounted(() => {
  if (!host.value) return
  chart.value = echarts.init(host.value, undefined, { renderer: 'canvas' })
  chart.value.getZr().on('click', (event: { offsetX: number; offsetY: number }) => {
    const at = timeAt(event.offsetX, event.offsetY)
    if (at !== null) emit('seek', at)
  })
  draw()
  observer = new ResizeObserver(() => chart.value?.resize())
  observer.observe(host.value)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  chart.value?.dispose()
})
watch([panels, marks, () => props.span], draw)
watch(() => props.t, moveCursor)

defineExpose({ timeAt })
</script>

<template>
  <div class="debrief-plots">
    <div ref="host" class="host" data-test="plots" />
    <p v-if="!panels.length" class="faint none">This flight sampled none of the plotted quantities.</p>
  </div>
</template>

<style scoped>
.debrief-plots {
  position: relative;
  height: 100%;
  min-height: 0;
}
.host {
  position: absolute;
  inset: 0;
}
.none {
  position: absolute;
  inset: 40% 0 auto;
  text-align: center;
  font-size: 12px;
}
</style>
