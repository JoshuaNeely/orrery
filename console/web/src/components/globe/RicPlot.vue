<script setup lang="ts">
import { computed } from 'vue'
import RicChart from '@/components/globe/RicChart.vue'
import RicReadout from '@/components/globe/RicReadout.vue'
import type { Relative } from '@/globe/relative'

/** The formation in the reference spacecraft's RIC frame: two small planes and a pickable readout. */
const props = defineProps<{
  rows: Relative[]
  reference: string
  /** Spacecraft left out of the plots. */
  hidden: number[]
}>()
defineEmits<{ 'update:hidden': [indices: number[]]; expand: [plane: 'ir' | 'ic']; scale: [key: string, metresPerPixel: number | null] }>()

const shown = computed(() => props.rows.filter((r) => r.path.length))
</script>

<template>
  <section class="ric card" aria-label="Relative motion in the RIC frame">
    <header>
      <span class="title">RIC · relative to <strong>{{ reference }}</strong></span>
    </header>
    <p v-if="!rows.length" class="faint empty-note">One spacecraft: nothing flies relative to it.</p>
    <template v-else>
      <div class="planes">
        <figure>
          <RicChart
            :series="shown"
            plane="ir"
            :reference="reference"
            compact
            expandable
            @expand="$emit('expand', 'ir')"
            @scale="$emit('scale', 'panel:ir', $event)"
          />
          <figcaption class="faint">In-track · radial</figcaption>
        </figure>
        <figure>
          <RicChart
            :series="shown"
            plane="ic"
            :reference="reference"
            compact
            expandable
            @expand="$emit('expand', 'ic')"
            @scale="$emit('scale', 'panel:ic', $event)"
          />
          <figcaption class="faint">In-track · cross-track</figcaption>
        </figure>
      </div>
      <RicReadout :rows="rows" :hidden="hidden" @update:hidden="$emit('update:hidden', $event)" />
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
figcaption {
  text-align: center;
  font-size: 11px;
}
.empty-note {
  margin: 0;
  font-size: 12px;
}
</style>
