<script setup lang="ts">
import { ArrowDownToLine, ChevronDown, Search } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { LogLine } from '@/api/types'
import PickList from '@/components/ui/PickList.vue'
import type { PickItem } from '@/components/ui/pick'

const props = withDefaults(defineProps<{ lines: LogLine[]; vehicles?: string[]; max?: number }>(), {
  vehicles: () => [],
  max: 3000,
})

/** Services that log during a run, listed before they have said anything. */
const SERVICES = ['control', 'build', 'world', 'render']

/** Checked sources; null shows every source, including ones that have not logged yet. */
const shown = ref<string[] | null>(null)
const query = ref('')
const follow = ref(true)
const box = ref<HTMLElement | null>(null)
const picker = ref<HTMLElement | null>(null)
const open = ref(false)

const vehicleSet = computed(() => new Set(props.vehicles))

/** The spacecraft a line is about: its own output, or a build line it prefixes. */
function subject(l: LogLine): string | null {
  if (vehicleSet.value.has(l.source)) return l.source
  if (l.source !== 'build') return null
  const name = l.line.slice(0, l.line.indexOf(': '))
  return vehicleSet.value.has(name) ? name : null
}

const counts = computed(() => {
  const c: Record<string, number> = {}
  for (const l of props.lines) {
    c[l.source] = (c[l.source] ?? 0) + 1
    const who = l.source === 'build' ? subject(l) : null
    if (who) c[who] = (c[who] ?? 0) + 1
  }
  return c
})

const items = computed<PickItem[]>(() => {
  const services = [...SERVICES, ...Object.keys(counts.value)].filter(
    (s, i, all) => !vehicleSet.value.has(s) && all.indexOf(s) === i,
  )
  const hint = (k: string) => (counts.value[k] ? String(counts.value[k]) : '')
  return [
    ...services.map((k) => ({ key: k, label: k, hint: hint(k), group: props.vehicles.length ? 'Services' : undefined })),
    ...props.vehicles.map((k) => ({ key: k, label: k, hint: hint(k), group: 'Spacecraft' })),
  ]
})

const checked = computed({
  get: () => shown.value ?? items.value.map((i) => i.key),
  set: (keys: string[]) => {
    shown.value = keys.length === items.value.length ? null : keys
  },
})

const summary = computed(() => {
  const keys = shown.value
  if (keys === null) return 'All sources'
  if (keys.length === 0) return 'No sources'
  if (keys.length <= 2) return keys.join(', ')
  return `${keys.length} of ${items.value.length} sources`
})

const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  const want = shown.value === null ? null : new Set(shown.value)
  const filtered = props.lines.filter((l) => {
    if (want && !want.has(l.source)) {
      const who = subject(l)
      if (!who || !want.has(who)) return false
    }
    return !q || l.line.toLowerCase().includes(q)
  })
  return filtered.slice(-props.max)
})

function tone(line: string): string {
  if (/\b(error|failed|refus|exited|stall)/i.test(line)) return 'bad'
  if (/\b(warn|stale|squat)/i.test(line)) return 'warn'
  if (/\b(ok|booted|world up|stamped|provenance ok)\b/i.test(line)) return 'good'
  return ''
}

function toBottom(): void {
  const el = box.value
  if (el) el.scrollTop = el.scrollHeight
}

// The newest line, not the count: the count stops changing once it reaches `max`.
watch(
  () => [visible.value[visible.value.length - 1]?.seq, visible.value.length],
  async () => {
    if (!follow.value) return
    await nextTick()
    toBottom()
  },
)

function onScroll(): void {
  const el = box.value
  if (!el) return
  follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}

function jump(): void {
  follow.value = true
  toBottom()
}

function onOutside(event: MouseEvent): void {
  if (picker.value && !picker.value.contains(event.target as Node)) open.value = false
}
watch(open, (isOpen) => {
  if (isOpen) document.addEventListener('mousedown', onOutside)
  else document.removeEventListener('mousedown', onOutside)
})
onBeforeUnmount(() => document.removeEventListener('mousedown', onOutside))
</script>

<template>
  <section class="log card">
    <header>
      <div ref="picker" class="picker">
        <button
          class="btn btn-sm sources"
          :class="{ filtered: shown !== null }"
          aria-haspopup="listbox"
          :aria-expanded="open"
          @click="open = !open"
        >
          {{ summary }}<ChevronDown />
        </button>
        <div v-if="open" class="popover card" @keydown.esc="open = false">
          <PickList v-model="checked" :items="items" placeholder="Find a source" max-height="320px" />
          <p class="tip faint">A spacecraft shows its own output and its firmware build.</p>
        </div>
      </div>
      <label class="search">
        <Search />
        <input v-model="query" class="input" placeholder="Filter lines" aria-label="Filter log lines" />
      </label>
    </header>
    <div ref="box" class="lines" @scroll="onScroll">
      <div v-if="visible.length === 0" class="faint none">
        {{ lines.length ? 'No lines match these filters.' : 'No output yet.' }}
      </div>
      <div v-for="l in visible" :key="l.seq" class="line" :class="tone(l.line)">
        <span class="src" :class="l.source" :title="l.source">{{ l.source }}</span>
        <span class="txt">{{ l.line }}</span>
      </div>
    </div>
    <button v-if="!follow" class="btn btn-sm jump" @click="jump"><ArrowDownToLine />Latest</button>
  </section>
</template>

<style scoped>
.log {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}
header {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-bottom: 1px solid var(--border);
}
.picker {
  position: relative;
}
.sources {
  gap: 6px;
  max-width: 260px;
}
.sources svg {
  width: 14px;
  height: 14px;
}
.sources.filtered {
  border-color: var(--accent);
  color: var(--accent-strong, var(--accent));
}
.popover {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  left: 0;
  width: 280px;
  padding: var(--space-3);
  box-shadow: var(--shadow);
}
.tip {
  margin: var(--space-2) 0 0;
  font-size: 11.5px;
}
.search {
  position: relative;
  margin-left: auto;
  width: 220px;
}
.search svg {
  position: absolute;
  left: 9px;
  top: 7px;
  width: 14px;
  height: 14px;
  color: var(--text-faint);
}
.search .input {
  height: 28px;
  padding-left: 30px;
  font-size: 12.5px;
}
.lines {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--space-2) 0;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  background: var(--bg-elevated);
}
.none {
  padding: var(--space-3);
}
.line {
  display: flex;
  gap: var(--space-3);
  padding: 0 var(--space-3);
  white-space: pre-wrap;
  word-break: break-word;
}
.line:hover {
  background: var(--surface);
}
.src {
  flex: none;
  width: 64px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-faint);
  text-align: right;
}
.src.build {
  color: var(--warning);
}
.src.world {
  color: var(--teal);
}
.src.console {
  color: var(--accent);
}
.line.bad .txt {
  color: var(--danger);
}
.line.warn .txt {
  color: var(--warning);
}
.line.good .txt {
  color: var(--success);
}
.jump {
  position: absolute;
  right: var(--space-4);
  bottom: var(--space-3);
  box-shadow: var(--shadow);
}
</style>
