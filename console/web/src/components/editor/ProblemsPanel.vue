<script setup lang="ts">
import { CircleAlert, CircleCheck, LoaderCircle, TriangleAlert } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Diagnostic } from '@/api/types'
import { useEditorStore } from '@/stores/editor'

const emit = defineEmits<{ reveal: [diagnostic: Diagnostic] }>()
const editor = useEditorStore()

const items = computed(() => editor.report?.diagnostics ?? [])
const where = (d: Diagnostic): string => {
  const path = d.path?.length ? d.path.map((p) => (typeof p === 'number' ? `[${p}]` : `.${p}`)).join('').slice(1) : ''
  return [path, d.line ? `line ${d.line}` : ''].filter(Boolean).join(' · ')
}
const sourceLabel: Record<Diagnostic['source'], string> = {
  toml: 'syntax',
  schema: 'schema',
  orrery: 'orrery',
}
</script>

<template>
  <section class="problems">
    <div class="panel-title">
      Problems
      <LoaderCircle v-if="editor.busy" class="spin busy" aria-label="Checking" />
    </div>
    <div v-if="!editor.report" class="state faint">Checking…</div>
    <div v-else-if="items.length === 0" class="state ok">
      <CircleCheck />Valid: bskforge's schema and orrery's launch rules both pass.
    </div>
    <ul v-else>
      <li v-for="(d, i) in items" :key="i">
        <button class="item" :class="d.severity" @click="emit('reveal', d)">
          <CircleAlert v-if="d.severity === 'error'" class="icon" />
          <TriangleAlert v-else class="icon" />
          <span class="text">
            <span class="message">{{ d.message }}</span>
            <span class="where faint">
              <span class="src">{{ sourceLabel[d.source] }}</span>
              <span v-if="where(d)" class="mono">{{ where(d) }}</span>
            </span>
          </span>
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.problems {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.busy {
  width: 12px;
  height: 12px;
}
.state {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  font-size: 13px;
}
.state.ok {
  color: var(--success);
}
.state svg {
  width: 16px;
  height: 16px;
  flex: none;
  margin-top: 2px;
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.item {
  display: flex;
  gap: var(--space-2);
  width: 100%;
  padding: var(--space-2);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.item:hover {
  background: var(--surface-hover);
}
.icon {
  width: 15px;
  height: 15px;
  flex: none;
  margin-top: 2px;
}
.error .icon {
  color: var(--danger);
}
.warning .icon {
  color: var(--warning);
}
.text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.message {
  word-break: break-word;
}
.where {
  display: flex;
  gap: var(--space-2);
  font-size: 11.5px;
  overflow: hidden;
}
.src {
  text-transform: uppercase;
  letter-spacing: 0.04em;
  font-size: 10.5px;
}
</style>
