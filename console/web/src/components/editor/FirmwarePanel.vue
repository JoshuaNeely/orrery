<script setup lang="ts">
import { ArchiveRestore, CircleCheck, Cpu, Hammer, LoaderCircle, OctagonX, RefreshCw } from 'lucide-vue-next'
import { computed } from 'vue'
import type { FirmwarePlan, VehiclePlan } from '@/api/types'

const props = defineProps<{
  plan: FirmwarePlan | null
  loading?: boolean
  error?: string | null
  compact?: boolean
  launched?: boolean
  stale?: boolean
}>()
const emit = defineEmits<{ refresh: [] }>()

const meta: Record<VehiclePlan['status'], { label: string; tone: string; icon: unknown }> = {
  current: { label: 'up to date', tone: 'success', icon: CircleCheck },
  cached: { label: 'cached', tone: 'success', icon: ArchiveRestore },
  rebuild: { label: 'rebuilds', tone: 'warning', icon: Hammer },
  build: { label: 'first build', tone: 'warning', icon: Hammer },
  blocked: { label: 'blocked', tone: 'danger', icon: OctagonX },
}

const cachedCount = computed(() => props.plan?.vehicles.filter((v) => v.status === 'cached').length ?? 0)

function short(hash: string | null): string {
  return hash ? hash.slice(0, 12) : '—'
}
</script>

<template>
  <section class="firmware">
    <div class="panel-title">
      <Cpu />Flight software
      <button
        v-if="!compact"
        class="btn btn-ghost btn-icon btn-sm refresh"
        aria-label="Recheck firmware"
        :disabled="loading"
        @click="emit('refresh')"
      >
        <LoaderCircle v-if="loading" class="spin" />
        <RefreshCw v-else />
      </button>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-else-if="!plan" class="faint">{{ loading ? 'Checking builds…' : 'Shown once the scenario is valid.' }}</p>
    <template v-else>
      <p v-if="stale" class="stale faint">Out of date: rechecked when the scenario is valid.</p>
      <p class="lead" :class="plan.needs_build ? 'warn' : 'ok'">
        <template v-if="plan.needs_build && launched">
          This run compiled {{ plan.vehicles.filter((v) => v.status === 'build' || v.status === 'rebuild').length }}
          of {{ plan.vehicles.length }} firmware builds before boot, in <code>orrery-cfs:dev</code>.
        </template>
        <template v-else-if="plan.needs_build">
          Launching compiles {{ plan.vehicles.filter((v) => v.status === 'build' || v.status === 'rebuild').length }}
          of {{ plan.vehicles.length }} firmware builds first, inside the <code>orrery-cfs:dev</code> builder image.
        </template>
        <template v-else-if="cachedCount">
          No compiling: {{ cachedCount === 1 ? 'one cached build' : `${cachedCount} cached builds` }}
          {{ launched ? (cachedCount === 1 ? 'was' : 'were') : cachedCount === 1 ? 'is' : 'are' }}
          swapped in before boot.
        </template>
        <template v-else>Every spacecraft {{ launched ? 'booted' : 'boots' }} its existing build.</template>
      </p>
      <ul :class="{ dim: stale }">
        <li v-for="v in plan.vehicles" :key="v.vehicle" class="vehicle">
          <div class="row">
            <component :is="meta[v.status].icon" class="icon" :class="meta[v.status].tone" />
            <span class="mono name">{{ v.vehicle }}</span>
            <span class="badge" :class="`badge-${meta[v.status].tone}`">{{ meta[v.status].label }}</span>
          </div>
          <p v-for="r in v.reasons" :key="r" class="reason">{{ r }}</p>
          <div v-if="!compact" class="apps">
            <span
              v-for="app in v.apps"
              :key="app"
              class="app mono"
              :class="{ added: v.apps_added.includes(app) }"
            >{{ app }}</span>
            <span v-for="app in v.apps_removed" :key="`-${app}`" class="app mono removed">{{ app }}</span>
          </div>
          <p v-if="!compact && v.predicted" class="hash faint mono" :title="`predicted ${v.predicted}\nstamped ${v.stamped ?? 'none'}`">
            {{ short(v.stamped) }} → {{ short(v.predicted) }}
          </p>
        </li>
      </ul>
      <p v-for="n in plan.notes" :key="n" class="note faint">{{ n }}</p>
    </template>
  </section>
</template>

<style scoped>
.firmware {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.panel-title svg {
  width: 13px;
  height: 13px;
}
.refresh {
  margin-left: auto;
}
.lead {
  margin: 0;
  font-size: 13px;
}
.lead.warn {
  color: var(--warning);
}
.lead.ok {
  color: var(--success);
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.vehicle {
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}
.row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.name {
  flex: 1;
  font-weight: 500;
}
.icon {
  width: 15px;
  height: 15px;
}
.icon.success {
  color: var(--success);
}
.icon.warning {
  color: var(--warning);
}
.icon.danger {
  color: var(--danger);
}
.reason {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.apps {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: var(--space-2);
}
.app {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-2);
  color: var(--text-muted);
  font-size: 11px;
}
.app.added {
  background: var(--warning-soft);
  color: var(--warning);
}
.app.removed {
  background: var(--danger-soft);
  color: var(--danger);
  text-decoration: line-through;
}
.hash {
  margin: 6px 0 0;
  font-size: 11px;
}
.stale {
  margin: 0;
  font-size: 12px;
  font-style: italic;
}
.dim {
  opacity: 0.5;
}
.note {
  margin: 0;
  font-size: 12px;
}
.error {
  margin: 0;
  color: var(--danger);
  font-size: 13px;
}
</style>
