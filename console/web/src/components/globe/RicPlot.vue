<script setup lang="ts">
import { computed } from 'vue'
import { dot, norm, ricBasis, sub, toRic, type Vec3 } from '@/globe/math'
import type { Track } from '@/globe/track'

/** The formation in the reference spacecraft's RIC frame: two planes and a readout. */
const props = defineProps<{
  track: Track
  t: number
  reference: number
  colors: string[]
  /** Sim seconds of relative history to draw. */
  history: number
  /** Changes when samples arrive, so history redraws. */
  revision: number
}>()

const SIZE = 168
const PAD = 22
const HISTORY_POINTS = 400

interface Series {
  index: number
  name: string
  color: string
  points: Vec3[]
  now: Vec3
  range: number
  rate: number
}

const series = computed<Series[]>(() => {
  void props.revision
  const track = props.track
  const ref = props.reference
  const relative = (k: number, at: number | null, i: number | null): Vec3 => {
    const a = i === null ? track.state(ref, at!) : track.stateAt(ref, i)
    const b = i === null ? track.state(k, at!) : track.stateAt(k, i)
    return toRic(ricBasis(a.r, a.v), sub(b.r, a.r))
  }
  const [first, last] = track.between(props.t - props.history, props.t)
  const step = Math.max(1, Math.ceil((last - first) / HISTORY_POINTS))
  return track.header.spacecraft.flatMap((name, k) => {
    if (k === ref) return []
    const points: Vec3[] = []
    for (let i = first; i < last; i += step) points.push(relative(k, null, i))
    const now = relative(k, props.t, null)
    points.push(now)
    const a = track.state(ref, props.t)
    const b = track.state(k, props.t)
    const rho = sub(b.r, a.r)
    const range = norm(rho)
    const rate = range > 0 ? dot(rho, sub(b.v, a.v)) / range : 0
    return [{ index: k, name, color: props.colors[k % props.colors.length], points, now, range, rate }]
  })
})

/** A symmetric axis limit with a round number, and the unit it reads best in. */
const scale = computed(() => {
  let extent = 1
  for (const s of series.value) for (const p of s.points) extent = Math.max(extent, Math.abs(p[0]), Math.abs(p[1]), Math.abs(p[2]))
  const raw = extent * 1.15
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  const limit = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((v) => v >= raw) ?? raw
  const km = limit >= 2000
  return { limit, unit: km ? 'km' : 'm', factor: km ? 1e-3 : 1 }
})

function plot(points: Vec3[], x: number, y: number): string {
  const half = (SIZE - 2 * PAD) / 2
  const k = half / scale.value.limit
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
    <p v-if="!series.length" class="faint empty-note">One spacecraft: nothing flies relative to it.</p>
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
            <g v-for="s in series" :key="s.index">
              <polyline :points="plot(s.points, p.x, p.y)" :stroke="s.color" class="path" />
              <circle v-bind="at(s.now, p.x, p.y)" r="4" :fill="s.color" class="now" />
            </g>
          </svg>
          <figcaption class="faint">{{ p.title }}</figcaption>
        </figure>
      </div>
      <table class="readout">
        <thead>
          <tr>
            <th />
            <th>Range</th>
            <th>Rate</th>
            <th>R</th>
            <th>I</th>
            <th>C</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in series" :key="s.index">
            <td>
              <span class="swatch" :style="{ background: s.color }" />{{ s.name }}
            </td>
            <td class="mono">{{ distance(s.range) }}</td>
            <td class="mono">{{ s.rate.toFixed(3) }} m/s</td>
            <td class="mono">{{ distance(s.now[0]) }}</td>
            <td class="mono">{{ distance(s.now[1]) }}</td>
            <td class="mono">{{ distance(s.now[2]) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
  </section>
</template>

<style scoped>
.ric {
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
  margin-bottom: var(--space-2);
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
.readout {
  width: 100%;
  margin-top: var(--space-2);
  border-collapse: collapse;
  font-size: 11.5px;
}
.readout th {
  text-align: right;
  font-weight: 500;
  color: #9aa3b8;
  padding: 2px 4px;
}
.readout td {
  text-align: right;
  padding: 2px 4px;
  white-space: nowrap;
}
.readout td:first-child,
.readout th:first-child {
  text-align: left;
}
.swatch {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-right: 6px;
}
.empty-note {
  margin: 0;
  font-size: 12px;
}
</style>
