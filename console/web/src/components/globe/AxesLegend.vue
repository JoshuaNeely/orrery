<script setup lang="ts">
import { ChevronDown, X } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import type { ArrowGroup, ArrowSpec } from '@/globe/arrows'

/** What each arrow at the selected spacecraft shows, with a switch per arrow and per group. */
const props = defineProps<{
  arrows: ArrowSpec[]
  hidden: string[]
  /** The selected spacecraft's name; null when none is selected. */
  spacecraft: string | null
}>()
const emit = defineEmits<{ 'update:hidden': [keys: string[]]; close: [] }>()

const GROUPS: { group: ArrowGroup; title: string; note: string }[] = [
  { group: 'body', title: 'Body frame', note: 'The spacecraft’s attitude' },
  { group: 'ric', title: 'RIC frame', note: 'Its orbit: radial, in-track, cross-track' },
  { group: 'direction', title: 'Directions', note: 'From the spacecraft' },
]

const off = computed(() => new Set(props.hidden))
const collapsed = ref(false)
const groups = computed(() =>
  GROUPS.map((g) => ({ ...g, arrows: props.arrows.filter((a) => a.group === g.group) })).filter((g) => g.arrows.length),
)

function setShown(keys: string[], on: boolean): void {
  const next = new Set(props.hidden)
  for (const key of keys) {
    if (on) next.delete(key)
    else next.add(key)
  }
  emit('update:hidden', [...next])
}
</script>

<template>
  <section class="legend card" aria-label="Axes legend">
    <header>
      <span class="title">
        Axes
        <template v-if="spacecraft">at <strong>{{ spacecraft }}</strong></template>
      </span>
      <span class="actions">
        <button
          class="close"
          :class="{ turned: collapsed }"
          :aria-expanded="!collapsed"
          aria-label="Collapse the axes legend"
          @click="collapsed = !collapsed"
        >
          <ChevronDown />
        </button>
        <button class="close" aria-label="Close the axes legend" @click="emit('close')"><X /></button>
      </span>
    </header>
    <template v-if="!collapsed">
    <p v-if="!spacecraft" class="faint note">Select a spacecraft to draw its axes.</p>
    <div v-for="g in groups" :key="g.group" class="group">
      <div class="group-head">
        <span>
          <span class="group-title">{{ g.title }}</span>
          <span class="faint group-note">{{ g.note }}</span>
        </span>
        <button
          class="switch small"
          role="switch"
          :aria-checked="g.arrows.some((a) => !off.has(a.key))"
          :aria-label="`All ${g.title} arrows`"
          @click="setShown(g.arrows.map((a) => a.key), !g.arrows.some((a) => !off.has(a.key)))"
        />
      </div>
      <ul>
        <li v-for="a in g.arrows" :key="a.key" :class="{ off: off.has(a.key) }">
          <button
            class="row"
            role="switch"
            :aria-checked="!off.has(a.key)"
            :aria-label="`${a.label}: ${a.meaning}`"
            @click="setShown([a.key], off.has(a.key))"
          >
            <span class="box" :class="{ on: !off.has(a.key) }" aria-hidden="true" />
            <span class="arrow" :style="{ color: a.color }" aria-hidden="true" />
            <span class="label" :style="{ color: a.color }">{{ a.label }}</span>
            <span class="meaning">{{ a.meaning }}</span>
          </button>
        </li>
      </ul>
    </div>
    </template>
  </section>
</template>

<style scoped>
.legend {
  width: 300px;
  max-height: calc(100% - 160px);
  overflow-y: auto;
  padding: var(--space-3);
  background: rgba(10, 12, 18, 0.86);
  backdrop-filter: blur(10px);
  border-color: rgba(255, 255, 255, 0.08);
  color: #e7eaf2;
  font-size: 12px;
  scrollbar-width: thin;
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-1);
}
.title {
  font-size: 12.5px;
}
.title strong {
  font-weight: 600;
}
.close {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #9aa3b8;
  cursor: pointer;
}
.actions {
  display: flex;
  gap: 2px;
}
.close.turned svg {
  transform: rotate(180deg);
}
.close:hover {
  background: rgba(255, 255, 255, 0.08);
  color: #e7eaf2;
}
.close svg {
  width: 14px;
  height: 14px;
}
.note {
  margin: 0 0 var(--space-2);
}
.group + .group {
  margin-top: var(--space-2);
  padding-top: var(--space-2);
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
.group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: 2px;
}
.group-title {
  font-weight: 600;
  margin-right: 6px;
}
.group-note {
  font-size: 11px;
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.row {
  display: grid;
  grid-template-columns: 14px 22px auto 1fr;
  align-items: start;
  gap: 8px;
  width: 100%;
  padding: 3px 4px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.row:hover {
  background: rgba(255, 255, 255, 0.06);
}
.row:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
li.off .row {
  opacity: 0.5;
}
.box,
.arrow {
  margin-top: 2px;
}
.arrow {
  margin-top: 7px;
}
.box {
  width: 13px;
  height: 13px;
  border-radius: 4px;
  border: 1.5px solid #9aa3b8;
}
.box.on {
  background: var(--accent, #7c8cff);
  border-color: var(--accent, #7c8cff);
}
/* A short arrow in the arrow's colour. */
.arrow {
  position: relative;
  height: 2px;
  background: currentColor;
}
.arrow::after {
  content: '';
  position: absolute;
  right: -2px;
  top: -4px;
  border-left: 7px solid currentColor;
  border-top: 5px solid transparent;
  border-bottom: 5px solid transparent;
}
.label {
  font-weight: 700;
  white-space: nowrap;
}
.meaning {
  color: #b4bccd;
  line-height: 1.3;
}
.switch.small {
  transform: scale(0.8);
  transform-origin: right center;
}
</style>
