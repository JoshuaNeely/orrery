<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Severity, TimelineEntry } from '@/api/types'
import SelectBox from '@/components/ui/SelectBox.vue'
import { CATEGORY_LABELS, categoriesOf, currentIndex, filterEntries, formatT, type TimelineFilter } from './debrief'

/** A flight's timeline, filterable; selecting an entry asks to move the time shown to it. */
const props = withDefaults(
  defineProps<{
    entries: TimelineEntry[]
    vehicles: string[]
    /** Sim seconds from the start of the run shown now. */
    t: number
    /** Keep the current entry scrolled into view. */
    follow?: boolean
  }>(),
  { follow: false },
)
const emit = defineEmits<{ seek: [t: number]; filtered: [entries: TimelineEntry[]] }>()

const vehicle = ref<string>('')
const least = ref<Severity>('info')
const hidden = ref<string[]>([])
const filter = computed<TimelineFilter>(() => ({
  vehicle: vehicle.value || null,
  hidden: hidden.value,
  least: least.value,
}))
const categories = computed(() => categoriesOf(props.entries))
const shown = computed(() => filterEntries(props.entries, filter.value))
watch(shown, (entries) => emit('filtered', entries), { immediate: true })
const current = computed(() => currentIndex(shown.value, props.t))
const currentId = computed(() => shown.value[current.value]?.id ?? null)

const vehicleOptions = computed(() => [
  { value: '', label: 'Every spacecraft' },
  ...props.vehicles.map((v) => ({ value: v, label: v })),
])
const severityOptions: { value: Severity; label: string }[] = [
  { value: 'info', label: 'All severities' },
  { value: 'warning', label: 'Warnings and up' },
  { value: 'critical', label: 'Critical only' },
]

function toggle(category: string): void {
  hidden.value = hidden.value.includes(category)
    ? hidden.value.filter((c) => c !== category)
    : [...hidden.value, category]
}

const list = ref<HTMLElement | null>(null)
watch(currentId, async (id) => {
  if (!props.follow || id === null) return
  await nextTick()
  list.value?.querySelector<HTMLElement>(`[data-id="${id}"]`)?.scrollIntoView?.({ block: 'nearest' })
})

const tone = (s: Severity) => (s === 'critical' ? 'badge-danger' : s === 'warning' ? 'badge-warning' : '')
</script>

<template>
  <div class="debrief-timeline">
    <div class="filters">
      <SelectBox v-if="vehicles.length > 1" v-model="vehicle" :options="vehicleOptions" aria-label="Spacecraft" />
      <SelectBox v-model="least" :options="severityOptions" aria-label="Severity" />
      <span class="faint count">{{ shown.length }} of {{ entries.length }}</span>
    </div>
    <div class="categories" role="group" aria-label="Categories">
      <button
        v-for="c in categories"
        :key="c"
        class="chip"
        :class="{ off: hidden.includes(c) }"
        :aria-pressed="!hidden.includes(c)"
        data-test="category"
        @click="toggle(c)"
      >
        {{ CATEGORY_LABELS[c] ?? c }}
      </button>
    </div>
    <ol ref="list" class="entries" aria-label="Timeline">
      <li v-if="!shown.length" class="faint none">No entries match the filters.</li>
      <li
        v-for="e in shown"
        :key="e.id"
        :data-id="e.id"
        :class="[e.severity, { current: e.id === currentId, past: e.t <= t + 1e-6 && e.id !== currentId }]"
        tabindex="0"
        data-test="entry"
        :title="e.detail"
        @click="emit('seek', e.t)"
        @keydown.enter="emit('seek', e.t)"
      >
        <span class="mono when">{{ formatT(e.t) }}</span>
        <span class="badge cat" :class="tone(e.severity)">{{ CATEGORY_LABELS[e.category] ?? e.category }}</span>
        <span class="what">
          <span class="title">{{ e.title }}</span>
          <span v-if="vehicles.length > 1 && e.vehicle" class="faint who">{{ e.vehicle }}</span>
        </span>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.debrief-timeline {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  min-height: 0;
  height: 100%;
}
.filters {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.count {
  margin-left: auto;
  font-size: 12px;
}
.categories {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.chip {
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.06);
  color: inherit;
  font-size: 11px;
  cursor: pointer;
}
.chip.off {
  opacity: 0.4;
  text-decoration: line-through;
}
.entries {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 0;
  padding: 0;
  list-style: none;
}
.entries li {
  display: grid;
  grid-template-columns: 64px auto 1fr;
  align-items: baseline;
  gap: 8px;
  padding: 3px 6px;
  border-left: 2px solid transparent;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
}
.entries li:hover {
  background: rgba(255, 255, 255, 0.06);
}
.entries li.past {
  opacity: 0.7;
}
.entries li.current {
  background: rgba(120, 170, 255, 0.18);
  border-left-color: #8ab4ff;
}
.entries li.none {
  display: block;
  cursor: default;
}
.entries li.critical .title {
  color: var(--danger);
}
.when {
  text-align: right;
  color: #9aa3b8;
}
.cat {
  font-size: 10px;
}
.what {
  display: flex;
  gap: 6px;
  min-width: 0;
}
.title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.who {
  flex: none;
}
</style>
