import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { MujocoEntry } from '@/api/types'

/** The MuJoCo model library's listing, shared by the Models page and every scene's `model` field. */
export const useMujocoStore = defineStore('mujoco', () => {
  const models = ref<MujocoEntry[]>([])
  const loaded = ref(false)
  const error = ref<string | null>(null)
  let loading: Promise<void> | null = null

  const byName = computed(() => new Map(models.value.map((m) => [m.name, m])))

  async function refresh(): Promise<void> {
    try {
      models.value = (await api.mujocoModels()).models
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      loaded.value = true
    }
  }

  /** Load the listing once; later callers share the first load. */
  function ensure(): Promise<void> {
    loading ??= refresh()
    return loading
  }

  async function upload(name: string, file: File): Promise<MujocoEntry> {
    const stored = await api.uploadMujoco(name, file)
    await refresh()
    return stored
  }

  async function remove(name: string): Promise<void> {
    await api.deleteMujoco(name)
    await refresh()
  }

  function find(name: string): MujocoEntry | undefined {
    return byName.value.get(name)
  }

  return { models, loaded, error, refresh, ensure, upload, remove, find }
})

/** The library name a scene's `model = "<name>.xml"` gives, or null for a path or other value. */
export function libraryName(model: unknown): string | null {
  if (typeof model !== 'string') return null
  return /^([a-z][a-z0-9_-]{0,47})\.xml$/.exec(model)?.[1] ?? null
}
