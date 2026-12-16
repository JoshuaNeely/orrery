<script setup lang="ts">
import { ArrowDown, ArrowUp, Copy, Trash2 } from 'lucide-vue-next'
import { computed } from 'vue'
import type { DocPath } from '@/api/types'
import { useBlockOps } from '@/composables/useBlockOps'
import { getAt, itemLabel } from '@/schema/model'
import { pathKey, useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import AddMenu from './AddMenu.vue'

const props = defineProps<{ path: DocPath; readonly: boolean }>()
const editor = useEditorStore()
const schema = useSchemaStore()
const ops = useBlockOps()

const key = computed(() => String([...props.path].reverse().find((p) => typeof p === 'string') ?? ''))
const items = computed(() => {
  const v = getAt(editor.doc, props.path)
  return Array.isArray(v) ? v : []
})
const info = computed(() => {
  const parentPath = props.path.slice(0, -1)
  const parent = schema.model!.nodeAt(parentPath, editor.doc)
  const prop = parent?.properties?.[key.value]
  return prop && parent ? schema.model!.fieldInfo(key.value, prop, parent) : null
})
const wakes = computed(() => [...new Set((info.value?.variants ?? []).flatMap((v) => schema.appsFor(v.tag)))])

function tagOf(item: unknown): string | null {
  const d = info.value?.discriminator
  const tag = d ? (item as Record<string, unknown>)?.[d] : null
  return typeof tag === 'string' ? tag : null
}

function issues(i: number): number {
  return editor.issuesByPath.within.get(pathKey([...props.path, i])) ?? 0
}
</script>

<template>
  <div class="list">
    <p v-if="info?.doc" class="muted doc">{{ info.doc }}</p>
    <div v-if="items.length === 0" class="empty card">Nothing here yet.</div>
    <ul v-else class="rows">
      <li v-for="(item, i) in items" :key="i" class="row card" :class="{ bad: issues(i) }">
        <button class="open" @click="editor.select([...path, i])">
          <span class="mono name">{{ itemLabel(key, item, i) }}</span>
          <span v-if="tagOf(item)" class="badge mono">{{ tagOf(item) }}</span>
          <span v-if="issues(i)" class="badge badge-danger">{{ issues(i) }} problem{{ issues(i) > 1 ? 's' : '' }}</span>
        </button>
        <div v-if="!readonly" class="actions">
          <button class="btn btn-ghost btn-icon btn-sm" aria-label="Move up" :disabled="i === 0" @click="ops.move(path, i, i - 1)">
            <ArrowUp />
          </button>
          <button
            class="btn btn-ghost btn-icon btn-sm"
            aria-label="Move down"
            :disabled="i === items.length - 1"
            @click="ops.move(path, i, i + 1)"
          >
            <ArrowDown />
          </button>
          <button class="btn btn-ghost btn-icon btn-sm" aria-label="Duplicate" @click="ops.duplicate(path, i)">
            <Copy />
          </button>
          <button class="btn btn-ghost btn-icon btn-sm btn-danger" aria-label="Remove" @click="ops.remove([...path, i])">
            <Trash2 />
          </button>
        </div>
      </li>
    </ul>
    <AddMenu
      v-if="info && !readonly"
      size="md"
      :label="info.variants.length ? `Add to ${info.label.toLowerCase()}` : `Add ${info.label.toLowerCase()}`"
      :variants="info.variants"
      :wakes="wakes"
      @pick="(tag) => ops.addToList(path, info!, tag)"
    />
  </div>
</template>

<style scoped>
.list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-3);
  max-width: 880px;
}
.doc {
  margin: 0;
}
.rows {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  width: 100%;
}
.row {
  display: flex;
  align-items: center;
  padding: 4px 6px 4px 4px;
}
.row.bad {
  border-color: var(--danger);
}
.open {
  flex: 1;
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  height: 36px;
  padding: 0 var(--space-3);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.open:hover {
  background: var(--surface-hover);
}
.name {
  font-weight: 500;
}
.actions {
  display: flex;
  gap: 2px;
}
</style>
