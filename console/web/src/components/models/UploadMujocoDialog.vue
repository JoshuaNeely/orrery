<script setup lang="ts">
import { LoaderCircle, Upload } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import type { MujocoEntry } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { useMujocoStore } from '@/stores/mujoco'

const props = defineProps<{ open: boolean; name?: string }>()
const emit = defineEmits<{ close: []; uploaded: [model: MujocoEntry] }>()

const NAME = /^[a-z][a-z0-9_-]{0,47}$/
const library = useMujocoStore()
const file = ref<File | null>(null)
const name = ref('')
const busy = ref(false)
const problems = ref<string[]>([])

watch(
  () => props.open,
  (open) => {
    if (!open) return
    file.value = null
    name.value = props.name ?? ''
    problems.value = []
  },
)

const taken = computed(() => {
  const found = library.find(name.value)
  return found && !found.writable ? `${name.value} is an example model; pick another name` : null
})
const replaces = computed(() => library.find(name.value)?.library === 'mine')
const nameProblem = computed(() => {
  if (!name.value) return null
  if (!NAME.test(name.value)) return "Lower-case letters, digits, '_' and '-', starting with a letter"
  return taken.value
})
const ready = computed(() => !!file.value && NAME.test(name.value) && !taken.value && !busy.value)

/** A model name from a file name, as the library's rule allows. */
function nameFrom(fileName: string): string {
  const stem = fileName.replace(/\.[^.]*$/, '').toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[^a-z]+/, '')
  return stem.slice(0, 48)
}

function choose(event: Event): void {
  const input = event.target as HTMLInputElement
  file.value = input.files?.[0] ?? null
  problems.value = []
  if (!name.value && file.value) name.value = nameFrom(file.value.name)
}

async function submit(): Promise<void> {
  if (!ready.value || !file.value) return
  busy.value = true
  problems.value = []
  try {
    emit('uploaded', await library.upload(name.value, file.value))
    emit('close')
  } catch (err) {
    problems.value = (err instanceof Error ? err.message : String(err)).split('; ')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="Upload a MuJoCo model" width="560px" @close="emit('close')">
    <div class="form">
      <label class="label" for="mujoco-file">MJCF file</label>
      <input id="mujoco-file" type="file" accept=".xml" :disabled="busy" @change="choose" />
      <p class="small faint">
        One MuJoCo XML file holding the whole model: no <code>&lt;include&gt;</code> and no mesh, texture or other
        files. The world loads it with Basilisk's MuJoCo to check it, so checking takes a few seconds. Boxes,
        spheres, cylinders, capsules and ellipsoids are drawn in camera images; other geoms fly but are not drawn.
      </p>

      <label class="label" for="mujoco-name">Name</label>
      <input
        id="mujoco-name"
        v-model.trim="name"
        class="input mono"
        :class="{ invalid: nameProblem }"
        placeholder="my_arms"
        spellcheck="false"
        autocomplete="off"
        :disabled="busy"
      />
      <p v-if="nameProblem" class="issue">{{ nameProblem }}</p>
      <p v-else-if="replaces" class="small faint">
        Replaces your upload named {{ name }}. Flights already flown keep the model they flew.
      </p>
      <p class="small faint">
        A scenario names it as <code>[[mujoco]] model = "{{ name || 'my_arms' }}.xml"</code>.
      </p>

      <div v-if="problems.length" class="problems" role="alert">
        <p class="strong">The model library refused this file:</p>
        <ul>
          <li v-for="(p, i) in problems" :key="i">{{ p }}</li>
        </ul>
      </div>
    </div>
    <template #footer>
      <button class="btn btn-ghost" :disabled="busy" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" :disabled="!ready" @click="submit">
        <LoaderCircle v-if="busy" class="spin" /><Upload v-else />Upload
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.small {
  font-size: 12px;
  margin: 0;
}
.form {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.form .label {
  margin-top: var(--space-2);
}
.issue {
  margin: 0;
  font-size: 12px;
  color: var(--danger);
}
.problems {
  border: 1px solid var(--danger);
  border-radius: 6px;
  padding: var(--space-2) var(--space-3);
  font-size: 13px;
}
.problems p {
  margin: 0;
}
.problems ul {
  margin: var(--space-1) 0 0;
  padding-left: var(--space-4);
}
.strong {
  font-weight: 600;
}
</style>
