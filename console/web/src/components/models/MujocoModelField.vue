<script setup lang="ts">
import { Upload } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import type { MujocoEntry } from '@/api/types'
import { session } from '@/auth/session'
import { libraryName, useMujocoStore } from '@/stores/mujoco'
import MujocoPreview from './MujocoPreview.vue'
import UploadMujocoDialog from './UploadMujocoDialog.vue'

const props = defineProps<{ value: unknown; inputId: string; readonly?: boolean }>()
const emit = defineEmits<{ commit: [value: string] }>()

const library = useMujocoStore()
const uploading = ref(false)
onMounted(() => void library.ensure())

const given = computed(() => (typeof props.value === 'string' ? props.value : ''))
const name = computed(() => libraryName(given.value))
const chosen = computed(() => (name.value ? (library.find(name.value) ?? null) : null))
const notLibrary = computed(() => !!given.value && !name.value)
const missing = computed(() => library.loaded && !library.error && !!name.value && !chosen.value)
const groups = computed(() =>
  (
    [
      ['mine', 'My models'],
      ['examples', 'Examples'],
    ] as const
  )
    .map(([kind, label]) => ({ label, items: library.models.filter((m) => m.library === kind) }))
    .filter((g) => g.items.length),
)

function size(model: MujocoEntry): string {
  const s = model.summary.size_m
  return s ? `${s.map((v) => v.toFixed(2)).join(' × ')} m` : ''
}

/** `n` of `noun`, plural when `n` is not 1. */
function count(n: number | undefined, noun: string): string {
  const value = n ?? 0
  return `${value} ${noun}${value === 1 ? '' : 's'}`
}

function uploaded(model: MujocoEntry): void {
  emit('commit', `${model.name}.xml`)
}
</script>

<template>
  <div class="mujoco-model">
    <div class="row">
      <select
        :id="inputId"
        class="select"
        :class="{ invalid: missing || notLibrary }"
        :disabled="readonly"
        :value="given"
        @change="(e) => emit('commit', (e.target as HTMLSelectElement).value)"
      >
        <option value="" disabled>{{ library.loaded ? 'choose a model…' : 'loading models…' }}</option>
        <option v-if="missing || notLibrary" :value="given">{{ given }} (not in the model library)</option>
        <optgroup v-for="g in groups" :key="g.label" :label="g.label">
          <option v-for="m in g.items" :key="m.name" :value="`${m.name}.xml`">{{ m.name }}.xml</option>
        </optgroup>
      </select>
      <button
        v-if="!readonly && session.can('author')"
        class="btn btn-sm"
        title="Upload a MuJoCo XML file"
        @click="uploading = true"
      >
        <Upload />Upload
      </button>
    </div>
    <p v-if="notLibrary" class="issue">
      A run takes its model from the MuJoCo model library, named as "&lt;name&gt;.xml". Pick one, or upload the file.
    </p>
    <p v-else-if="missing" class="issue">
      No MuJoCo model named {{ name }} in the library; a run naming it is refused. Upload it, or pick one.
    </p>
    <p v-else-if="library.error" class="issue">The model library does not answer: {{ library.error }}</p>
    <template v-if="chosen">
      <MujocoPreview :model="chosen" height="240px" />
      <p class="facts">
        <span v-if="size(chosen)">{{ size(chosen) }}</span>
        <span>{{ chosen.summary.bodies?.length === 1 ? '1 body' : `${chosen.summary.bodies?.length ?? 0} bodies` }}</span>
        <span>{{ count(chosen.summary.joints?.length, 'joint') }}</span>
        <span>{{ count(chosen.summary.actuators?.length, 'actuator') }}</span>
        <span>{{ chosen.library === 'mine' ? 'uploaded' : 'example' }}</span>
        <RouterLink :to="{ path: '/models', query: { mujoco: chosen.name } }">Model library</RouterLink>
      </p>
      <p v-for="(w, i) in chosen.warnings ?? []" :key="i" class="warning">{{ w }}</p>
    </template>
    <UploadMujocoDialog :open="uploading" @close="uploading = false" @uploaded="uploaded" />
  </div>
</template>

<style scoped>
.mujoco-model {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.row {
  display: flex;
  gap: 6px;
}
.row .select {
  flex: 1;
  min-width: 0;
}
.facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin: 0;
  font-size: 12px;
  color: var(--text-faint);
}
.issue,
.warning {
  margin: 0;
  font-size: 12px;
}
.issue {
  color: var(--danger);
}
.warning {
  color: var(--warning, #d97706);
}
</style>
