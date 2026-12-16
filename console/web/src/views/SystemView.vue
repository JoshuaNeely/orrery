<script setup lang="ts">
import { CircleCheck, CircleX, LoaderCircle, RefreshCw, Square } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { SystemFacts } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { useToasts } from '@/stores/toasts'

const toasts = useToasts()
const facts = ref<SystemFacts | null>(null)
const loading = ref(false)
const confirmStop = ref(false)
const stopping = ref(false)

async function refresh(): Promise<void> {
  loading.value = true
  try {
    facts.value = await api.system()
  } catch (err) {
    toasts.error(err, 'Could not read the system state')
  } finally {
    loading.value = false
  }
}

async function stopFleet(): Promise<void> {
  stopping.value = true
  try {
    const result = await api.stopFleet()
    if (result.exit_code === 0) toasts.success('Fleet stopped')
    else toasts.error(new Error(result.output.trim().split('\n').at(-1) ?? `exit ${result.exit_code}`), 'fleet.sh down')
    confirmStop.value = false
    await refresh()
  } catch (err) {
    toasts.error(err, 'Stop failed')
  } finally {
    stopping.value = false
  }
}

onMounted(refresh)
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>System</h1>
        <p>What this host needs to fly a fleet, and what is running on it now.</p>
      </div>
      <button class="btn" :disabled="loading" @click="refresh">
        <LoaderCircle v-if="loading" class="spin" /><RefreshCw v-else />Refresh
      </button>
    </div>

    <div v-if="facts" class="grid">
      <section class="card box">
        <h2>Docker</h2>
        <div class="row">
          <component :is="facts.docker?.ok ? CircleCheck : CircleX" :class="facts.docker?.ok ? 'ok' : 'bad'" />
          <span>{{ facts.docker?.ok ? `Engine ${facts.docker.detail}` : facts.docker?.detail || 'not answering' }}</span>
        </div>
        <div class="row">
          <component :is="facts.cfs_core_fetched ? CircleCheck : CircleX" :class="facts.cfs_core_fetched ? 'ok' : 'warn'" />
          <span>{{ facts.cfs_core_fetched ? 'cFS core fetched at the cfs.lock pin' : 'cFS core not fetched: the first build fetches it' }}</span>
        </div>
        <p class="faint small">Backend: <code>{{ facts.backend }}</code> (scripts/fleet.sh on this host)</p>
      </section>

      <section class="card box">
        <h2>Images</h2>
        <table class="table">
          <tbody>
            <tr v-for="img in facts.images ?? []" :key="img.image">
              <td>
                <component :is="img.present ? CircleCheck : CircleX" :class="img.present ? 'ok' : 'warn'" class="icon" />
              </td>
              <td>
                <div class="mono">{{ img.image }}</div>
                <div class="faint small">{{ img.role }}</div>
              </td>
              <td class="faint small">{{ img.present ? new Date(img.created!).toLocaleDateString() : 'built at first launch' }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card box wide">
        <div class="head">
          <h2>Running fleet</h2>
          <button
            v-if="facts.containers?.length && !facts.active_run"
            class="btn btn-danger btn-sm"
            @click="confirmStop = true"
          >
            <Square />Stop fleet
          </button>
        </div>
        <p v-if="facts.active_run" class="small">
          Flying <RouterLink :to="`/runs/${facts.active_run.id}`">{{ facts.active_run.stem }}</RouterLink> from the console.
        </p>
        <table v-if="facts.containers?.length" class="table">
          <tbody>
            <tr v-for="c in facts.containers" :key="c.name">
              <td class="mono">{{ c.name }}</td>
              <td class="muted">{{ c.status }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="faint">No orrery containers are running.</p>
        <p v-if="facts.containers?.length && !facts.active_run" class="faint small">
          These were started outside the console. A new run refuses to start while they are up.
        </p>
      </section>

      <section class="card box wide">
        <h2>Paths</h2>
        <dl>
          <dt>orrery</dt>
          <dd class="mono">{{ facts.paths.repo }}</dd>
          <dt>state</dt>
          <dd class="mono">{{ facts.paths.state }}</dd>
          <dt>my scenarios</dt>
          <dd class="mono">{{ facts.paths.library }}</dd>
        </dl>
      </section>
    </div>

    <Modal :open="confirmStop" title="Stop the running fleet" @close="confirmStop = false">
      <p>Run <code>scripts/fleet.sh down</code>? The world stops at a tick boundary and every orrery container is removed.</p>
      <template #footer>
        <button class="btn" @click="confirmStop = false">Cancel</button>
        <button class="btn btn-danger" :disabled="stopping" @click="stopFleet"><Square />Stop fleet</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--space-4);
}
.box {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-5);
}
.wide {
  grid-column: 1 / -1;
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.row svg,
.icon {
  width: 18px;
  height: 18px;
}
.ok {
  color: var(--success);
}
.warn {
  color: var(--warning);
}
.bad {
  color: var(--danger);
}
.small {
  font-size: 12px;
  margin: 0;
}
dl {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: var(--space-2);
  margin: 0;
}
dt {
  color: var(--text-faint);
}
dd {
  margin: 0;
  word-break: break-all;
}
@media (max-width: 900px) {
  .grid {
    grid-template-columns: 1fr;
  }
}
</style>
