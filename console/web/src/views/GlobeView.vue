<script setup lang="ts">
import {
  ArrowLeft,
  CircleAlert,
  Crosshair,
  LoaderCircle,
  LocateFixed,
  PanelRightClose,
  PanelRightOpen,
  Pause,
  Play,
  Radio,
  Search,
  SkipBack,
  X,
} from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { RouterLink } from 'vue-router'
import RicPlot from '@/components/globe/RicPlot.vue'
import { apply, geodetic, norm } from '@/globe/math'
import { GlobeScene, SPACECRAFT_COLORS, type EarthStyle, type SceneOptions, type ViewFrame } from '@/globe/scene'
import { epochLabel, formatElapsed } from '@/globe/time'
import { useTrack, type TrackSource } from '@/globe/useTrack'

const props = defineProps<{ id?: string; name?: string }>()

const source = computed<TrackSource>(() =>
  props.id ? { kind: 'run', id: props.id } : { kind: 'flight', name: props.name ?? '' },
)
const back = computed(() => (props.id ? `/runs/${encodeURIComponent(props.id)}` : `/flights/${props.name}`))
const { track, live, loading, error, revision } = useTrack(source)

// ---- settings, kept between visits ----------------------------------------------------

const STORAGE = 'orrery-globe'
const TRAILS = [
  { label: '10 min', seconds: 600 },
  { label: '30 min', seconds: 1800 },
  { label: '90 min', seconds: 5400 },
  { label: '6 h', seconds: 21600 },
]
const SPEEDS = [1, 10, 60, 300, 1000, 5000]
const saved = (() => {
  try {
    return JSON.parse(localStorage.getItem(STORAGE) ?? '{}') as Partial<SceneOptions & { ric: boolean }>
  } catch {
    return {}
  }
})()
const options = reactive<SceneOptions>({
  style: saved.style ?? 'dark',
  frame: saved.frame ?? 'fixed',
  trails: saved.trails ?? true,
  labels: saved.labels ?? true,
  stations: saved.stations ?? true,
  axes: saved.axes ?? true,
  grid: saved.grid ?? true,
  trailSeconds: saved.trailSeconds ?? 5400,
})
const showRic = ref(saved.ric ?? true)
/** Spacecraft left out of the RIC panel and the RIC frame. */
const ricHidden = ref<number[]>([])
watch([options, showRic], () => localStorage.setItem(STORAGE, JSON.stringify({ ...options, ric: showRic.value })), {
  deep: true,
})

const styles: { value: EarthStyle; label: string }[] = [
  { value: 'dark', label: 'Dark' },
  { value: 'muted', label: 'Muted' },
  { value: 'natural', label: 'Natural' },
]
const frames: { value: ViewFrame; label: string }[] = [
  { value: 'fixed', label: 'Earth-fixed' },
  { value: 'inertial', label: 'Inertial' },
  { value: 'ric', label: 'RIC' },
]
const toggles: { key: 'trails' | 'labels' | 'stations' | 'axes' | 'grid'; label: string }[] = [
  { key: 'trails', label: 'Trails' },
  { key: 'labels', label: 'Labels' },
  { key: 'stations', label: 'Ground stations' },
  { key: 'axes', label: 'Body axes of the selected spacecraft' },
  { key: 'grid', label: 'Latitude and longitude grid' },
]

// ---- scene ----------------------------------------------------------------------------

const host = ref<HTMLElement | null>(null)
const scene = shallowRef<GlobeScene | null>(null)
const sceneError = ref<string | null>(null)
const selected = ref<number | null>(0)
const followed = ref<number | null>(null)
const panelOpen = ref(window.innerWidth > 760)

onMounted(() => {
  try {
    if (!host.value) return
    scene.value = new GlobeScene(host.value, options, {
      select: (index) => select(index),
      track: (index) => follow(index),
      error: (message) => (sceneError.value = message),
    })
    if (track.value) adoptTrack()
    loop = requestAnimationFrame(frame)
  } catch (err) {
    sceneError.value = err instanceof Error ? err.message : String(err)
  }
})
onBeforeUnmount(() => {
  cancelAnimationFrame(loop)
  scene.value?.destroy()
})

watch(options, () => {
  scene.value?.setOptions(options)
  dirty = true
})

function select(index: number | null): void {
  selected.value = index
  scene.value?.setSelected(index)
  dirty = true
}

function follow(index: number): void {
  select(index)
  followed.value = index
  scene.value?.follow(index)
  dirty = true
}

function release(): void {
  followed.value = null
  scene.value?.release()
  dirty = true
}

/** Back to the selected spacecraft, or to the whole Earth when none is selected. */
function recenter(): void {
  if (selected.value !== null) follow(selected.value)
  else {
    followed.value = null
    scene.value?.showEarth()
    dirty = true
  }
}

// ---- time -----------------------------------------------------------------------------

const t = ref(0)
/** `t` at a few updates a second, for the panels that need not move every frame. */
const slowT = ref(0)
const playing = ref(false)
const speed = ref(60)
const following = ref(false)
let loop = 0
let lastWall = 0
let lastPanel = 0
let dirty = true
/** Sim seconds that arrive per wall second while following a live run. */
let arrivalRate = 0
let lastArrival: { wall: number; end: number } | null = null

const start = computed(() => {
  void revision.value
  return track.value?.start ?? 0
})
const end = computed(() => {
  void revision.value
  return track.value?.end ?? 0
})
const hasSamples = computed(() => {
  void revision.value
  return (track.value?.samples.length ?? 0) > 0
})
/** How far behind the newest sample a live view stays, so motion is interpolated. */
const lag = computed(() => (track.value ? track.value.header.period_s * 1.5 : 0))

function adoptTrack(): void {
  const tr = track.value
  if (!tr || !scene.value) return
  scene.value.setTrack(tr)
  scene.value.setSelected(selected.value)
  followed.value = null
  const duration = (tr.end ?? 0) - (tr.start ?? 0)
  speed.value = SPEEDS.find((s) => duration / s <= 180) ?? SPEEDS[SPEEDS.length - 1]
  if (live.value) {
    following.value = true
    t.value = Math.max(tr.start ?? 0, (tr.end ?? 0) - lag.value)
  } else {
    t.value = tr.start ?? 0
    playing.value = false
  }
  dirty = true
}

watch(track, (tr, old) => {
  if (tr && tr !== old) {
    ricHidden.value = []
    adoptTrack()
  }
})

watch(ricHidden, (hidden) => {
  scene.value?.setRicHidden(hidden)
  dirty = true
})

watch(revision, () => {
  const now = performance.now()
  const e = end.value
  if (lastArrival && e > lastArrival.end) {
    const rate = (e - lastArrival.end) / Math.max((now - lastArrival.wall) / 1000, 1e-3)
    arrivalRate = arrivalRate ? arrivalRate * 0.7 + rate * 0.3 : rate
  }
  lastArrival = { wall: now, end: e }
  dirty = true
})

watch(live, (isLive) => {
  if (!isLive) following.value = false
})

function frame(now: number): void {
  const dt = lastWall ? Math.min((now - lastWall) / 1000, 0.25) : 0
  lastWall = now
  const tr = track.value
  if (tr && tr.samples.length) {
    const before = t.value
    if (following.value && live.value) {
      const target = Math.max(start.value, end.value - lag.value)
      t.value = Math.min(target, t.value + dt * arrivalRate + (target - t.value) * (1 - Math.exp(-dt / 2)))
    } else if (playing.value) {
      t.value = Math.min(t.value + dt * speed.value, end.value)
      if (t.value >= end.value) {
        playing.value = false
        if (live.value) following.value = true
      }
    }
    if (t.value !== before || dirty) {
      scene.value?.update(t.value)
      dirty = false
    }
    if (now - lastPanel > 125) {
      lastPanel = now
      slowT.value = t.value
    }
  }
  loop = requestAnimationFrame(frame)
}

function togglePlay(): void {
  if (following.value) {
    following.value = false
    playing.value = false
    return
  }
  if (!playing.value && t.value >= end.value) t.value = start.value
  playing.value = !playing.value
}

function goLive(): void {
  following.value = true
  playing.value = false
  dirty = true
}

function scrub(event: Event): void {
  t.value = Number((event.target as HTMLInputElement).value)
  following.value = false
  dirty = true
}

function rewind(): void {
  t.value = start.value
  following.value = false
  dirty = true
}

function onKey(event: KeyboardEvent): void {
  if ((event.target as HTMLElement).closest('input, select, textarea')) return
  if (event.key === ' ') {
    event.preventDefault()
    togglePlay()
  } else if (event.key === 'Escape') release()
  else if (event.key === 'c') recenter()
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

// ---- panels ---------------------------------------------------------------------------

const rows = computed(() => {
  void revision.value
  const tr = track.value
  if (!tr || !tr.samples.length) return []
  const pfix = tr.pfix(slowT.value)
  return tr.header.spacecraft.map((name, k) => {
    const s = tr.state(k, slowT.value)
    const where = geodetic(apply(pfix, s.r))
    return {
      name,
      index: k,
      color: SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length],
      altitude: where.alt / 1000,
      speed: norm(s.v) / 1000,
      lat: where.lat,
      lon: where.lon,
    }
  })
})
const query = ref('')
const visibleRows = computed(() => {
  const q = query.value.trim().toLowerCase()
  return q ? rows.value.filter((r) => r.name.toLowerCase().includes(q)) : rows.value
})
const list = ref<HTMLElement | null>(null)

function followFirstMatch(): void {
  const first = visibleRows.value[0]
  if (first) follow(first.index)
}

watch(selected, async (index) => {
  await nextTick()
  list.value?.querySelector(`[data-index="${index}"]`)?.scrollIntoView({ block: 'nearest' })
})

const reference = computed(() => selected.value ?? 0)
const recenterLabel = computed(() => {
  const names = track.value?.header.spacecraft ?? []
  if (selected.value !== null) return `Recenter on ${names[selected.value]}`
  return options.frame === 'ric' ? `Recenter on ${names[reference.value]}` : 'Recenter on the Earth'
})
const elapsed = computed(() => formatElapsed(slowT.value))
const calendar = computed(() => epochLabel(track.value?.header.epoch ?? null, slowT.value))
const title = computed(() => track.value?.header.scenario ?? props.name ?? props.id ?? '')
const multi = computed(() => (track.value?.header.spacecraft.length ?? 0) > 1)
const frameHint = computed(() => {
  if (options.frame === 'fixed') return 'Trails follow the ground; the Earth stays put.'
  if (options.frame === 'inertial') return 'The camera turns with the stars; trails trace the orbits.'
  return `Centred on ${track.value?.header.spacecraft[reference.value] ?? 'the selected spacecraft'}: up is radial, ahead is in-track. Select another spacecraft to change it.`
})
const dropped = computed(() => {
  void revision.value
  return track.value?.dropped ?? 0
})

const fmt = (n: number, digits = 1) => n.toFixed(digits)
</script>

<template>
  <div class="globe">
    <div ref="host" class="viewport" />

    <header class="topbar glass">
      <RouterLink :to="back" class="btn btn-ghost btn-icon" aria-label="Back"><ArrowLeft /></RouterLink>
      <div class="heading">
        <h1 class="mono">{{ title }}</h1>
        <span v-if="live" class="badge badge-success"><span class="dot pulse" />live</span>
        <span v-else-if="hasSamples" class="badge">recorded</span>
      </div>
      <div class="clock mono" aria-live="off">
        <span>{{ elapsed }}</span>
        <span v-if="calendar" class="faint">{{ calendar }}</span>
      </div>
      <button
        v-if="hasSamples"
        class="btn btn-ghost btn-icon"
        :aria-label="recenterLabel"
        :title="`${recenterLabel} (C)`"
        @click="recenter"
      >
        <LocateFixed />
      </button>
      <button
        class="btn btn-ghost btn-icon"
        :aria-label="panelOpen ? 'Hide the panel' : 'Show the panel'"
        @click="panelOpen = !panelOpen"
      >
        <component :is="panelOpen ? PanelRightClose : PanelRightOpen" />
      </button>
    </header>

    <div v-if="sceneError || error" class="state glass">
      <CircleAlert />
      <span>{{ sceneError ?? error }}</span>
    </div>
    <div v-else-if="loading" class="state glass"><LoaderCircle class="spin" />Loading the track…</div>
    <div v-else-if="!hasSamples && live" class="state glass">
      <LoaderCircle class="spin" />Waiting for the world to record its first sample…
    </div>

    <aside v-if="panelOpen && track" class="panel glass">
      <section>
        <div class="panel-title">
          Spacecraft
          <span v-if="query" class="faint count">{{ visibleRows.length }} of {{ rows.length }}</span>
        </div>
        <label class="search">
          <Search />
          <input
            v-model="query"
            type="search"
            placeholder="Find a spacecraft"
            aria-label="Find a spacecraft"
            @keydown.enter="followFirstMatch"
            @keydown.esc.stop="query = ''"
          />
          <button v-if="query" class="clear" aria-label="Clear the search" @click="query = ''"><X /></button>
        </label>
        <ul ref="list" class="craft" aria-label="Spacecraft">
          <li v-if="!visibleRows.length" class="none faint">No spacecraft match “{{ query }}”.</li>
          <li
            v-for="r in visibleRows"
            :key="r.index"
            :data-index="r.index"
            :class="{ on: selected === r.index }"
            tabindex="0"
            @click="select(r.index)"
            @dblclick="follow(r.index)"
            @keydown.enter="follow(r.index)"
          >
            <span class="swatch" :style="{ background: r.color }" />
            <div class="who">
              <span class="name">{{ r.name }}</span>
              <span class="faint mono facts">
                {{ fmt(r.altitude) }} km · {{ fmt(r.speed, 2) }} km/s · {{ fmt(r.lat, 1) }}°, {{ fmt(r.lon, 1) }}°
              </span>
            </div>
            <button
              class="btn btn-ghost btn-icon btn-sm"
              :class="{ active: followed === r.index }"
              :aria-label="followed === r.index ? `Stop following ${r.name}` : `Follow ${r.name}`"
              :title="followed === r.index ? 'Stop following' : 'Follow'"
              @click.stop="followed === r.index ? release() : follow(r.index)"
            >
              <Crosshair />
            </button>
          </li>
        </ul>
        <p class="hint faint">
          Click to select, double-click to follow; click empty space to clear. Esc stops following, C recenters.
        </p>
      </section>

      <section>
        <div class="panel-title">Frame</div>
        <div class="segmented" role="radiogroup" aria-label="Frame">
          <button
            v-for="f in frames"
            :key="f.value"
            role="radio"
            :aria-checked="options.frame === f.value"
            @click="options.frame = f.value"
          >
            {{ f.label }}
          </button>
        </div>
        <p class="hint faint">{{ frameHint }}</p>
      </section>

      <section>
        <div class="panel-title">Earth</div>
        <div class="segmented" role="radiogroup" aria-label="Earth style">
          <button
            v-for="s in styles"
            :key="s.value"
            role="radio"
            :aria-checked="options.style === s.value"
            @click="options.style = s.value"
          >
            {{ s.label }}
          </button>
        </div>
      </section>

      <section>
        <div class="panel-title">Show</div>
        <label v-for="item in toggles" :key="item.key" class="toggle">
          <span>{{ item.label }}</span>
          <button
            class="switch"
            role="switch"
            :aria-checked="options[item.key]"
            :aria-label="item.label"
            @click="options[item.key] = !options[item.key]"
          />
        </label>
        <label v-if="multi" class="toggle">
          <span>Relative motion plot</span>
          <button class="switch" role="switch" :aria-checked="showRic" aria-label="Relative motion plot" @click="showRic = !showRic" />
        </label>
        <label class="toggle">
          <span>Trail length</span>
          <select v-model.number="options.trailSeconds" class="input select compact">
            <option v-for="tr in TRAILS" :key="tr.seconds" :value="tr.seconds">{{ tr.label }}</option>
          </select>
        </label>
      </section>
      <p class="hint faint credits">
        Globe by CesiumJS; coastlines, borders and imagery from Natural Earth. All served by this console.
      </p>
      <p v-if="dropped" class="hint faint">
        The oldest {{ dropped.toLocaleString() }} samples were let go to keep this tab light.
      </p>
    </aside>

    <RicPlot
      v-if="track && hasSamples && multi && showRic"
      class="ric-panel"
      :track="track"
      :t="slowT"
      :reference="reference"
      :colors="SPACECRAFT_COLORS"
      v-model:hidden="ricHidden"
      :history="options.trailSeconds"
      :revision="revision"
    />

    <footer v-if="track && hasSamples" class="timeline glass">
      <button class="btn btn-ghost btn-icon" aria-label="Back to the start" @click="rewind"><SkipBack /></button>
      <button class="btn btn-ghost btn-icon" :aria-label="playing ? 'Pause' : 'Play'" @click="togglePlay">
        <component :is="playing ? Pause : Play" />
      </button>
      <select v-model.number="speed" class="input select compact speed" aria-label="Playback speed">
        <option v-for="s in SPEEDS" :key="s" :value="s">{{ s }}×</option>
      </select>
      <input
        class="scrubber"
        type="range"
        :min="start"
        :max="end"
        step="any"
        :value="t"
        aria-label="Sim time"
        @input="scrub"
      />
      <span class="mono span faint">{{ formatElapsed(end) }}</span>
      <button v-if="live" class="btn btn-sm live" :class="{ on: following }" @click="goLive">
        <Radio />Live
      </button>
    </footer>
  </div>
</template>

<style scoped>
.globe {
  position: relative;
  height: 100%;
  overflow: hidden;
  background: #000;
  color: #e7eaf2;
}
.viewport {
  position: absolute;
  inset: 0;
}
.viewport :deep(.cesium-widget-credits) {
  display: none !important;
}
.glass {
  position: absolute;
  z-index: 2;
  background: rgba(10, 12, 18, 0.78);
  backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: var(--radius);
}
.topbar {
  top: var(--space-3);
  left: var(--space-3);
  right: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-1) var(--space-2);
}
.heading {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  flex: 1;
}
h1 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.clock {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  font-size: 12px;
  line-height: 1.3;
}
.state {
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  font-size: 13px;
}
.state svg {
  width: 16px;
  height: 16px;
}
.panel {
  top: 68px;
  right: var(--space-3);
  bottom: 76px;
  width: 300px;
  overflow: auto;
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.panel section {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.count {
  float: right;
  font-weight: 400;
  text-transform: none;
  letter-spacing: 0;
}
.search {
  position: relative;
  display: flex;
  align-items: center;
}
.search > svg {
  position: absolute;
  left: 9px;
  width: 14px;
  height: 14px;
  color: #9aa3b8;
  pointer-events: none;
}
.search input {
  width: 100%;
  height: 30px;
  padding: 0 28px 0 30px;
  border-radius: var(--radius-sm);
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.04);
  color: inherit;
  font: inherit;
  font-size: 12.5px;
}
.search input::-webkit-search-cancel-button {
  display: none;
}
.search input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: var(--focus);
}
.search .clear {
  position: absolute;
  right: 4px;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 4px;
  background: none;
  color: #9aa3b8;
  cursor: pointer;
}
.search .clear:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.08);
}
.search .clear svg {
  width: 13px;
  height: 13px;
}
.craft {
  list-style: none;
  margin: 0;
  padding: 2px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 248px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: var(--radius-sm);
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
}
.craft li.none {
  cursor: default;
  font-size: 12px;
}
.craft li.none:hover {
  background: none;
}
.craft li {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 6px var(--space-2);
  border-radius: var(--radius-sm);
  cursor: pointer;
  user-select: none;
}
.craft li:hover {
  background: rgba(255, 255, 255, 0.05);
}
.craft li.on {
  background: rgba(124, 140, 255, 0.16);
}
.craft li:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex: none;
  box-shadow: 0 0 0 2px rgba(0, 0, 0, 0.6);
}
.who {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}
.name {
  font-weight: 600;
  font-size: 13px;
}
.facts {
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.btn.active {
  color: var(--accent-strong);
  background: var(--accent-soft);
}
.hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.45;
}
.credits {
  margin-top: auto;
}
.segmented {
  display: flex;
  padding: 2px;
  gap: 2px;
  border-radius: var(--radius-sm);
  background: rgba(255, 255, 255, 0.05);
}
.segmented button {
  flex: 1;
  height: 28px;
  border: none;
  border-radius: 5px;
  background: none;
  color: #9aa3b8;
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.segmented button[aria-checked='true'] {
  background: rgba(124, 140, 255, 0.22);
  color: #fff;
  font-weight: 500;
}
.segmented button:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  font-size: 12.5px;
}
.compact {
  height: 28px;
  padding-top: 0;
  padding-bottom: 0;
  font-size: 12px;
  width: auto;
}
.ric-panel {
  position: absolute;
  z-index: 2;
  left: var(--space-3);
  bottom: 76px;
  width: min(470px, calc(100% - 2 * var(--space-3)));
  max-height: calc(100% - 152px);
  overflow-y: auto;
}
.timeline {
  left: var(--space-3);
  right: var(--space-3);
  bottom: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-1) var(--space-2);
}
.speed {
  width: 76px;
}
.scrubber {
  flex: 1;
  min-width: 60px;
  accent-color: var(--accent);
}
.span {
  font-size: 11.5px;
}
.live {
  gap: 6px;
}
.live.on {
  color: var(--success);
  background: var(--success-soft);
  border-color: transparent;
}
@media (max-width: 760px) {
  .clock .faint {
    display: none;
  }
  .panel {
    top: auto;
    left: var(--space-3);
    right: var(--space-3);
    bottom: 64px;
    width: auto;
    max-height: 55%;
  }
  .ric-panel {
    display: none;
  }
  .span {
    display: none;
  }
}
</style>
