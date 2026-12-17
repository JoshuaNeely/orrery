<script setup lang="ts">
/** A run's applied commands with their ticks, then the scenario's events that have not fired. */
import { ListOrdered } from 'lucide-vue-next'
import type { RunTimeline } from '@/api/types'
import { describeEvent, describeScheduled } from '@/components/run/instructor'

defineProps<{ timeline: RunTimeline }>()
</script>

<template>
  <div class="timeline">
    <div class="panel-title"><ListOrdered />Event timeline</div>
    <p v-if="!timeline.events.length && !timeline.scheduled.length" class="faint">
      No commands yet. Faults, clears, link modes and notes appear here with the tick they applied at.
    </p>
    <ol class="list mono">
      <li v-for="(event, i) in timeline.events" :key="`e${i}`" class="entry">
        <span class="tick">tick {{ event.tick }}</span>
        <span class="time faint">t={{ event.sim_time_s.toFixed(1) }} s</span>
        <span class="badge" :class="event.source === 'scenario' ? 'badge-info' : 'badge-warning'">{{ event.source }}</span>
        <span class="kind">{{ event.kind }}</span>
        <span class="what">{{ describeEvent(event) }}</span>
      </li>
      <li v-for="entry in timeline.scheduled.filter((s) => !s.fired)" :key="`s${entry.index}`" class="entry faint">
        <span class="tick">pending</span>
        <span class="what">{{ describeScheduled(entry) }}</span>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.timeline {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
}
.panel-title svg {
  width: 14px;
  height: 14px;
}
.list {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 240px;
  overflow: auto;
  font-size: 12px;
}
.entry {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 2px 0;
}
.tick {
  min-width: 80px;
}
.time {
  min-width: 90px;
}
.kind {
  min-width: 44px;
}
</style>
