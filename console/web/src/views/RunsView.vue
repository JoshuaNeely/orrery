<script setup lang="ts">
import { Camera, History, LoaderCircle, PlaneTakeoff, Upload } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import { session } from '@/auth/session'
import type { FlightRecord } from '@/api/types'
import { formatDuration, formatTime, secondsBetween, statusLabel, statusTone } from '@/components/run/status'
import { gradeLabel, gradeTone } from '@/components/run/grade'
import { isActive, useRunsStore } from '@/stores/runs'
import { useToasts } from '@/stores/toasts'

const router = useRouter()
const runs = useRunsStore()
const toasts = useToasts()
const flights = ref<FlightRecord[]>([])
const flightsLoaded = ref(false)

onMounted(async () => {
  try {
    await runs.refresh()
    flights.value = (await api.flights()).flights
  } catch (err) {
    toasts.error(err, 'Could not list runs')
  } finally {
    flightsLoaded.value = true
  }
})

const picker = ref<HTMLInputElement | null>(null)
const uploading = ref(false)

async function upload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploading.value = true
  try {
    const added = await api.uploadFlight(file)
    await router.push(`/flights/${added.name}`)
  } catch (err) {
    toasts.error(err, 'Could not add the flight record')
  } finally {
    uploading.value = false
  }
}

function flightTime(name: string): string {
  const m = /(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(name)
  return m ? formatTime(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z`) : '—'
}

function flightStem(name: string): string {
  return name.replace(/-\d{8}T\d{6}Z$/, '')
}
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>Runs</h1>
        <p>Fleets flown from the console, newest first. Open a scenario and press Fly to start one.</p>
      </div>
    </div>

    <section class="card">
      <table v-if="runs.runs.length" class="table">
        <thead>
          <tr>
            <th>Scenario</th>
            <th>Status</th>
            <th>Started</th>
            <th>Took</th>
            <th>Fleet</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in runs.runs" :key="r.id" class="clickable" @click="router.push(`/runs/${r.id}`)">
            <td>
              <div class="mono strong">{{ r.stem }}</div>
              <div class="faint small">{{ r.title }}</div>
            </td>
            <td>
              <span class="badge" :class="statusTone(r.status)">
                <span v-if="isActive(r.status)" class="dot pulse" />{{ statusLabel(r.status) }}
              </span>
            </td>
            <td class="muted">{{ formatTime(r.created) }}</td>
            <td class="muted mono">{{ formatDuration(secondsBetween(r.created, r.finished)) }}</td>
            <td>
              <span class="badge">{{ r.vehicles.length }} spacecraft</span>
              <span v-if="r.cameras.length" class="badge badge-teal"><Camera />{{ r.cameras.length }}</span>
            </td>
            <td class="small">
              <span v-if="r.flight?.run_status" :class="r.flight.run_status === 'ok' ? 'ok' : 'bad'">{{ r.flight.run_status }}</span>
              <span v-if="gradeLabel(r.flight?.grade)" class="badge" :class="gradeTone(r.flight?.grade?.passed)">
                grade {{ gradeLabel(r.flight?.grade) }}
              </span>
              <span v-else-if="r.error" class="bad">{{ r.error }}</span>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty"><PlaneTakeoff />No runs yet.</div>
    </section>

    <div class="section-head">
      <h2>Flight records</h2>
      <p class="muted">Every flight control has recorded, including runs started with <code>python -m control</code>.</p>
      <template v-if="session.can('instructor')">
        <input ref="picker" type="file" accept=".zip,application/zip" hidden aria-label="Flight record zip" @change="upload" />
        <button class="btn btn-sm" :disabled="uploading" title="Add a flight record downloaded from an orrery" @click="picker?.click()">
          <component :is="uploading ? LoaderCircle : Upload" :class="{ spin: uploading }" />Upload a record
        </button>
      </template>
    </div>
    <section class="card">
      <table v-if="flights.length" class="table">
        <thead>
          <tr>
            <th>Scenario</th>
            <th>Finished</th>
            <th>Run status</th>
            <th>Grade</th>
            <th>Stored frames</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in flights" :key="f.name" class="clickable" @click="router.push(`/flights/${f.name}`)">
            <td class="mono strong">{{ flightStem(f.name) }}</td>
            <td class="muted">{{ flightTime(f.name) }}</td>
            <td>
              <span v-if="f.flight?.run_status" class="badge" :class="f.flight.run_status === 'ok' ? 'badge-success' : 'badge-danger'">
                {{ f.flight.run_status }}
              </span>
              <span v-else class="faint">—</span>
            </td>
            <td>
              <span v-if="gradeLabel(f.flight?.grade)" class="badge" :class="gradeTone(f.flight?.grade?.passed)">
                {{ gradeLabel(f.flight?.grade) }}
              </span>
              <span v-else class="faint">—</span>
            </td>
            <td>
              <span v-for="(n, cam) in f.cameras" :key="cam" class="badge badge-teal"><Camera />cam {{ cam }}: {{ n }}</span>
              <span v-if="!Object.keys(f.cameras).length" class="faint">none</span>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty"><History />{{ flightsLoaded ? 'No flight records.' : 'Loading…' }}</div>
    </section>
  </div>
</template>

<style scoped>
.strong {
  font-weight: 500;
}
.small {
  font-size: 12px;
}
.ok {
  color: var(--success);
}
.bad {
  color: var(--danger);
}
td .badge + .badge {
  margin-left: 4px;
}
.section-head {
  margin: var(--space-6) 0 var(--space-3);
}
.section-head p {
  margin: var(--space-1) 0 0;
}
</style>
