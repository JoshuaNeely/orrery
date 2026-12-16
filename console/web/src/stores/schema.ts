import { defineStore } from 'pinia'
import { shallowRef } from 'vue'
import { api } from '@/api/client'
import type { Registry } from '@/api/types'
import { SchemaModel } from '@/schema/model'

/** The scenario schema and parts registry, fetched once per session. */
export const useSchemaStore = defineStore('schema', () => {
  const model = shallowRef<SchemaModel | null>(null)
  const registry = shallowRef<Registry | null>(null)
  let loading: Promise<void> | null = null

  function load(): Promise<void> {
    if (model.value && registry.value) return Promise.resolve()
    loading ??= Promise.all([api.schema(), api.registry()])
      .then(([schema, parts]) => {
        model.value = new SchemaModel(schema)
        registry.value = parts
      })
      .finally(() => {
        loading = null
      })
    return loading
  }

  /** The flight-software apps a bskforge device type wakes, from the parts registry. */
  function appsFor(type: string): string[] {
    const parts = registry.value?.parts ?? []
    return [...new Set(parts.filter((p) => p.bskforge_types.includes(type)).flatMap((p) => p.fsw_apps))]
  }

  return { model, registry, load, appsFor }
})
