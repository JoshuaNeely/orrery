import type {
  EditOp,
  FirmwarePlan,
  FlightRecord,
  FrameIndex,
  TrackQuery,
  TrackWindow,
  Library,
  Registry,
  Report,
  RunOptions,
  RunRecord,
  ScenarioFile,
  ScenarioSummary,
  SystemFacts,
} from './types'
import type { JsonSchema } from '@/schema/model'

/** An API failure; `detail` is the server's explanation and `body` the full JSON reply. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    readonly body: unknown,
  ) {
    super(detail)
    this.name = 'ApiError'
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'The console server is not answering.', null)
  }
  if (response.status === 204) return undefined as T
  const text = await response.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!response.ok) {
    const detail = describe(data) ?? `${response.status} ${response.statusText}`
    throw new ApiError(response.status, detail, data)
  }
  return data as T
}

function describe(data: unknown): string | null {
  if (data && typeof data === 'object' && 'detail' in data) {
    const detail = (data as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      return detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d)))
        .join('; ')
    }
  }
  return typeof data === 'string' && data ? data : null
}

const enc = encodeURIComponent
const lastQuery = (last?: number) => (last === undefined ? '' : `?last=${last}`)

function trackQuery(query: TrackQuery): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) if (value !== undefined) params.set(key, String(value))
  const text = params.toString()
  return text ? `?${text}` : ''
}

function scenarioUrl(id: string): string {
  const [library, stem] = id.split('/')
  return `/api/scenarios/${enc(library)}/${enc(stem)}`
}

export const api = {
  schema: () => request<JsonSchema>('GET', '/api/schema'),
  registry: () => request<Registry>('GET', '/api/registry'),

  scenarios: () =>
    request<{ libraries: Library[]; scenarios: ScenarioSummary[] }>('GET', '/api/scenarios'),
  scenario: (id: string) => request<ScenarioFile>('GET', scenarioUrl(id)),
  saveScenario: (id: string, text: string, etag: string) =>
    request<{ id: string; etag: string }>('PUT', scenarioUrl(id), { text, etag }),
  createScenario: (body: { library?: string; stem: string; text?: string; source?: string }) =>
    request<{ id: string; etag: string }>('POST', '/api/scenarios', body),
  deleteScenario: (id: string, etag?: string) =>
    request<void>('DELETE', scenarioUrl(id) + (etag ? `?etag=${enc(etag)}` : '')),

  validate: (text: string, stem: string) => request<Report>('POST', '/api/validate', { text, stem }),
  edit: (text: string, stem: string, ops: EditOp[]) =>
    request<{ text: string; report: Report }>('POST', '/api/edit', { text, stem, ops }),
  firmwarePlan: (text: string, stem: string) =>
    request<FirmwarePlan>('POST', '/api/firmware/plan', { text, stem }),

  runs: () => request<{ runs: RunRecord[] }>('GET', '/api/runs'),
  run: (id: string) => request<RunRecord>('GET', `/api/runs/${enc(id)}`),
  startRun: (
    body: { scenario_id: string; etag?: string; run_until_stopped?: boolean } & Partial<RunOptions>,
  ) => request<RunRecord>('POST', '/api/runs', body),
  stopRun: (id: string) => request<RunRecord>('POST', `/api/runs/${enc(id)}/stop`),
  deleteRun: (id: string) => request<void>('DELETE', `/api/runs/${enc(id)}`),
  runScenario: (id: string) => request<{ text: string }>('GET', `/api/runs/${enc(id)}/scenario`),
  /** Each camera's frame count and frames; `last` keeps only the newest frames. */
  runFrames: (id: string, last?: number) =>
    request<FrameIndex>('GET', `/api/runs/${enc(id)}/frames${lastQuery(last)}`),
  runFrameUrl: (id: string, name: string) => `/api/runs/${enc(id)}/frames/${name}`,

  /** A window of a run's flight track, thinned to `max_samples`. */
  runTrack: (id: string, query: TrackQuery = {}) =>
    request<TrackWindow>('GET', `/api/runs/${enc(id)}/track${trackQuery(query)}`),
  runTrackEventsUrl: (id: string, after: number | null) =>
    `/api/runs/${enc(id)}/track/events${after === null ? '' : `?after=${after}`}`,

  flights: () => request<{ flights: FlightRecord[] }>('GET', '/api/flights'),
  flightTrack: (name: string, query: TrackQuery = {}) =>
    request<TrackWindow>('GET', `/api/flights/${enc(name)}/track${trackQuery(query)}`),
  flightFrames: (name: string, last?: number) =>
    request<FrameIndex>('GET', `/api/flights/${enc(name)}/frames${lastQuery(last)}`),
  flightFrameUrl: (name: string, frame: string) => `/api/flights/${enc(name)}/frames/${frame}`,
  flightLog: (name: string) => request<{ text: string }>('GET', `/api/flights/${enc(name)}/log`),

  system: () => request<SystemFacts>('GET', '/api/system'),
  reset: () => request<{ exit_code: number; output: string }>('POST', '/api/system/reset'),
}
