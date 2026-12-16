<script setup lang="ts">
import { computed, ref } from 'vue'
import { FileCode2 } from 'lucide-vue-next'
import { buildTree } from '@/schema/tree'
import { pathKey, useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import OutlineNode from './OutlineNode.vue'

const editor = useEditorStore()
const schema = useSchemaStore()

const tree = computed(() => (schema.model ? buildTree(schema.model, editor.doc) : []))
const present = computed(() => tree.value.filter((n) => n.present))
const absent = computed(() => tree.value.filter((n) => !n.present))
const collapsed = ref(new Set<string>())

function toggle(key: string): void {
  const next = new Set(collapsed.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsed.value = next
}

const rootSelected = computed(() => editor.selected.length === 0)
</script>

<template>
  <nav class="outline" aria-label="Scenario outline">
    <button class="root" :class="{ selected: rootSelected }" @click="editor.select([])">
      <FileCode2 />
      <span class="mono">{{ editor.stem }}.toml</span>
      <span v-if="editor.issuesByPath.within.get('[]')" class="count">
        {{ editor.issuesByPath.within.get('[]') }}
      </span>
    </button>
    <ul role="tree">
      <OutlineNode
        v-for="node in present"
        :key="pathKey(node.path)"
        :node="node"
        :depth="0"
        :collapsed="collapsed"
        @toggle="toggle"
      />
    </ul>
    <template v-if="absent.length">
      <div class="panel-title absent-title">Not in this scenario</div>
      <ul role="tree">
        <OutlineNode
          v-for="node in absent"
          :key="pathKey(node.path)"
          :node="node"
          :depth="0"
          :collapsed="collapsed"
          @toggle="toggle"
        />
      </ul>
    </template>
  </nav>
</template>

<style scoped>
.outline {
  height: 100%;
  overflow: auto;
  padding: var(--space-3) var(--space-2);
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.root {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  width: 100%;
  height: 32px;
  padding: 0 var(--space-2);
  margin-bottom: var(--space-2);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.root svg {
  width: 16px;
  height: 16px;
  color: var(--accent);
}
.root:hover {
  background: var(--surface-hover);
}
.root.selected {
  background: var(--accent-soft);
}
.count {
  margin-left: auto;
  min-width: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11px;
  text-align: center;
}
.absent-title {
  margin: var(--space-4) var(--space-2) var(--space-1);
}
</style>
