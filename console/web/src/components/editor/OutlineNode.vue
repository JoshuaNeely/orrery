<script setup lang="ts">
import { ChevronRight } from 'lucide-vue-next'
import { computed } from 'vue'
import type { TreeNode } from '@/schema/tree'
import { pathKey, useEditorStore } from '@/stores/editor'
import { sectionIcon } from './icons'

const props = defineProps<{ node: TreeNode; depth: number; collapsed: Set<string> }>()
const emit = defineEmits<{ toggle: [key: string] }>()

const editor = useEditorStore()
const key = computed(() => pathKey(props.node.path))
const open = computed(() => !props.collapsed.has(key.value))
const selected = computed(() => pathKey(editor.selected) === key.value)
const issues = computed(() => editor.issuesByPath.within.get(key.value) ?? 0)
const icon = computed(() => sectionIcon(props.node))
</script>

<template>
  <li role="treeitem" :aria-expanded="node.children.length ? open : undefined" :aria-selected="selected">
    <div
      class="row"
      :class="{ selected, absent: !node.present }"
      :style="{ paddingLeft: `${8 + depth * 14}px` }"
      @click="editor.select(node.path)"
    >
      <button
        v-if="node.children.length"
        class="twist"
        :class="{ open }"
        :aria-label="open ? 'Collapse' : 'Expand'"
        @click.stop="emit('toggle', key)"
      >
        <ChevronRight />
      </button>
      <span v-else class="twist-space" />
      <component :is="icon" class="icon" />
      <span class="label" :class="{ mono: node.kind === 'item' }">{{ node.label }}</span>
      <span v-if="node.kind === 'list' && node.children.length" class="faint n">{{ node.children.length }}</span>
      <span v-if="node.detail && node.detail !== node.label" class="detail faint">{{ node.detail }}</span>
      <span v-if="issues" class="count" :title="`${issues} problem${issues > 1 ? 's' : ''}`">{{ issues }}</span>
    </div>
    <ul v-if="node.children.length && open" role="group">
      <OutlineNode
        v-for="child in node.children"
        :key="pathKey(child.path)"
        :node="child"
        :depth="depth + 1"
        :collapsed="collapsed"
        @toggle="(k) => emit('toggle', k)"
      />
    </ul>
  </li>
</template>

<style scoped>
ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.row {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding-right: 8px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  color: var(--text-muted);
  user-select: none;
}
.row:hover {
  background: var(--surface-hover);
  color: var(--text);
}
.row.selected {
  background: var(--accent-soft);
  color: var(--text);
}
.row.absent {
  color: var(--text-faint);
}
.twist,
.twist-space {
  width: 16px;
  height: 16px;
  flex: none;
}
.twist {
  display: grid;
  place-items: center;
  padding: 0;
  border: none;
  background: none;
  color: var(--text-faint);
  cursor: pointer;
}
.twist svg {
  width: 14px;
  height: 14px;
  transition: transform var(--transition);
}
.twist.open svg {
  transform: rotate(90deg);
}
.icon {
  width: 15px;
  height: 15px;
  flex: none;
  opacity: 0.85;
}
.label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}
.n {
  font-size: 11.5px;
}
.detail {
  max-width: 45%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
}
.count {
  min-width: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11px;
  text-align: center;
}
</style>
