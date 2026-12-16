<script setup lang="ts">
import { computed } from 'vue'
import PickList from '@/components/ui/PickList.vue'
import type { PickItem } from '@/components/ui/pick'
import { dot, norm, ricBasis, sub, toRic, type Vec3 } from '@/globe/math'
import type { Track } from '@/globe/track'

/** The formation in the reference spacecraft's RIC frame: two planes and a pickable readout. */
const props = defineProps<{
  track: Track
  t: number
  reference: number
  colors: string[]
  /** Sim seconds of relative history to draw. */
  history: number
  /** Changes when samples arrive, so history redraws. */
  revision: number
  /** Spacecraft left out of the plot. */
  hidden: number[]
}>()
const emit = defineEmits<{ 'update:hidden': [indices: number[]] }>()

const SIZE = 168
const PAD = 22
const HISTORY_POINTS = 400

interface Row extends PickItem {
  index: number
  now: Vec3
  range: number
  rate: number
}

/** Every other spacecraft's current position and range rate relative to the reference. */
const rows = computed<Row[]>(() => {
  void props.revision
  const track = props.track
  const a = track.state(props.reference, props.t)
  const basis = ricBasis(a.r, a.v)
  return track.header.spacecraft.flatMap((name, k) => {
    if (k === props.reference) return []
    const b = track.state(k, props.t)
    const rho = sub(b.r, a.r)
    const range = norm(rho)
    return [
      {
        key: String(k),
        label: name,
        color: props.colors[k % props.colors.length],
        index: k,
        now: toRic(basis, rho),
        range,
        rate: range > 0 ? dot(rho, sub(b.v, a.v)) / range : 0,
      },
    ]
  })
})

const hiddenSet = computed(() => new Set(props.hidden))
const shownRows = computed(() => rows.value.filter((r) => !hiddenSet.value.has(r.index)))

const checked = computed({
  get: () => shownRows.value.map((r) => r.key),
  set: (keys: string[]) => {
    const on = new Set(keys)
    emit(
      'update:hidden',
      props.track.header.spacecraft.map((_, k) => k).filter((k) => k !== props.reference && !on.has(String(k))),
    )
  },
})

/** Relative history of each shown spacecraft over the trail window, ending at the current point. */
const paths = computed(() => {
  void props.revision
  const track = props.track
  const ref = props.reference
  const [first, last] = track.between(props.t - props.history, props.t)
  const step = Math.max(1, Math.ceil((last - first) / HISTORY_POINTS))
  return shownRows.value.map((row) => {
    const points: Vec3[] = []
    for (let i = first; i < last; i += step) {
      const a = track.stateAt(ref, i)
      const b = track.stateAt(row.index, i)
      points.push(toRic(ricBasis(a.r, a.v), sub(b.r, a.r)))
    }
    points.push(row.now)
    return { row, points }
  })
})

/** A symmetric axis limit with a round number, and the unit it reads best in. */
const scale = computed(() => {
  let extent = 1
  for (const p of paths.value)
    for (const v of p.points) extent = Math.max(extent, Math.abs(v[0]), Math.abs(v[1]), Math.abs(v[2]))
  const raw = extent * 1.15
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  const limit = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((v) => v >= raw) ?? raw
  const km = limit >= 2000
  return { limit, unit: km ? 'km' : 'm', factor: km ? 1e-3 : 1 }
})

function plot(points: Vec3[], x: number, y: number): string {
  const k = (SIZE - 2 * PAD) / 2 / scale.value.limit
  return points.map((p) => `${(SIZE / 2 + p[x] * k).toFixed(1)},${(SIZE / 2 - p[y] * k).toFixed(1)}`).join(' ')
}

function at(p: Vec3, x: number, y: number): { cx: number; cy: number } {
  const k = (SIZE - 2 * PAD) / 2 / scale.value.limit
  return { cx: SIZE / 2 + p[x] * k, cy: SIZE / 2 - p[y] * k }
}

const planes = [
  { key: 'ir', title: 'In-track · radial', x: 1, y: 0, xLabel: 'I', yLabel: 'R' },
  { key: 'ic', title: 'In-track · cross-track', x: 1, y: 2, xLabel: 'I', yLabel: 'C' },
]

function distance(meters: number): string {
  const a = Math.abs(meters)
  if (a >= 10_000) return `${(meters / 1000).toFixed(1)} km`
  if (a >= 1000) return `${(meters / 1000).toFixed(2)} km`
  return `${meters.toFixed(1)} m`
}

const tick = computed(() => {
  const v = scale.value.limit * scale.value.factor
  return `±${Number.isInteger(v) ? v : v.toFixed(1)} ${scale.value.unit}`
})
</script>

<template>
  <section class="ric card" aria-label="Relative motion in the RIC frame">
    <header>
      <span class="title">RIC · relative to <strong>{{ track.header.spacecraft[reference] }}</strong></span>
      <span class="faint mono">{{ tick }}</span>
    </header>
    <p v-if="!rows.length" class="faint empty-note">One spacecraft: nothing flies relative to it.</p>
    <template v-else>
      <div class="planes">
        <figure v-for="p in planes" :key="p.key">
          <svg :viewBox="`0 0 ${SIZE} ${SIZE}`" role="img" :aria-label="p.title">
            <rect :x="PAD" :y="PAD" :width="SIZE - 2 * PAD" :height="SIZE - 2 * PAD" class="frame" />
            <line :x1="PAD" :y1="SIZE / 2" :x2="SIZE - PAD" :y2="SIZE / 2" class="axis" />
            <line :x1="SIZE / 2" :y1="PAD" :x2="SIZE / 2" :y2="SIZE - PAD" class="axis" />
            <text :x="SIZE - PAD + 4" :y="SIZE / 2 + 4" class="axis-label">{{ p.xLabel }}</text>
            <text :x="SIZE / 2 - 4" :y="PAD - 6" class="axis-label">{{ p.yLabel }}</text>
            <circle :cx="SIZE / 2" :cy="SIZE / 2" r="3.5" class="origin" />
            <g v-for="s in paths" :key="s.row.index">
              <polyline :points="plot(s.points, p.x, p.y)" :stroke="s.row.color" class="path" />
              <circle v-bind="at(s.row.now, p.x, p.y)" r="4" :fill="s.row.color" class="now" />
            </g>
          </svg>
          <figcaption class="faint">{{ p.title }}</figcaption>
        </figure>
      </div>
      <PickList v-model="checked" :items="rows" placeholder="Find a spacecraft" max-height="180px">
        <template #header>
          <div class="cols head" aria-hidden="true">
            <span class="who">{{ shownRows.length }} of {{ rows.length }} shown</span>
            <span>Range</span>
            <span>Rate</span>
            <span>R</span>
            <span>I</span>
            <span>C</span>
          </div>
        </template>
        <template #row="{ item }">
          <span class="cols">
            <span class="who"><span class="swatch" :style="{ background: item.color }" />{{ item.label }}</span>
            <span class="mono">{{ distance(item.range) }}</span>
            <span class="mono">{{ item.rate.toFixed(3) }}</span>
            <span class="mono">{{ distance(item.now[0]) }}</span>
            <span class="mono">{{ distance(item.now[1]) }}</span>
            <span class="mono">{{ distance(item.now[2]) }}</span>
          </span>
        </template>
      </PickList>
    </template>
  </section>
</template>

<style scoped>
.ric {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  background: rgba(10, 12, 18, 0.82);
  backdrop-filter: blur(10px);
  border-color: rgba(255, 255, 255, 0.08);
  color: #e7eaf2;
}
header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--space-3);
  font-size: 12.5px;
}
.title strong {
  font-weight: 600;
}
.planes {
  display: flex;
  gap: var(--space-2);
}
figure {
  margin: 0;
  flex: 1;
  min-width: 0;
}
svg {
  width: 100%;
  display: block;
}
figcaption {
  text-align: center;
  font-size: 11px;
}
.frame {
  fill: rgba(255, 255, 255, 0.02);
  stroke: rgba(255, 255, 255, 0.08);
}
.axis {
  stroke: rgba(168, 216, 255, 0.25);
  stroke-dasharray: 2 3;
}
.axis-label {
  fill: rgba(168, 216, 255, 0.7);
  font-size: 10px;
  font-weight: 600;
}
.origin {
  fill: #fff;
}
.path {
  fill: none;
  stroke-width: 1.4;
  stroke-opacity: 0.8;
}
.now {
  stroke: #000;
  stroke-width: 1.5;
}
.cols {
  flex: 1;
  min-width: 0;
  display: grid;
  grid-template-columns: minmax(64px, 1fr) 62px 48px 58px 58px 58px;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
}
.cols > span:not(.who) {
  text-align: right;
  white-space: nowrap;
}
.head {
  padding: 0 36px 0 30px;
  color: #9aa3b8;
  font-size: 11px;
}
.who {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.swatch {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.empty-note {
  margin: 0;
  font-size: 12px;
}
</style>
