<script setup lang="ts">
/** Each spacecraft's instructor link mode; the world applies it at its next tick. */
import { RadioTower } from 'lucide-vue-next'
import { ref } from 'vue'
import { api } from '@/api/client'
import { LINK_MODES, type LinkMode, type RunRecord } from '@/api/types'
import SelectBox from '@/components/ui/SelectBox.vue'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ run: RunRecord }>()
const toasts = useToasts()
const busy = ref<string | null>(null)

const LABELS: Record<LinkMode, string> = {
  enforce: 'follow ground access',
  'force-link': 'force link',
  outage: 'outage',
  'uplink-loss': 'uplink loss',
  'downlink-loss': 'downlink loss',
}
const options = LINK_MODES.map((value) => ({ value, label: LABELS[value] }))

function mode(vehicle: string): LinkMode {
  return props.run.links?.[vehicle] ?? 'enforce'
}

async function set(vehicle: string, state: LinkMode): Promise<void> {
  busy.value = vehicle
  try {
    await api.setContact(props.run.id, vehicle, state)
    toasts.info(`${vehicle}: link ${LABELS[state]}`)
  } catch (err) {
    toasts.error(err, `${vehicle}: link mode failed`)
  } finally {
    busy.value = null
  }
}
</script>

<template>
  <div class="links">
    <div class="panel-title"><RadioTower />Space link</div>
    <div v-for="vehicle in run.vehicles" :key="vehicle" class="row">
      <span class="mono name">{{ vehicle }}</span>
      <SelectBox
        :model-value="mode(vehicle)"
        :options="options"
        :disabled="busy !== null"
        :aria-label="`${vehicle} link mode`"
        @update:model-value="(state: LinkMode) => set(vehicle, state)"
      />
      <span v-if="mode(vehicle) !== 'enforce'" class="badge badge-warning">instructor</span>
    </div>
  </div>
</template>

<style scoped>
.links {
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
.row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}
.name {
  min-width: 90px;
}
</style>
