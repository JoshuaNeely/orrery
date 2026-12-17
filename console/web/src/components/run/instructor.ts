/** What the instructor panel and the event timeline derive from a run's applied commands. */
import type { InstructorCommand, ScheduledEvent, TimelineEvent } from '@/api/types'

/** Active faults per vehicle and component, from the faults and clears applied in order. */
export function activeFaults(events: TimelineEvent[]): Record<string, Record<string, string[]>> {
  const out: Record<string, Record<string, Set<string>>> = {}
  for (const event of events) {
    const vehicle = String(event.args.vehicle ?? '')
    const component = String(event.args.component ?? '')
    if (!vehicle || !component || component === 'fsw') continue
    const faults = ((out[vehicle] ??= {})[component] ??= new Set())
    if (event.kind === 'fault') faults.add(String(event.args.fault))
    else if (event.kind === 'clear') {
      const cleared = event.result.cleared
      for (const fault of Array.isArray(cleared) ? cleared : []) faults.delete(String(fault))
    }
  }
  const result: Record<string, Record<string, string[]>> = {}
  for (const [vehicle, components] of Object.entries(out)) {
    for (const [component, faults] of Object.entries(components)) {
      if (faults.size) (result[vehicle] ??= {})[component] = [...faults].sort()
    }
  }
  return result
}

/** Parse a fault value typed by the instructor: one number, or three separated by spaces or commas. */
export function parseValue(text: string): number | number[] | null {
  const parts = text
    .split(/[\s,]+/)
    .map((p) => p.trim())
    .filter(Boolean)
  if (parts.length !== 1 && parts.length !== 3) return null
  const values = parts.map(Number)
  if (values.some((v) => !Number.isFinite(v))) return null
  return values.length === 1 ? values[0] : values
}

/** The fault command the panel sends. */
export function faultCommand(
  vehicle: string,
  component: string,
  fault: string,
  value: number | number[] | null,
  app: string | null,
): InstructorCommand {
  const command: InstructorCommand = { kind: 'fault', vehicle, component, fault }
  if (value !== null) command.value = value
  if (app) command.app = app
  return command
}

function words(args: Record<string, unknown>): string {
  return Object.entries(args)
    .filter(([key, value]) => key !== 'kind' && value !== '' && value !== undefined && value !== null)
    .map(([key, value]) => `${key} ${Array.isArray(value) ? value.join(' ') : String(value)}`)
    .join(' · ')
}

/** One line describing an applied command. */
export function describeEvent(event: TimelineEvent): string {
  const { vehicle, component, fault, text, mode } = event.args as Record<string, unknown>
  if (event.kind === 'note') return String(text ?? '')
  if (event.kind === 'link') return `${vehicle ?? 'all'} link ${mode}`
  if (event.kind === 'fault') {
    const value = event.args.value
    const app = event.args.app
    const size = value === undefined ? '' : ` ${Array.isArray(value) ? value.join(' ') : value}`
    return `${vehicle} ${component} ${fault}${size}${app ? ` ${app}` : ''}`
  }
  if (event.kind === 'clear') {
    const cleared = event.result.cleared
    const what = Array.isArray(cleared) && cleared.length ? cleared.join(', ') : 'nothing active'
    return `${vehicle} ${component} cleared: ${what}`
  }
  return words(event.args)
}

/** One line describing when a scheduled event fires and what it does. */
export function describeScheduled(entry: ScheduledEvent): string {
  const when =
    entry.at !== undefined
      ? `at ${entry.at} s`
      : entry.when
        ? `when ${entry.when.vehicle} ${entry.when.field} ${entry.when.op} ${entry.when.value}`
        : ''
  return `${when}: ${entry.action.kind} ${words(entry.action)}`
}
