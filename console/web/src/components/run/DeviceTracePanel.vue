<script setup lang="ts">
/** A pack's device bus traffic: counts per device, a filter, and the transactions in step order. */
import { CircleAlert, LoaderCircle } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { DeviceTraceFilter, DeviceTraceKind, DeviceTraceLine, DeviceTracePage } from '@/api/types'
import { detail, KIND_LABELS, tail } from '@/components/run/deviceTrace'
import SelectBox from '@/components/ui/SelectBox.vue'

const props = defineProps<{ kind: 'run' | 'flight'; source: string; live?: boolean }>()
const emit = defineEmits<{ missing: [] }>()

// A live run's trace is polled; the table keeps its newest lines.
const POLL_MS = 2000
const LIVE_CAP = 2000

const page = ref<DeviceTracePage | null>(null)
const lines = ref<DeviceTraceLine[]>([])
const error = ref<string | null>(null)
const loading = ref(false)
const vehicle = ref('')
const device = ref('')
const kind = ref<DeviceTraceKind | ''>('')
const faulted = ref(false)
let timer: number | undefined
let generation = 0

const filter = computed<DeviceTraceFilter>(() => ({
  vehicle: vehicle.value || undefined,
  device: device.value || undefined,
  kind: kind.value || undefined,
  faulted: faulted.value,
}))
const vehicles = computed(() => Object.keys(page.value?.spacecraft ?? {}))
const devices = computed(() => {
  const names = vehicle.value ? (page.value?.spacecraft[vehicle.value] ?? []) : Object.values(page.value?.spacecraft ?? {}).flat()
  return [...new Set(names)]
})
const counts = computed(() =>
  Object.entries(page.value?.summary ?? {}).flatMap(([v, byDevice]) =>
    Object.entries(byDevice).map(([d, c]) => ({ vehicle: v, device: d, ...c })),
  ),
)
const vehicleOptions = computed(() => [{ value: '', label: 'every spacecraft' }, ...vehicles.value.map((v) => ({ value: v, label: v }))])
const deviceOptions = computed(() => [{ value: '', label: 'every device' }, ...devices.value.map((d) => ({ value: d, label: d }))])
const kindOptions = [
  { value: '' as const, label: 'every kind' },
  ...(Object.keys(KIND_LABELS) as DeviceTraceKind[]).map((k) => ({ value: k, label: KIND_LABELS[k] })),
]

async function load(more = false): Promise<void> {
  const mine = ++generation
  loading.value = true
  try {
    const after = more ? (lines.value.at(-1)?.n ?? 0) : 0
    const next = await api.deviceTrace(props.kind, props.source, filter.value, after)
    if (mine !== generation) return
    page.value = next
    lines.value = more ? lines.value.concat(next.records) : next.records
    error.value = null
  } catch (err) {
    if (mine !== generation) return
    if (err instanceof Error && 'status' in err && err.status === 404) emit('missing')
    else error.value = err instanceof Error ? err.message : String(err)
  } finally {
    if (mine === generation) loading.value = false
  }
}

async function poll(): Promise<void> {
  const mine = generation
  try {
    const next = await api.deviceTrace(props.kind, props.source, filter.value, lines.value.at(-1)?.n ?? 0)
    if (mine !== generation) return
    page.value = next
    lines.value = tail(lines.value, next.records, LIVE_CAP)
  } catch {
    /* the next poll retries */
  }
}

watch(filter, () => void load())
watch(
  () => props.live,
  (live) => {
    window.clearInterval(timer)
    timer = live ? window.setInterval(() => void poll(), POLL_MS) : undefined
    if (!live) void load()
  },
)
onMounted(() => {
  void load()
  if (props.live) timer = window.setInterval(() => void poll(), POLL_MS)
})
onBeforeUnmount(() => window.clearInterval(timer))

function pick(v: string, d: string): void {
  vehicle.value = v
  device.value = d
}
</script>

<template>
  <div class="trace">
    <div class="panel-title">Device bus</div>
    <div v-if="counts.length" class="counts">
      <button
        v-for="c in counts"
        :key="`${c.vehicle}/${c.device}`"
        class="badge count"
        :class="{ 'badge-danger': c.faulted > 0, chosen: vehicle === c.vehicle && device === c.device }"
        :title="`Show only ${c.device} on ${c.vehicle}`"
        @click="pick(c.vehicle, c.device)"
      >
        <span v-if="vehicles.length > 1" class="faint">{{ c.vehicle }}</span>
        <strong>{{ c.device }}</strong>
        {{ c.records }}
        <template v-if="c.faulted">· {{ c.faulted }} faulted</template>
      </button>
      <span v-if="page?.dropped" class="badge badge-warning">{{ page.dropped }} not recorded</span>
    </div>
    <div class="filters">
      <SelectBox v-if="vehicles.length > 1" v-model="vehicle" :options="vehicleOptions" />
      <SelectBox v-model="device" :options="deviceOptions" />
      <SelectBox v-model="kind" :options="kindOptions" />
      <label class="toggle">
        <button class="switch" role="switch" :aria-checked="faulted" @click="faulted = !faulted" />
        Faulted only
      </label>
      <span class="faint">{{ page?.matched ?? 0 }} matching</span>
    </div>
    <p v-if="error" class="faint"><CircleAlert />{{ error }}</p>
    <div v-else-if="!page" class="faint"><LoaderCircle class="spin" />Loading…</div>
    <p v-else-if="!lines.length" class="faint">No traffic matches.</p>
    <div v-else class="scroll">
      <table class="table">
        <thead>
          <tr>
            <th class="num">t [s]</th>
            <th class="num">Step</th>
            <th v-if="vehicles.length > 1">Spacecraft</th>
            <th>Device</th>
            <th>Kind</th>
            <th>Bytes</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="line in lines" :key="line.n" :class="{ faulted: line.faulted || line.dropped }">
            <td class="num mono">{{ line.t.toFixed(1) }}</td>
            <td class="num mono faint">{{ line.step }}</td>
            <td v-if="vehicles.length > 1" class="mono">{{ line.vehicle }}</td>
            <td class="mono">{{ line.device ?? '–' }}</td>
            <td>
              {{ line.kind ? KIND_LABELS[line.kind] : 'dropped' }}
              <span v-if="line.faulted" class="badge badge-danger">faulted</span>
            </td>
            <td class="mono bytes">{{ detail(line) }}</td>
          </tr>
        </tbody>
      </table>
      <button v-if="page.more && !live" class="btn btn-sm more" :disabled="loading" @click="load(true)">
        Load more
      </button>
    </div>
  </div>
</template>

<style scoped>
.trace {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.counts,
.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.count {
  cursor: pointer;
  gap: 4px;
}
.count.chosen {
  outline: 1px solid currentColor;
}
.toggle {
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.scroll {
  max-height: 420px;
  overflow: auto;
}
.table {
  font-size: 12px;
}
.num {
  text-align: right;
}
.bytes {
  word-break: break-all;
}
tr.faulted td {
  background: var(--danger-soft);
}
.more {
  margin-top: var(--space-2);
}
</style>
