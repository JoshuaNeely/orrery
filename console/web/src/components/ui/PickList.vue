<script setup lang="ts" generic="T extends PickItem">
import { Search, X } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import type { PickItem } from './pick'
import { useWindowed } from './windowed'

/** A searchable, scrollable checklist; `modelValue` is the checked keys, in item order. */

const props = withDefaults(
  defineProps<{ items: T[]; modelValue: string[]; placeholder?: string; maxHeight?: string }>(),
  { placeholder: 'Search', maxHeight: '260px' },
)
const emit = defineEmits<{ 'update:modelValue': [keys: string[]] }>()
defineSlots<{ header?: () => unknown; row?: (props: { item: T; checked: boolean }) => unknown }>()

const query = ref('')
const checked = computed(() => new Set(props.modelValue))
const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return q ? props.items.filter((i) => i.label.toLowerCase().includes(q)) : props.items
})
/** Visible items with a group heading wherever the group changes. */
const rows = computed(() =>
  visible.value.map((item, n) => ({ item, heading: item.group && item.group !== visible.value[n - 1]?.group })),
)
const listEl = ref<HTMLElement | null>(null)
// Headings break the one-height rule, so grouped lists render whole.
const grouped = computed(() => props.items.some((i) => i.group))
const { range } = useWindowed(listEl, () => (grouped.value ? 0 : rows.value.length))
const shownRows = computed(() => (grouped.value ? rows.value : rows.value.slice(range.value.start, range.value.end)))

function set(keys: Iterable<string>): void {
  const want = new Set(keys)
  emit(
    'update:modelValue',
    props.items.map((i) => i.key).filter((k) => want.has(k)),
  )
}

function toggle(key: string): void {
  const next = new Set(checked.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  set(next)
}

/** All or none of what the search shows, leaving hidden items as they are. */
function setVisible(on: boolean): void {
  const next = new Set(checked.value)
  for (const i of visible.value) {
    if (on) next.add(i.key)
    else next.delete(i.key)
  }
  set(next)
}
</script>

<template>
  <div class="pick">
    <div class="bar">
      <label class="search">
        <Search />
        <input v-model="query" type="search" :placeholder="placeholder" :aria-label="placeholder" @keydown.esc.stop="query = ''" />
        <button v-if="query" class="clear" aria-label="Clear the search" @click="query = ''"><X /></button>
      </label>
      <button class="link" @click="setVisible(true)">All</button>
      <button class="link" @click="setVisible(false)">None</button>
    </div>
    <slot name="header" />
    <ul ref="listEl" class="list" :style="{ maxHeight }" role="listbox" aria-multiselectable="true">
      <li v-if="!rows.length" class="none">Nothing matches “{{ query }}”.</li>
      <li v-if="range.top" class="spacer" role="presentation" :style="{ height: `${range.top}px` }" />
      <template v-for="{ item, heading } in shownRows" :key="item.key">
        <li v-if="heading" class="group" role="presentation">{{ item.group }}</li>
        <li
          class="row"
          data-row
          role="option"
          :aria-selected="checked.has(item.key)"
          :class="{ off: !checked.has(item.key) }"
          tabindex="0"
          @click="toggle(item.key)"
          @keydown.enter.prevent="toggle(item.key)"
          @keydown.space.prevent="toggle(item.key)"
        >
          <span class="box" :class="{ on: checked.has(item.key) }" aria-hidden="true" />
          <slot name="row" :item="item" :checked="checked.has(item.key)">
            <span v-if="item.color" class="swatch" :style="{ background: item.color }" />
            <span class="label">{{ item.label }}</span>
            <span v-if="item.hint" class="hint">{{ item.hint }}</span>
          </slot>
          <button class="only" :aria-label="`Only ${item.label}`" @click.stop="set([item.key])">only</button>
        </li>
      </template>
      <li v-if="range.bottom" class="spacer" role="presentation" :style="{ height: `${range.bottom}px` }" />
    </ul>
  </div>
</template>

<style scoped>
.pick {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  min-width: 0;
}
.bar {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.search {
  position: relative;
  flex: 1;
  display: flex;
  align-items: center;
}
.search > svg {
  position: absolute;
  left: 9px;
  width: 14px;
  height: 14px;
  color: var(--text-faint, #9aa3b8);
  pointer-events: none;
}
.search input {
  width: 100%;
  height: 28px;
  padding: 0 26px 0 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border, rgba(255, 255, 255, 0.1));
  background: var(--surface, rgba(255, 255, 255, 0.04));
  color: inherit;
  font: inherit;
  font-size: 12.5px;
}
.search input::-webkit-search-cancel-button {
  display: none;
}
.search input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: var(--focus);
}
.clear {
  position: absolute;
  right: 3px;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 4px;
  background: none;
  color: var(--text-faint, #9aa3b8);
  cursor: pointer;
}
.clear svg {
  width: 13px;
  height: 13px;
}
.link {
  border: none;
  background: none;
  padding: 2px 4px;
  color: var(--accent-strong, var(--accent));
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.link:hover {
  text-decoration: underline;
}
.list {
  list-style: none;
  margin: 0;
  padding: 2px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
  border-radius: var(--radius-sm);
  scrollbar-width: thin;
}
.group {
  padding: 6px 8px 2px;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--text-faint, #9aa3b8);
}
.row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 26px;
  padding: 2px 8px;
  border-radius: 5px;
  font-size: 12.5px;
  cursor: pointer;
  user-select: none;
}
.row:hover {
  background: var(--surface-2, rgba(255, 255, 255, 0.06));
}
.row:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.row.off {
  opacity: 0.55;
}
.box {
  flex: none;
  width: 14px;
  height: 14px;
  border-radius: 4px;
  border: 1.5px solid var(--text-faint, #9aa3b8);
}
.box.on {
  border-color: var(--accent);
  background: var(--accent)
    url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='3.5'%3E%3Cpath d='m5 12 5 5 9-10'/%3E%3C/svg%3E")
    center / 10px no-repeat;
}
.swatch {
  flex: none;
  width: 9px;
  height: 9px;
  border-radius: 50%;
}
.label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.hint {
  color: var(--text-faint, #9aa3b8);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}
.only {
  visibility: hidden;
  border: none;
  background: none;
  padding: 0 2px;
  color: var(--accent-strong, var(--accent));
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.row:hover .only,
.row:focus-visible .only {
  visibility: visible;
}
.spacer {
  padding: 0;
}
.none {
  padding: 8px;
  font-size: 12px;
  color: var(--text-faint, #9aa3b8);
}
</style>
