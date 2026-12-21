// A run's predictions and plans (`docs/forward-prediction.md`): the list, the one shown, the
// plan being written, and the actions on them. The Plans panel and the views share one.
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { Maneuver, ManeuverMethod, Prediction } from '@/api/types'
import { compare, outlook, parseRunTime } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'

export const HORIZONS = [
  { value: 5400, label: '90 min' },
  { value: 3 * 3600, label: '3 h' },
  { value: 6 * 3600, label: '6 h' },
  { value: 24 * 3600, label: '24 h' },
]
export const METHODS: { value: ManeuverMethod; label: string }[] = [
  { value: 'impulse', label: 'Impulse' },
  { value: 'thrusters', label: 'Thrusters at attitude' },
  { value: 'point', label: 'Point, then burn' },
]
export const FRAMES = [
  { value: 'ric', label: 'RIC' },
  { value: 'inertial', label: 'Inertial' },
]
/** Milliseconds between looks at a prediction being flown. */
const POLL_MS = 2000
/** The most maneuvers one plan may hold (`sim/maneuvers.py`). */
export const MAX_MANEUVERS = 20

/** A maneuver row in the plan editor: its run time as typed, its Δv as three fields. */
export interface DraftManeuver {
  spacecraft: string
  at: string
  dv: [number, number, number]
  frame: 'ric' | 'inertial'
  method: ManeuverMethod
}

/**
 * The predictions of the run `runId` names, with `craft` its spacecraft and `chosen` the one
 * a new maneuver starts on.
 */
export function usePredictions(runId: () => string | undefined, craft: () => string[], chosen: () => number) {
  const predictions = ref<Prediction[]>([])
  const shownId = ref<string | null>(null)
  /** Whether the views show the shown prediction in place of the live run. */
  const stepping = ref(false)
  const horizon = ref(HORIZONS[0].value)
  const busy = ref(false)
  const error = ref<string | null>(null)
  /** The plan being written, and the prediction whose snapshot it starts from. */
  const draft = ref<DraftManeuver[] | null>(null)
  const draftFrom = ref<string | null>(null)
  let poll = 0

  const byId = (id: string | null | undefined) => predictions.value.find((p) => p.id === id) ?? null
  const shown = computed(() => byId(shownId.value))
  /** The prediction the views show in place of the live run, once it is done. */
  const viewedId = computed(() => (stepping.value && runId() && shown.value?.state === 'done' ? shownId.value : null))
  const choices = computed(() => [
    { value: '', label: 'None' },
    ...predictions.value.map((p) => ({
      value: p.id,
      label:
        `${p.id} ${p.plan.length ? `plan of ${p.base ?? 'snapshot'}` : 'coast'} from ${formatElapsed(p.from.t)}` +
        (p.state === 'done' ? '' : ` (${p.state})`),
    })),
  ])
  const choice = computed({
    get: () => shownId.value ?? '',
    set: (id: string) => {
      shownId.value = id || null
      if (!id) stepping.value = false
    },
  })
  const lines = computed(() => (shown.value?.summary ? outlook(shown.value.summary) : []))
  /** The coast the shown plan is compared with, once both are done. */
  const coastOfPlan = computed(() => {
    const base = byId(shown.value?.base)
    return shown.value?.plan.length && base?.summary ? base : null
  })
  const comparison = computed(() =>
    shown.value?.summary && coastOfPlan.value?.summary ? compare(shown.value.summary, coastOfPlan.value.summary) : [],
  )
  /** The prediction drawn dashed: the shown one over the live run, or the coast of a plan stepped through. */
  const overlay = computed(() => {
    const p = viewedId.value ? coastOfPlan.value : shown.value
    return p?.state === 'done' && p.summary ? p : null
  })

  async function refresh(): Promise<void> {
    const id = runId()
    if (!id) return
    try {
      predictions.value = (await api.predictions(id)).predictions
    } catch {
      /* the next look retries */
    }
    if (!predictions.value.some((p) => p.state === 'running')) {
      window.clearInterval(poll)
      poll = 0
    } else if (!poll) poll = window.setInterval(() => void refresh(), POLL_MS)
  }
  watch(
    runId,
    () => {
      predictions.value = []
      shownId.value = null
      stepping.value = false
      draft.value = null
      void refresh()
    },
    { immediate: true },
  )
  onBeforeUnmount(() => window.clearInterval(poll))

  async function launch(make: (id: string) => Promise<Prediction>): Promise<boolean> {
    const id = runId()
    if (!id) return false
    busy.value = true
    error.value = null
    try {
      const made = await make(id)
      predictions.value = [...predictions.value.filter((p) => p.id !== made.id), made]
      shownId.value = made.id
      await refresh()
      return true
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
      return false
    } finally {
      busy.value = false
    }
  }

  /** Snapshot the run now and coast a copy `horizon` ahead. */
  function predictNow(): void {
    void launch((id) => api.predict(id, horizon.value))
  }

  /** The plans that go when the shown prediction is deleted. */
  const deletedWith = computed(() => predictions.value.filter((p) => p.base === shownId.value).map((p) => p.id))

  async function deleteShown(): Promise<void> {
    const id = runId()
    const p = shown.value
    if (!id || !p) return
    error.value = null
    try {
      const { deleted } = await api.deletePrediction(id, p.id)
      predictions.value = predictions.value.filter((q) => !deleted.includes(q.id))
      if (draftFrom.value && deleted.includes(draftFrom.value)) draft.value = null
      shownId.value = null
      stepping.value = false
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  function newManeuver(): DraftManeuver {
    const names = craft()
    const from = byId(draftFrom.value)?.from.t ?? 0
    return {
      spacecraft: names[chosen()] ?? names[0] ?? '',
      at: formatElapsed(Math.round(from + 600)),
      dv: [0, 0.1, 0],
      frame: 'ric',
      method: 'impulse',
    }
  }

  /** Open the editor from the shown prediction: its plan to change, or a first maneuver. */
  function startPlan(): void {
    const p = shown.value
    if (!p) return
    draftFrom.value = p.id
    draft.value = p.plan.length
      ? p.plan.map((m) => ({ spacecraft: m.spacecraft, at: formatElapsed(m.t), dv: [...m.dv_mps], frame: m.frame, method: m.method }))
      : [newManeuver()]
  }

  function addManeuver(): void {
    if (draft.value && draft.value.length < MAX_MANEUVERS) draft.value.push(newManeuver())
  }

  const draftError = computed(() => {
    for (const [i, m] of (draft.value ?? []).entries()) {
      if (parseRunTime(m.at) === null) return `Maneuver ${i + 1}: write its time as T+m:ss or h:mm:ss.`
      if (!m.dv.every(Number.isFinite) || m.dv.every((c) => c === 0)) return `Maneuver ${i + 1}: give it a Δv.`
    }
    return null
  })

  /** Fly the draft from its prediction's snapshot, over that prediction's horizon. */
  async function flyPlan(): Promise<void> {
    const from = byId(draftFrom.value)
    if (!from || !draft.value || draftError.value) return
    const maneuvers: Maneuver[] = draft.value.map((m) => ({
      spacecraft: m.spacecraft,
      t: parseRunTime(m.at)!,
      dv_mps: [...m.dv],
      frame: m.frame,
      method: m.method,
    }))
    const reach = from.summary?.horizon_s ?? horizon.value
    if (await launch((id) => api.predict(id, reach, { from: from.id, maneuvers }))) draft.value = null
  }

  return {
    predictions,
    shownId,
    shown,
    stepping,
    viewedId,
    choices,
    choice,
    lines,
    coastOfPlan,
    comparison,
    overlay,
    horizon,
    busy,
    error,
    predictNow,
    deletedWith,
    deleteShown,
    draft,
    draftFrom,
    startPlan,
    addManeuver,
    draftError,
    flyPlan,
  }
}

export type Predictions = ReturnType<typeof usePredictions>
