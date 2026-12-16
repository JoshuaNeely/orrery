<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { ScenarioSummary } from '@/api/types'
import Modal from './Modal.vue'

const props = defineProps<{ open: boolean; scenarios: ScenarioSummary[]; source?: string | null }>()
const emit = defineEmits<{ close: []; created: [id: string] }>()

const STEM = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/
const stem = ref('')
const start = ref<string>('blank')
const error = ref<string | null>(null)
const busy = ref(false)

watch(
  () => props.open,
  (open) => {
    if (!open) return
    error.value = null
    start.value = props.source ?? 'blank'
    const base = props.source ? `${props.source.split('/')[1]}_copy` : 'new_mission'
    stem.value = nextFree(base)
  },
)

function nextFree(base: string): string {
  const taken = new Set(props.scenarios.filter((s) => s.library === 'mine').map((s) => s.stem))
  if (!taken.has(base)) return base
  for (let n = 2; ; n++) if (!taken.has(`${base}_${n}`)) return `${base}_${n}`
}

const invalid = computed(() => (stem.value && !STEM.test(stem.value) ? 'Use letters, digits, _ and - (64 at most).' : null))

async function create(): Promise<void> {
  if (!stem.value || invalid.value) return
  busy.value = true
  error.value = null
  try {
    const result = await api.createScenario({
      library: 'mine',
      stem: stem.value,
      source: start.value === 'blank' ? undefined : start.value,
    })
    emit('created', result.id)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="New scenario" @close="emit('close')">
    <form class="form" @submit.prevent="create">
      <div>
        <label class="label" for="new-stem">File name</label>
        <div class="stem">
          <input id="new-stem" v-model.trim="stem" class="input mono" :class="{ invalid }" autocomplete="off" />
          <span class="faint mono">.toml</span>
        </div>
        <p v-if="invalid" class="hint error">{{ invalid }}</p>
        <p v-else class="hint faint">Saved to My scenarios. The name also names the run's flight record.</p>
      </div>
      <div>
        <label class="label" for="new-start">Start from</label>
        <select id="new-start" v-model="start" class="select">
          <option value="blank">Blank: one spacecraft in a circular orbit</option>
          <optgroup v-for="lib in ['mine', 'examples']" :key="lib" :label="lib === 'mine' ? 'My scenarios' : 'Examples'">
            <option v-for="s in scenarios.filter((x) => x.library === lib)" :key="s.id" :value="s.id">
              {{ s.stem }}{{ s.title ? ` — ${s.title}` : '' }}
            </option>
          </optgroup>
        </select>
      </div>
      <p v-if="error" class="hint error">{{ error }}</p>
    </form>
    <template #footer>
      <button class="btn" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" :disabled="!stem || !!invalid || busy" @click="create">Create</button>
    </template>
  </Modal>
</template>

<style scoped>
.form {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.stem {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.hint {
  margin: var(--space-1) 0 0;
  font-size: 12px;
}
.error {
  color: var(--danger);
}
</style>
