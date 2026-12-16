import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { api, ApiError } from '@/api/client'
import type { Diagnostic, DocPath, EditOp, FirmwarePlan, Report, ScenarioDoc } from '@/api/types'

const VALIDATE_DELAY_MS = 350
const PLAN_DELAY_MS = 1200
const HISTORY_LIMIT = 100

export function pathKey(path: DocPath): string {
  return JSON.stringify(path)
}

/**
 * The open scenario. The text is the single source of truth: the TOML view edits it
 * directly, the block view sends structured edits that the server applies to it.
 */
export const useEditorStore = defineStore('editor', () => {
  const id = ref<string | null>(null)
  const stem = ref('')
  const writable = ref(false)
  const text = ref('')
  const savedText = ref('')
  const etag = ref('')
  const loading = ref(false)
  const loadError = ref<string | null>(null)
  const saving = ref(false)
  const conflict = ref(false)

  const report = shallowRef<Report | null>(null)
  const lastDoc = shallowRef<ScenarioDoc | null>(null)
  const validating = ref(false)
  const editing = ref(0)

  const plan = shallowRef<FirmwarePlan | null>(null)
  const planText = ref<string | null>(null)
  const planStale = computed(() => plan.value !== null && planText.value !== text.value)
  const planning = ref(false)
  const planError = ref<string | null>(null)

  const selected = ref<DocPath>([])
  const past = ref<string[]>([])
  const future = ref<string[]>([])

  let version = 0
  let validateTimer: number | undefined
  let planTimer: number | undefined
  let queue: Promise<void> = Promise.resolve()

  const dirty = computed(() => text.value !== savedText.value)
  const doc = computed(() => report.value?.doc ?? lastDoc.value)
  const syntaxError = computed(
    () => report.value?.diagnostics.find((d) => d.source === 'toml') ?? null,
  )
  const errors = computed(() => report.value?.diagnostics.filter((d) => d.severity === 'error') ?? [])
  const warnings = computed(
    () => report.value?.diagnostics.filter((d) => d.severity === 'warning') ?? [],
  )
  const busy = computed(() => validating.value || editing.value > 0)

  /** Diagnostics keyed by document path, with each ancestor path counting its descendants. */
  const issuesByPath = computed(() => {
    const exact = new Map<string, Diagnostic[]>()
    const within = new Map<string, number>()
    for (const d of report.value?.diagnostics ?? []) {
      if (!d.path) continue
      const key = pathKey(d.path)
      exact.set(key, [...(exact.get(key) ?? []), d])
      for (let depth = 0; depth <= d.path.length; depth++) {
        const ancestor = pathKey(d.path.slice(0, depth))
        within.set(ancestor, (within.get(ancestor) ?? 0) + 1)
      }
    }
    return { exact, within }
  })

  const lineOf = computed(() => {
    const map = new Map<string, number>()
    for (const { path, line } of report.value?.lines ?? []) map.set(pathKey(path), line)
    return map
  })

  function setReport(next: Report): void {
    report.value = next
    if (next.doc) lastDoc.value = next.doc
    if (next.ok) schedulePlan()
  }

  async function load(scenarioId: string): Promise<void> {
    window.clearTimeout(validateTimer)
    window.clearTimeout(planTimer)
    version++
    id.value = scenarioId
    loading.value = true
    loadError.value = null
    report.value = null
    lastDoc.value = null
    plan.value = null
    selected.value = []
    past.value = []
    future.value = []
    conflict.value = false
    try {
      const file = await api.scenario(scenarioId)
      stem.value = file.stem
      writable.value = file.writable
      text.value = file.text
      savedText.value = file.text
      etag.value = file.etag
      await validateNow()
    } catch (err) {
      loadError.value = err instanceof Error ? err.message : String(err)
    } finally {
      loading.value = false
    }
  }

  async function validateNow(): Promise<void> {
    window.clearTimeout(validateTimer)
    const mine = ++version
    const snapshot = text.value
    validating.value = true
    try {
      const next = await api.validate(snapshot, stem.value)
      if (mine === version) setReport(next)
    } finally {
      if (mine === version) validating.value = false
    }
  }

  /** Replace the text from the TOML view; validation follows after a pause in typing. */
  function setText(next: string): void {
    if (next === text.value) return
    text.value = next
    version++
    validating.value = true
    window.clearTimeout(validateTimer)
    validateTimer = window.setTimeout(() => void validateNow().catch(() => undefined), VALIDATE_DELAY_MS)
  }

  /** Apply structured edits in order; edits queue so each sees the previous result. */
  function applyOps(ops: EditOp[]): Promise<void> {
    if (ops.length === 0) return Promise.resolve()
    editing.value++
    const run = async () => {
      try {
        for (let attempt = 0; attempt < 2; attempt++) {
          const before = text.value
          const result = await api.edit(before, stem.value, ops)
          if (text.value !== before) continue
          if (result.text !== before) {
            past.value = [...past.value.slice(-HISTORY_LIMIT + 1), before]
            future.value = []
          }
          version++
          text.value = result.text
          validating.value = false
          setReport(result.report)
          return
        }
        throw new Error('the text changed while the edit was applied: try again')
      } finally {
        editing.value--
      }
    }
    const next = queue.then(run, run)
    queue = next.catch(() => undefined)
    return next
  }

  function undo(): void {
    const previous = past.value.at(-1)
    if (previous === undefined) return
    past.value = past.value.slice(0, -1)
    future.value = [text.value, ...future.value]
    setText(previous)
  }

  function redo(): void {
    const next = future.value[0]
    if (next === undefined) return
    future.value = future.value.slice(1)
    past.value = [...past.value, text.value]
    setText(next)
  }

  async function save(force = false): Promise<boolean> {
    if (!id.value || !writable.value) return false
    saving.value = true
    try {
      let tag = etag.value
      if (force) tag = (await api.scenario(id.value)).etag
      const snapshot = text.value
      const result = await api.saveScenario(id.value, snapshot, tag)
      etag.value = result.etag
      savedText.value = snapshot
      conflict.value = false
      return true
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        conflict.value = true
        return false
      }
      throw err
    } finally {
      saving.value = false
    }
  }

  async function reloadFromDisk(): Promise<void> {
    if (id.value) await load(id.value)
  }

  function schedulePlan(): void {
    window.clearTimeout(planTimer)
    planTimer = window.setTimeout(() => void refreshPlan(), PLAN_DELAY_MS)
  }

  async function refreshPlan(): Promise<void> {
    window.clearTimeout(planTimer)
    if (syntaxError.value) return
    const snapshot = text.value
    planning.value = true
    try {
      const next = await api.firmwarePlan(snapshot, stem.value)
      if (snapshot === text.value) {
        plan.value = next
        planText.value = snapshot
        planError.value = null
      }
    } catch (err) {
      planError.value = err instanceof Error ? err.message : String(err)
    } finally {
      planning.value = false
    }
  }

  function select(path: DocPath): void {
    selected.value = path
  }

  return {
    id,
    stem,
    writable,
    text,
    savedText,
    etag,
    loading,
    loadError,
    saving,
    conflict,
    report,
    validating,
    plan,
    planStale,
    planning,
    planError,
    selected,
    past,
    future,
    dirty,
    doc,
    syntaxError,
    errors,
    warnings,
    busy,
    issuesByPath,
    lineOf,
    load,
    validateNow,
    setText,
    applyOps,
    undo,
    redo,
    save,
    reloadFromDisk,
    refreshPlan,
    select,
  }
})
