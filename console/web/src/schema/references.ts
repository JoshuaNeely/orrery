import type { DocPath, ScenarioDoc } from '@/api/types'

type Named = Record<string, unknown>

function names(list: unknown, filter: (item: Named) => boolean = () => true): string[] {
  if (!Array.isArray(list)) return []
  return list
    .filter((item): item is Named => !!item && typeof item === 'object')
    .filter(filter)
    .map((item) => item.name)
    .filter((name): name is string => typeof name === 'string' && name.length > 0)
}

const SPACECRAFT_KEYS = new Set(['parent', 'target', 'transmitter', 'receiver', 'spacecraft'])

/**
 * The names a field may refer to, or null when the field is free text.
 * `owner` is the schema title of the object holding the field.
 */
export function referenceOptions(
  key: string,
  owner: string | undefined,
  path: DocPath,
  doc: ScenarioDoc | null,
): string[] | null {
  if (!doc) return null
  const spacecraft = names(doc.spacecraft)
  const stations = names(doc.ground_station)
  if (key === 'station' || key === 'ground_stations') return stations
  if (key === 'members' && owner === 'FormationConfig') return spacecraft
  if (key === 'members' && owner === 'CssConstellationConfig') {
    const vehicle = path[0] === 'spacecraft' ? (doc.spacecraft as Named[])[path[1] as number] : null
    return names(vehicle?.sensors, (s) => s.type === 'coarseSunSensor')
  }
  if (key === 'reads' && owner === 'TemperatureGaugeConfig') {
    const vehicle = path[0] === 'spacecraft' ? (doc.spacecraft as Named[])[path[1] as number] : null
    const thermal = vehicle?.thermal as Named | undefined
    return names(thermal?.nodes)
  }
  if (key === 'target' && owner === 'CelestialTwoBodyPointGuidance') return null
  if (SPACECRAFT_KEYS.has(key)) return spacecraft
  return null
}
