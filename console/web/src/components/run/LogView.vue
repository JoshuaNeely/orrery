<script setup lang="ts">
import { ArrowDownToLine, Search } from 'lucide-vue-next'
import { computed, nextTick, ref, watch } from 'vue'
import type { LogLine } from '@/api/types'

const props = withDefaults(defineProps<{ lines: LogLine[]; max?: number }>(), { max: 3000 })

const source = ref('all')
const query = ref('')
const follow = ref(true)
const box = ref<HTMLElement | null>(null)

const counts = computed(() => {
  const c: Record<string, number> = {}
  for (const l of props.lines) c[l.source] = (c[l.source] ?? 0) + 1
  return c
})

/** 'all', then each source in the order it first logged: services and every spacecraft. */
const sources = computed(() => ['all', ...Object.keys(counts.value)])

const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  const filtered = props.lines.filter(
    (l) => (source.value === 'all' || l.source === source.value) && (!q || l.line.toLowerCase().includes(q)),
  )
  return filtered.slice(-props.max)
})

function tone(line: string): string {
  if (/\b(error|failed|refus|exited|stall)/i.test(line)) return 'bad'
  if (/\b(warn|stale|squat)/i.test(line)) return 'warn'
  if (/\b(ok|booted|world up|stamped|provenance ok)\b/i.test(line)) return 'good'
  return ''
}

watch(
  () => visible.value.length,
  async () => {
    if (!follow.value) return
    await nextTick()
    box.value?.scrollTo({ top: box.value.scrollHeight })
  },
)

function onScroll(): void {
  const el = box.value
  if (!el) return
  follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}

function jump(): void {
  follow.value = true
  box.value?.scrollTo({ top: box.value.scrollHeight, behavior: 'smooth' })
}
</script>

<template>
  <section class="log card">
    <header>
      <div class="tabs" role="tablist" aria-label="Log source">
        <button
          v-for="s in sources"
          :key="s"
          role="tab"
          :aria-selected="source === s"
          :class="{ on: source === s }"
          @click="source = s"
        >
          {{ s }}<span v-if="s !== 'all' && counts[s]" class="n">{{ counts[s] }}</span>
        </button>
      </div>
      <label class="search">
        <Search />
        <input v-model="query" class="input" placeholder="Filter lines" aria-label="Filter log lines" />
      </label>
    </header>
    <div ref="box" class="lines" @scroll="onScroll">
      <div v-if="visible.length === 0" class="faint none">No output yet.</div>
      <div v-for="l in visible" :key="l.seq" class="line" :class="tone(l.line)">
        <span class="src" :class="l.source">{{ l.source }}</span>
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
.tabs {
  display: flex;
  gap: 2px;
}
.tabs button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 var(--space-3);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-muted);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.tabs button.on {
  background: var(--surface-2);
  color: var(--text);
}
.n {
  font-size: 11px;
  color: var(--text-faint);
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
  width: 52px;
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
