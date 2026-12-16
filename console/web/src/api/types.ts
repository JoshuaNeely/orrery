/** Wire types of the console API (`console/api.py`). */
import type { TrackHeader, TrackSample } from '@/globe/track'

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
  status: 'current' | 'rebuild' | 'build' | 'blocked'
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

/** One spacecraft's firmware during a run, as control reports it. */
export type BuildState = 'waiting' | 'queued' | 'building' | 'built' | 'stored' | 'failed'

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
  builds?: Record<string, BuildState>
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
  /** Whether the record holds a flight track for the Visualize views. */
  track: boolean
}

export interface TrackQuery {
  since?: number
  until?: number
  max_samples?: number
}

/** A window of a flight track (sim/track.py), thinned evenly to the requested budget. */
export interface TrackWindow {
  header: TrackHeader | null
  samples: TrackSample[]
  stride: number
  total: number
  span: [number, number] | null
  live: boolean
}

export interface ServiceHealth {
  ok: boolean
  error?: string
  [fact: string]: unknown
}

export interface FlightSlot {
  slot: number
  vehicle: string | null
  stamp: string | null
  state: 'idle' | 'running' | 'restarting' | 'exited'
  boots: number
  apps: string[]
  contact: string | null
  computer: string
}

export interface SystemFacts {
  backend: string
  services: Record<string, ServiceHealth>
  flight_computers: { url: string; slots?: [number, number]; error?: string }[]
  slots: FlightSlot[]
  slot_count: number
  active_run: RunRecord | null
  paths: { state: string }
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
