<script setup lang="ts">
import { Check, Minus, X } from 'lucide-vue-next'
import { computed } from 'vue'
import type { RunRecord, RunStatus } from '@/api/types'
import { formatDuration, secondsBetween } from './status'

const props = defineProps<{ run: RunRecord; now: number }>()

const STEPS: { key: RunStatus; label: string; hint: string }[] = [
  { key: 'preparing', label: 'Prepare', hint: 'startup tables, app lists, store sizes, renderer' },
  { key: 'building', label: 'Firmware', hint: 'the firmware service compiles builds it does not hold yet' },
  { key: 'booting', label: 'Boot', hint: 'each spacecraft boots its own startup table on its own ports' },
  { key: 'flying', label: 'Fly', hint: 'the world steps every spacecraft in lockstep' },
  { key: 'collecting', label: 'Collect', hint: 'world log, camera store and flight record' },
  { key: 'finishing', label: 'Tear down', hint: 'cores, world and renderer stop; the flight record is written' },
]
const ORDER = STEPS.map((s) => s.key)
const finished = computed(() => ['succeeded', 'failed', 'stopped', 'interrupted'].includes(props.run.status))

const steps = computed(() => {
  const reached = ORDER.filter((k) => props.run.phases[k])
  const lastReached = reached.at(-1)
  return STEPS.map((step, i) => {
    const started = props.run.phases[step.key]
    const nextStarted = ORDER.slice(i + 1)
      .map((k) => props.run.phases[k])
      .find(Boolean)
    let state: 'done' | 'current' | 'pending' | 'skipped' | 'failed'
    if (!started) state = lastReached && ORDER.indexOf(lastReached) > i ? 'skipped' : 'pending'
    else if (step.key === lastReached && !finished.value) state = 'current'
    else if (step.key === lastReached && props.run.status === 'failed') state = 'failed'
    else state = 'done'
    const end = nextStarted ?? (finished.value ? props.run.finished : null)
    const seconds = started ? secondsBetween(started, end ?? new Date(props.now).toISOString()) : null
    return { ...step, state, seconds }
  })
})
</script>

<template>
  <ol class="stepper">
    <li v-for="s in steps" :key="s.key" class="step" :class="s.state" :title="s.hint">
      <span class="marker">
        <Check v-if="s.state === 'done'" />
        <X v-else-if="s.state === 'failed'" />
        <Minus v-else-if="s.state === 'skipped'" />
        <span v-else-if="s.state === 'current'" class="dot pulse" />
      </span>
      <span class="text">
        <span class="label">{{ s.label }}</span>
        <span class="time faint">{{ s.state === 'skipped' ? 'not needed' : s.seconds !== null ? formatDuration(s.seconds) : '' }}</span>
      </span>
    </li>
  </ol>
</template>

<style scoped>
.stepper {
  display: flex;
  list-style: none;
  margin: 0;
  padding: 0;
}
.step {
  flex: 1;
  display: flex;
  align-items: center;
  gap: var(--space-2);
  position: relative;
  padding-right: var(--space-3);
}
.step:not(:last-child)::after {
  content: '';
  flex: 1;
  height: 2px;
  min-width: 12px;
  border-radius: 2px;
  background: var(--border);
}
.step.done:not(:last-child)::after {
  background: var(--accent);
}
.marker {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  flex: none;
  border-radius: 50%;
  border: 2px solid var(--border-strong);
  color: var(--text-faint);
}
.marker svg {
  width: 13px;
  height: 13px;
}
.done .marker {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}
.current .marker {
  border-color: var(--teal);
  color: var(--teal);
}
.failed .marker {
  border-color: var(--danger);
  background: var(--danger);
  color: #fff;
}
.skipped .marker {
  border-style: dashed;
}
.text {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}
.label {
  font-weight: 500;
  font-size: 13px;
}
.pending .label,
.skipped .label {
  color: var(--text-faint);
}
.time {
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 760px) {
  .stepper {
    flex-wrap: wrap;
    row-gap: var(--space-3);
  }
  .step {
    flex: 0 0 33%;
  }
  .step::after {
    display: none;
  }
}
</style>
