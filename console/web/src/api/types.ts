/** Wire types of the console API (`console/api.py`). */

export type PathPart = string | number
export type DocPath = PathPart[]

export interface Library {
  key: string
  title: string
  writable: boolean
  root: string
}

export interface CameraRef {
  camera_id: number
  parent: string | null
}

export interface ScenarioSummary {
  id: string
  library: string
  stem: string
  writable: boolean
  modified: number
  bytes: number
  etag: string
  title?: string | null
  duration?: number | null
  spacecraft?: string[]
  cameras?: CameraRef[]
  ground_stations?: number
  parse_error?: string
}

export interface ScenarioFile {
  id: string
  library: string
  stem: string
  text: string
  etag: string
  writable: boolean
}

export interface Diagnostic {
  severity: 'error' | 'warning'
  source: 'toml' | 'schema' | 'orrery'
  message: string
  path: DocPath | null
  line: number | null
  column: number | null
}

export type ScenarioDoc = Record<string, unknown>

export interface Report {
  ok: boolean
  diagnostics: Diagnostic[]
  doc: ScenarioDoc | null
  lines: { path: DocPath; line: number }[]
}

export interface EditOp {
  op: 'set' | 'remove' | 'append' | 'move'
  path: DocPath
  value?: unknown
  to?: number
}

export interface VehiclePlan {
  vehicle: string
  status: 'current' | 'cached' | 'rebuild' | 'build' | 'blocked'
  apps: string[]
  predicted: string | null
  stamped: string | null
  reasons: string[]
  apps_added: string[]
  apps_removed: string[]
}

export interface FirmwarePlan {
  vehicles: VehiclePlan[]
  cfs_pin: string | null
  core_fetched: boolean
  needs_build: boolean
  notes: string[]
}

export type RunStatus =
  | 'preparing'
  | 'building'
  | 'booting'
  | 'flying'
  | 'collecting'
  | 'finishing'
  | 'succeeded'
  | 'failed'
  | 'stopped'
  | 'interrupted'

export interface RunOptions {
  duration: number | null
  gpu: '' | 'dri' | 'nvidia'
  /** Simulated seconds per wall second; null runs as fast as the host allows. */
  pace?: number | null
}

export interface FlightSummary {
  verdict?: string
  healthy?: boolean | null
  exit_code?: number | null
  finished_utc?: string
  declared_duration?: string
  [key: string]: unknown
}

export interface RunRecord {
  id: string
  scenario_id: string
  stem: string
  title: string | null
  created: string
  status: RunStatus
  options: RunOptions
  vehicles: string[]
  cameras: CameraRef[]
  firmware: FirmwarePlan | null
  phases: Partial<Record<RunStatus, string>>
  finished: string | null
  exit_code: number | null
  flight_dir: string | null
  flight: FlightSummary | null
  error: string | null
}

export interface Frame {
  camera: string
  name: string
  sim_time: number | null
}

export interface FrameIndex {
  cameras: Record<string, { count: number; frames: Frame[] }>
}

export interface FlightRecord {
  name: string
  flight: FlightSummary | null
  cameras: Record<string, number>
}

export interface SystemFacts {
  backend: string
  docker?: { ok: boolean; detail: string }
  images?: { image: string; role: string; present: boolean; created: string | null }[]
  containers?: { name: string; status: string }[]
  active_run: RunRecord | null
  cfs_core_fetched: boolean
  paths: { repo: string; state: string; library: string }
}

export interface RegistryPart {
  name: string
  display: string
  bskforge_types: string[]
  fsw_apps: string[]
}

export interface Registry {
  parts: RegistryPart[]
  apps: { name: string; baseline: boolean; requires: string[] }[]
}

export interface LogLine {
  seq: number
  source: string
  line: string
}
