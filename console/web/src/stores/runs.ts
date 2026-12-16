import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { RunRecord, RunStatus } from '@/api/types'

export const TERMINAL: RunStatus[] = ['succeeded', 'failed', 'stopped', 'interrupted']

export function isActive(status: RunStatus): boolean {
  return !TERMINAL.includes(status)
}

/** Every run's record, kept current by the server's update stream. */
export const useRunsStore = defineStore('runs', () => {
  const runs = ref<RunRecord[]>([])
  const loaded = ref(false)
  let source: EventSource | null = null

  const active = computed(() => runs.value.find((r) => isActive(r.status)) ?? null)

  function upsert(record: RunRecord): void {
    const index = runs.value.findIndex((r) => r.id === record.id)
    if (index >= 0) runs.value.splice(index, 1, record)
    else runs.value.unshift(record)
    runs.value.sort((a, b) => (a.id < b.id ? 1 : -1))
  }

  async function refresh(): Promise<void> {
    runs.value = (await api.runs()).runs
    loaded.value = true
  }

  function follow(): void {
    if (source) return
    source = new EventSource('/api/events')
    source.addEventListener('run', (e) => upsert(JSON.parse((e as MessageEvent<string>).data)))
    source.addEventListener('deleted', (e) => {
      const { id } = JSON.parse((e as MessageEvent<string>).data) as { id: string }
      runs.value = runs.value.filter((r) => r.id !== id)
    })
    // Reconnecting refetches every record, covering changes missed while disconnected.
    source.onopen = () => void refresh().catch(() => undefined)
  }

  return { runs, loaded, active, upsert, refresh, follow }
})
