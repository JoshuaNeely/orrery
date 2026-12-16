<script setup lang="ts">
import { ArrowDown, ArrowUp, ChevronRight, Copy, Trash2 } from 'lucide-vue-next'
import { computed } from 'vue'
import type { DocPath } from '@/api/types'
import { useBlockOps } from '@/composables/useBlockOps'
import { getAt, humanize, itemLabel } from '@/schema/model'
import { useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import FleetOverview from './FleetOverview.vue'
import ListPanel from './ListPanel.vue'
import ObjectPanel from './ObjectPanel.vue'

const editor = useEditorStore()
const schema = useSchemaStore()
const ops = useBlockOps()

const path = computed(() => editor.selected)
const value = computed(() => getAt(editor.doc, path.value))
const node = computed(() => (schema.model ? schema.model.nodeAt(path.value, editor.doc) : null))
const kind = computed(() => (node.value && schema.model ? schema.model.kindOf(node.value) : null))
const readonly = computed(() => !editor.writable)

const listIndex = computed(() => {
  const last = path.value.at(-1)
  return typeof last === 'number' ? last : null
})
const parentList = computed(() => (listIndex.value === null ? null : getAt(editor.doc, path.value.slice(0, -1))))

function labelFor(p: DocPath, i: number): string {
  const part = p[i]
  if (typeof part === 'number') {
    const section = String(p[i - 1] ?? '')
    return itemLabel(section, getAt(editor.doc, p.slice(0, i + 1)), part)
  }
  return humanize(part)
}

const crumbs = computed(() =>
  path.value.map((_, i) => ({ path: path.value.slice(0, i + 1), label: labelFor(path.value, i) })),
)
const title = computed(() => (path.value.length ? labelFor(path.value, path.value.length - 1) : 'Overview'))
const tag = computed(() => {
  const v = value.value as Record<string, unknown> | undefined
  return v && typeof v === 'object' && typeof v.type === 'string' ? v.type : null
})
const summary = computed(() => (node.value?.['x-summary'] ?? '').replace(/``/g, ''))
const removable = computed(
  () => !readonly.value && path.value.length > 0 && value.value !== undefined && listIndex.value === null,
)
</script>

<template>
  <section class="inspector">
    <header v-if="path.length" class="head">
      <nav class="crumbs" aria-label="Breadcrumb">
        <button class="crumb" @click="editor.select([])">{{ editor.stem }}</button>
        <template v-for="c in crumbs" :key="JSON.stringify(c.path)">
          <ChevronRight class="sep" />
          <button class="crumb" @click="editor.select(c.path)">{{ c.label }}</button>
        </template>
      </nav>
      <div class="title-row">
        <h2 :class="{ mono: listIndex !== null }">{{ title }}</h2>
        <span v-if="tag" class="badge badge-accent mono">{{ tag }}</span>
        <div class="spacer" />
        <template v-if="listIndex !== null && Array.isArray(parentList) && !readonly">
          <button
            class="btn btn-ghost btn-icon btn-sm"
            title="Move up"
            aria-label="Move up"
            :disabled="listIndex === 0"
            @click="ops.move(path.slice(0, -1), listIndex, listIndex - 1)"
          >
            <ArrowUp />
          </button>
          <button
            class="btn btn-ghost btn-icon btn-sm"
            title="Move down"
            aria-label="Move down"
            :disabled="listIndex >= parentList.length - 1"
            @click="ops.move(path.slice(0, -1), listIndex, listIndex + 1)"
          >
            <ArrowDown />
          </button>
          <button class="btn btn-sm" @click="ops.duplicate(path.slice(0, -1), listIndex)"><Copy />Duplicate</button>
          <button class="btn btn-sm btn-danger" @click="ops.remove(path)"><Trash2 />Remove</button>
        </template>
        <button v-else-if="removable" class="btn btn-sm btn-danger" @click="ops.remove(path)">
          <Trash2 />Remove {{ title.toLowerCase() }}
        </button>
      </div>
      <p v-if="summary" class="summary muted">{{ summary }}</p>
    </header>

    <div class="body">
      <FleetOverview v-if="path.length === 0" />
      <div v-else-if="!node" class="empty">This block is not in the scenario schema; edit it in the TOML view.</div>
      <ListPanel v-else-if="kind === 'list'" :path="path" :readonly="readonly" />
      <ObjectPanel v-else :path="path" :node="node" :value="value" :readonly="readonly" />
    </div>
  </section>
</template>

<style scoped>
.inspector {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
}
.head {
  padding: var(--space-4) var(--space-5) var(--space-3);
  border-bottom: 1px solid var(--border);
}
.crumbs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px;
  margin-bottom: var(--space-2);
  font-size: 12px;
}
.crumb {
  padding: 2px 4px;
  border: none;
  border-radius: 4px;
  background: none;
  color: var(--text-faint);
  font: inherit;
  cursor: pointer;
}
.crumb:hover {
  color: var(--text);
  background: var(--surface-hover);
}
.sep {
  width: 12px;
  height: 12px;
  color: var(--text-faint);
}
.title-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.spacer {
  flex: 1;
}
.summary {
  margin: var(--space-2) 0 0;
  font-size: 13px;
  max-width: 760px;
}
.body {
  flex: 1;
  overflow: auto;
  padding: var(--space-5);
}
</style>
