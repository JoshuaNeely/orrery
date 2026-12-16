<script setup lang="ts">
import { Maximize2 } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { norm } from '@/globe/math'
import { formatDistance, niceTicks, roundLimit, tickLabel, type RelPoint, type Relative } from '@/globe/relative'
import { formatElapsed } from '@/globe/time'

/** One plane of relative motion with in-track across; hovering a point reads its values. */
const props = withDefaults(
  defineProps<{
    series: Relative[]
    plane: 'ir' | 'ic'
    reference: string
    /** A small square chart with no tick labels. */
    compact?: boolean
    /** The same scale on both axes, so shapes are true. */
    equal?: boolean
    expandable?: boolean
  }>(),
  { compact: false, equal: false, expandable: false },
)
defineEmits<{ expand: [] }>()

const box = ref<HTMLElement | null>(null)
const width = ref(300)
const height = ref(300)
let observer: ResizeObserver | null = null
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    width.value = Math.max(80, entry.contentRect.width)
    height.value = props.compact ? width.value : Math.max(120, entry.contentRect.height)
  })
  if (box.value) observer.observe(box.value)
})
onBeforeUnmount(() => observer?.disconnect())

/** RIC components on each axis: in-track across, radial or cross-track up. */
const axes = computed(() => (props.plane === 'ir' ? { x: 1, y: 0, yName: 'Radial' } : { x: 1, y: 2, yName: 'Cross-track' }))
const margin = computed(() => (props.compact ? { l: 14, r: 14, t: 14, b: 14 } : { l: 72, r: 24, t: 20, b: 44 }))
const plotW = computed(() => width.value - margin.value.l - margin.value.r)
const plotH = computed(() => height.value - margin.value.t - margin.value.b)

const limits = computed(() => {
  let x = 0
  let y = 0
  for (const s of props.series)
    for (const p of s.path) {
      x = Math.max(x, Math.abs(p.ric[axes.value.x]))
      y = Math.max(y, Math.abs(p.ric[axes.value.y]))
    }
  if (!props.equal) return { x: roundLimit(x), y: roundLimit(y) }
  // Equal scale: metres per pixel match, so the wider axis sets both.
  const perPx = Math.max(roundLimit(x) / (plotW.value / 2), roundLimit(y) / (plotH.value / 2))
  return { x: (perPx * plotW.value) / 2, y: (perPx * plotH.value) / 2 }
})

const px = (v: number) => margin.value.l + plotW.value / 2 + (v / limits.value.x) * (plotW.value / 2)
const py = (v: number) => margin.value.t + plotH.value / 2 - (v / limits.value.y) * (plotH.value / 2)

const xTicks = computed(() => niceTicks(-limits.value.x, limits.value.x, Math.max(2, Math.round(plotW.value / 110))))
const yTicks = computed(() => niceTicks(-limits.value.y, limits.value.y, Math.max(2, Math.round(plotH.value / 70))))

function polyline(path: RelPoint[]): string {
  return path.map((p) => `${px(p.ric[axes.value.x]).toFixed(1)},${py(p.ric[axes.value.y]).toFixed(1)}`).join(' ')
}

// ---- hover ------------------------------------------------------------------------------

const hover = ref<{ series: Relative; point: RelPoint; x: number; y: number } | null>(null)

function onMove(event: MouseEvent): void {
  const rect = (event.currentTarget as SVGElement).getBoundingClientRect()
  const mx = event.clientX - rect.left
  const my = event.clientY - rect.top
  let best: typeof hover.value = null
  let bestD = (props.compact ? 10 : 16) ** 2
  for (const s of props.series)
    for (const p of s.path) {
      const x = px(p.ric[axes.value.x])
      const y = py(p.ric[axes.value.y])
      const d = (x - mx) ** 2 + (y - my) ** 2
      // Ties go to the later point, so a spacecraft holding station reads its current values.
      if (d <= bestD) {
        bestD = d
        best = { series: s, point: p, x, y }
      }
    }
  hover.value = best
}

/** The tooltip sits beside the point, flipped to stay inside the chart. */
const tipStyle = computed(() => {
  const h = hover.value
  if (!h) return {}
  const left = h.x > width.value * 0.6
  const top = h.y > height.value * 0.6
  return {
    left: left ? undefined : `${h.x + 12}px`,
    right: left ? `${width.value - h.x + 12}px` : undefined,
    top: top ? undefined : `${h.y + 12}px`,
    bottom: top ? `${height.value - h.y + 12}px` : undefined,
  }
})
</script>

<template>
  <div ref="box" class="chart" :class="{ compact }">
    <svg :width="width" :height="height" role="img" :aria-label="`${axes.yName} against in-track`" @mousemove="onMove" @mouseleave="hover = null">
      <rect :x="margin.l" :y="margin.t" :width="plotW" :height="plotH" class="frame" />
      <template v-if="!compact">
        <g v-for="v in xTicks" :key="`x${v}`">
          <line :x1="px(v)" :x2="px(v)" :y1="margin.t" :y2="margin.t + plotH" class="grid" />
          <text :x="px(v)" :y="margin.t + plotH + 16" class="tick" text-anchor="middle">{{ tickLabel(v, limits.x) }}</text>
        </g>
        <g v-for="v in yTicks" :key="`y${v}`">
          <line :x1="margin.l" :x2="margin.l + plotW" :y1="py(v)" :y2="py(v)" class="grid" />
          <text :x="margin.l - 8" :y="py(v) + 4" class="tick" text-anchor="end">{{ tickLabel(v, limits.y) }}</text>
        </g>
        <text :x="margin.l + plotW / 2" :y="height - 6" class="title" text-anchor="middle">In-track (I)</text>
        <text :x="14" :y="margin.t + plotH / 2" class="title" text-anchor="middle" :transform="`rotate(-90 14 ${margin.t + plotH / 2})`">
          {{ axes.yName }} ({{ plane === 'ir' ? 'R' : 'C' }})
        </text>
      </template>
      <line :x1="margin.l" :x2="margin.l + plotW" :y1="py(0)" :y2="py(0)" class="axis" />
      <line :x1="px(0)" :x2="px(0)" :y1="margin.t" :y2="margin.t + plotH" class="axis" />
      <template v-if="compact">
        <text :x="margin.l + plotW + 3" :y="py(0) + 4" class="axis-label">I</text>
        <text :x="px(0) - 3" :y="margin.t - 4" class="axis-label">{{ plane === 'ir' ? 'R' : 'C' }}</text>
      </template>
      <g v-for="s in series" :key="s.index">
        <polyline :points="polyline(s.path)" :stroke="s.color" class="path" />
        <circle
          v-if="s.path.length"
          :cx="px(s.ric[axes.x])"
          :cy="py(s.ric[axes.y])"
          :r="compact ? 3.5 : 5"
          :fill="s.color"
          class="now"
        />
      </g>
      <circle :cx="px(0)" :cy="py(0)" :r="compact ? 3.5 : 5" class="origin" />
      <template v-if="hover">
        <line v-if="!compact" :x1="hover.x" :x2="hover.x" :y1="margin.t" :y2="margin.t + plotH" class="cross" />
        <line v-if="!compact" :x1="margin.l" :x2="margin.l + plotW" :y1="hover.y" :y2="hover.y" class="cross" />
        <circle :cx="hover.x" :cy="hover.y" r="7" :stroke="hover.series.color" class="ring" />
      </template>
    </svg>
    <div v-if="hover" class="tip" :style="tipStyle" role="tooltip">
      <div class="who"><span class="swatch" :style="{ background: hover.series.color }" />{{ hover.series.name }}</div>
      <div class="faint when">{{ formatElapsed(hover.point.t) }} · relative to {{ reference }}</div>
      <dl>
        <dt>R</dt>
        <dd>{{ formatDistance(hover.point.ric[0]) }}</dd>
        <dt>I</dt>
        <dd>{{ formatDistance(hover.point.ric[1]) }}</dd>
        <dt>C</dt>
        <dd>{{ formatDistance(hover.point.ric[2]) }}</dd>
        <dt>Range</dt>
        <dd>{{ formatDistance(norm(hover.point.ric)) }}</dd>
      </dl>
    </div>
    <button v-if="expandable" class="expand" :aria-label="`Open the ${axes.yName.toLowerCase()} plot full screen`" title="Full screen" @click="$emit('expand')">
      <Maximize2 />
    </button>
  </div>
</template>

<style scoped>
.chart {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
}
.chart.compact {
  height: auto;
}
svg {
  display: block;
  cursor: crosshair;
}
.frame {
  fill: rgba(255, 255, 255, 0.02);
  stroke: rgba(255, 255, 255, 0.08);
}
.grid {
  stroke: rgba(255, 255, 255, 0.06);
}
.axis {
  stroke: rgba(168, 216, 255, 0.3);
  stroke-dasharray: 2 3;
}
.tick {
  fill: #8b93a7;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.title {
  fill: #aab2c5;
  font-size: 12px;
}
.axis-label {
  fill: rgba(168, 216, 255, 0.7);
  font-size: 10px;
  font-weight: 600;
}
.path {
  fill: none;
  stroke-width: 1.4;
  stroke-opacity: 0.8;
}
.chart:not(.compact) .path {
  stroke-width: 1.8;
}
.now {
  stroke: #000;
  stroke-width: 1.5;
}
.origin {
  fill: #fff;
}
.cross {
  stroke: rgba(255, 255, 255, 0.25);
  stroke-dasharray: 3 3;
  pointer-events: none;
}
.ring {
  fill: none;
  stroke-width: 2;
  pointer-events: none;
}
.tip {
  position: absolute;
  z-index: 5;
  min-width: 150px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(14, 16, 24, 0.95);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
  color: #e7eaf2;
  font-size: 12px;
  pointer-events: none;
  white-space: nowrap;
}
.who {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}
.swatch {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.when {
  margin: 2px 0 6px;
  font-size: 11px;
}
dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 12px;
  margin: 0;
}
dt {
  color: #9aa3b8;
}
dd {
  margin: 0;
  text-align: right;
  font-family: var(--font-mono, monospace);
  font-variant-numeric: tabular-nums;
}
.expand {
  position: absolute;
  top: 2px;
  right: 2px;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 5px;
  background: rgba(0, 0, 0, 0.4);
  color: #c8cfdd;
  cursor: pointer;
  opacity: 0.7;
}
.expand:hover {
  opacity: 1;
  background: rgba(124, 140, 255, 0.3);
}
.expand svg {
  width: 13px;
  height: 13px;
}
</style>
