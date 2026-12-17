<script setup lang="ts">
/** Each spacecraft's instructor link mode and delay override; the world applies them at its next tick. */
import { RadioTower } from 'lucide-vue-next'
import { ref } from 'vue'
import { api } from '@/api/client'
import { LINK_MODES, type LinkMode, type RunRecord } from '@/api/types'
import SelectBox from '@/components/ui/SelectBox.vue'
import {
  DELAY_CHOICES,
  type DelayChoice,
  delayChoice,
  delayLabel,
  delayOverride,
  formatDelay,
} from '@/components/run/delay'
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
const delayOptions = DELAY_CHOICES.map((value) => ({ value, label: delayLabel(value) }))

function delay(vehicle: string): DelayChoice {
  return delayChoice(props.run.delays?.[vehicle])
}

async function setDelay(vehicle: string, choice: DelayChoice): Promise<void> {
  busy.value = vehicle
  try {
    await api.setDelay(props.run.id, vehicle, delayOverride(choice))
    toasts.info(`${vehicle}: delay ${delayLabel(choice)}`)
  } catch (err) {
    toasts.error(err, `${vehicle}: delay override failed`)
  } finally {
    busy.value = null
  }
}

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
      <span class="mono delay" :title="`${vehicle} one-way delay in force`">
        {{ formatDelay(run.link_delays?.[vehicle]) }} one-way
      </span>
      <SelectBox
        :model-value="delay(vehicle)"
        :options="delayOptions"
        :disabled="busy !== null"
        :aria-label="`${vehicle} delay`"
        @update:model-value="(choice: DelayChoice) => setDelay(vehicle, choice)"
      />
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
.delay {
  min-width: 110px;
  text-align: right;
}
</style>
