<script setup lang="ts">
import { Cpu, Plus } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import type { Variant } from '@/schema/model'
import { useSchemaStore } from '@/stores/schema'

const props = withDefaults(
  defineProps<{ label: string; variants: Variant[]; disabled?: boolean; size?: 'sm' | 'md'; wakes?: string[] }>(),
  { size: 'sm', wakes: () => [] },
)
const emit = defineEmits<{ pick: [tag: string | null] }>()

const schema = useSchemaStore()
const open = ref(false)
const root = ref<HTMLElement | null>(null)
const filter = ref('')

const items = computed(() =>
  props.variants
    .filter((v) => !filter.value || v.tag.toLowerCase().includes(filter.value.toLowerCase()))
    .map((v) => ({ ...v, apps: schema.appsFor(v.tag) })),
)

function onDocument(event: MouseEvent): void {
  if (root.value && !root.value.contains(event.target as Node)) close()
}

function close(): void {
  open.value = false
  filter.value = ''
  document.removeEventListener('mousedown', onDocument)
}

async function toggle(): Promise<void> {
  if (props.variants.length === 0) {
    emit('pick', null)
    return
  }
  if (open.value) return close()
  open.value = true
  document.addEventListener('mousedown', onDocument)
  await nextTick()
  root.value?.querySelector<HTMLInputElement>('input')?.focus()
}

function pick(tag: string): void {
  close()
  emit('pick', tag)
}

onBeforeUnmount(() => document.removeEventListener('mousedown', onDocument))
</script>

<template>
  <div ref="root" class="add" @keydown.esc="close">
    <button
      class="btn"
      :class="size === 'sm' ? 'btn-sm' : ''"
      :disabled="disabled"
      :aria-expanded="open"
      aria-haspopup="menu"
      @click="toggle"
    >
      <Plus />{{ label }}
      <span v-if="wakes.length" class="wakes" :title="`Wakes ${wakes.join(', ')}: rebuilds flight software`"><Cpu /></span>
    </button>
    <div v-if="open" class="menu card" role="menu">
      <input
        v-if="variants.length > 6"
        v-model="filter"
        class="input"
        placeholder="Filter…"
        aria-label="Filter types"
      />
      <button v-for="v in items" :key="v.tag" class="item" role="menuitem" @click="pick(v.tag)">
        <span class="tag mono">{{ v.tag }}</span>
        <span v-if="v.summary" class="summary">{{ v.summary.replace(/``/g, '') }}</span>
        <span v-if="v.apps.length" class="apps">
          <Cpu />wakes {{ v.apps.join(', ') }}: flight software rebuilds
        </span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.add {
  position: relative;
  display: inline-block;
}
.wakes {
  display: inline-flex;
  color: var(--warning);
}
.menu {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  left: 0;
  width: 340px;
  max-height: 380px;
  overflow: auto;
  padding: 6px;
  box-shadow: var(--shadow);
}
.menu .input {
  margin-bottom: 6px;
}
.item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.item:hover,
.item:focus-visible {
  background: var(--surface-hover);
  outline: none;
}
.tag {
  font-weight: 600;
  font-size: 13px;
}
.summary {
  font-size: 12px;
  color: var(--text-muted);
}
.apps {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--warning);
}
.apps svg {
  width: 12px;
  height: 12px;
}
</style>
