<script setup lang="ts">
import { CircleAlert, ClipboardList, LoaderCircle, X } from 'lucide-vue-next'
import { computed, ref, shallowRef, watch } from 'vue'
import { api } from '@/api/client'
import type { FlightTimeline, TimelineEntry } from '@/api/types'
import SelectBox from '@/components/ui/SelectBox.vue'
import DebriefPlots from './DebriefPlots.vue'
import DebriefTimeline from './DebriefTimeline.vue'

/** A flight's debrief beside the Visualize scrubber: times in and out are on the track's clock. */
const props = withDefaults(
  defineProps<{
    flight: string
    /** The scrubber's time. */
    time: number
    playing?: boolean
  }>(),
  { playing: false },
)
const emit = defineEmits<{ seek: [time: number]; close: [] }>()

const timeline = shallowRef<FlightTimeline | null>(null)
const error = ref<string | null>(null)
const shown = shallowRef<TimelineEntry[]>([])
const plotted = ref('')

watch(
  () => props.flight,
  async (name) => {
    timeline.value = null
    error.value = null
    try {
      const got = await api.flightTimeline(name)
      if (got.error) error.value = got.error
      timeline.value = got
      plotted.value = Object.keys(got.series)[0] ?? ''
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    }
  },
  { immediate: true },
)

const origin = computed(() => timeline.value?.time_origin_s ?? 0)
const elapsed = computed(() => props.time - origin.value)
const plottedSeries = computed(() => timeline.value?.series[plotted.value] ?? null)
const plotEntries = computed(() => shown.value.filter((e) => e.vehicle === null || e.vehicle === plotted.value))
const plotOptions = computed(() => Object.keys(timeline.value?.series ?? {}).map((v) => ({ value: v, label: v })))

function seek(t: number): void {
  emit('seek', t + origin.value)
}
</script>

<template>
  <section class="debrief" aria-label="Debrief">
    <header class="head">
      <span class="panel-title"><ClipboardList />Debrief</span>
      <span v-if="timeline?.grade?.passed != null" class="badge" :class="timeline.grade.passed ? 'badge-success' : 'badge-danger'">
        grade {{ timeline.grade.passed ? 'passed' : 'failed' }} {{ timeline.grade.met }}/{{ timeline.grade.total }}
      </span>
      <SelectBox v-if="plotOptions.length > 1" v-model="plotted" :options="plotOptions" aria-label="Plotted spacecraft" />
      <span class="faint hint">Select an entry or click a plot to move the time shown.</span>
      <button class="btn btn-ghost btn-icon btn-sm" aria-label="Close the debrief" @click="emit('close')"><X /></button>
    </header>
    <div v-if="error" class="state faint"><CircleAlert />{{ error }}</div>
    <div v-else-if="!timeline" class="state faint"><LoaderCircle class="spin" />Building the timeline…</div>
    <div v-else class="body">
      <DebriefTimeline
        class="list"
        :entries="timeline.entries"
        :vehicles="timeline.vehicles"
        :t="elapsed"
        :follow="playing"
        @seek="seek"
        @filtered="shown = $event"
      />
      <DebriefPlots
        v-if="plottedSeries"
        class="plots"
        :series="plottedSeries"
        :limits="timeline.limits[plotted] ?? {}"
        :entries="plotEntries"
        :t="elapsed"
        :span="timeline.span ?? null"
        @seek="seek"
      />
      <p v-else class="faint plots">This flight recorded no samples to plot.</p>
    </div>
  </section>
</template>

<style scoped>
.debrief {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  min-height: 0;
}
.head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.head .panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
}
.head .panel-title svg {
  width: 14px;
  height: 14px;
}
.hint {
  margin-left: auto;
  font-size: 11px;
}
.body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(300px, 0.9fr) minmax(0, 1.4fr);
  gap: var(--space-3);
}
.list,
.plots {
  min-height: 0;
}
.state {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  font-size: 12px;
}
.state svg {
  width: 14px;
  height: 14px;
}
</style>
