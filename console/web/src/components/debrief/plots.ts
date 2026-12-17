// The debrief plots' panels: which quantities a flight sampled, as [t, value] pairs with limits.
import type { DebriefLimit, DebriefSeries } from '@/api/types'

export interface PanelLine {
  name: string
  data: [number, number | null][]
}

export interface Panel {
  key: string
  title: string
  lines: PanelLine[]
  limits: { value: number; zone: 'yellow' | 'red' }[]
  /** Shaded time spans, labelled, such as wheel unloading. */
  bands?: { from: number; to: number; label: string }[]
}

const pairs = (t: number[], values: (number | null)[]): [number, number | null][] =>
  t.map((time, i) => [time, values[i] ?? null])

const sampled = (values: (number | null)[]) => values.some((v) => v !== null && v !== undefined)

/** Limit lines from registry bounds; `scale` converts to the plotted unit; open bounds are left out. */
function limitLines(limit: DebriefLimit | undefined, scale = 1, upperOnly = false): Panel['limits'] {
  if (!limit) return []
  const [redLow, yellowLow, yellowHigh, redHigh] = limit.bounds.map((b) => b * scale)
  const lines: Panel['limits'] = [
    { value: yellowHigh, zone: 'yellow' },
    { value: redHigh, zone: 'red' },
  ]
  if (!upperOnly) lines.push({ value: yellowLow, zone: 'yellow' }, { value: redLow, zone: 'red' })
  // Bounds past the physical range (battery above 100 %) mean "no limit there".
  return lines.filter((l) => !(scale === 100 && (l.value > 100 || l.value < 0)))
}

export function plotPanels(series: DebriefSeries, limits: Record<string, DebriefLimit>): Panel[] {
  const out: Panel[] = []
  const { t } = series
  if (sampled(series.attitude_error_deg)) {
    out.push({
      key: 'attitude',
      title: 'Att. error (deg)',
      lines: [{ name: `attitude error vs ${series.attitude_reference}`, data: pairs(t, series.attitude_error_deg) }],
      limits: [],
    })
  }
  if (sampled(series.rate_dps)) {
    out.push({ key: 'rate', title: 'Rate (deg/s)', lines: [{ name: 'body rate', data: pairs(t, series.rate_dps) }], limits: [] })
  }
  const wheels = series.wheels_rads
  const count = wheels ? Math.max(0, ...wheels.map((w) => w?.length ?? 0)) : 0
  if (count) {
    out.push({
      key: 'wheels',
      title: 'Wheels (rad/s)',
      lines: Array.from({ length: count }, (_, k) => ({
        name: `wheel ${k + 1}`,
        data: t.map((time, i): [number, number | null] => [time, wheels![i]?.[k] ?? null]),
      })),
      limits: limitLines(limits.wheel_rads),
    })
  } else if (sampled(series.wheel_rads)) {
    out.push({
      key: 'wheels',
      title: 'Fastest wheel (rad/s)',
      lines: [{ name: 'fastest wheel', data: pairs(t, series.wheel_rads) }],
      limits: limitLines(limits.wheel_rads, 1, true),
    })
  }
  if (series.momentum_nms && sampled(series.momentum_nms)) {
    out.push({
      key: 'momentum',
      title: 'Momentum (N m s)',
      lines: [{ name: 'wheel momentum', data: pairs(t, series.momentum_nms) }],
      limits: [],
      bands: (series.unload_spans ?? []).map(([from, to]) => ({ from, to, label: 'unloading' })),
    })
  }
  if (sampled(series.battery_percent)) {
    out.push({
      key: 'battery',
      title: 'Battery (%)',
      lines: [{ name: 'battery', data: pairs(t, series.battery_percent) }],
      limits: limitLines(limits.battery, 100),
    })
  }
  for (const [name, set] of Object.entries(series.modules ?? {})) {
    const items = Object.entries(set.items).filter(([, values]) => sampled(values))
    if (!items.length) continue
    const units = [...new Set(items.map(([item]) => set.units[item]).filter(Boolean))]
    const fields = [...new Set(items.map(([item]) => item.replace(/\[\d+\]$/, '')))]
    const lines = fields.flatMap((field) => limitLines(limits[`module:${name}.${field}`]))
    out.push({
      key: `module:${name}`,
      title: units.length ? `${name} (${units.join(', ')})` : name,
      lines: items.map(([item, values]) => ({ name: item, data: pairs(t, values) })),
      limits: lines.filter((l, i) => lines.findIndex((m) => m.value === l.value) === i),
    })
  }
  return out
}
