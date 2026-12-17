import type { DelayOverride } from '@/api/types'

/** The delay overrides the instructor picks from; `light` restores the light time. */
export const DELAY_CHOICES = [
  'light',
  'off',
  'x2',
  'x5',
  'fixed-1',
  'fixed-2.5',
  'fixed-10',
  'fixed-60',
] as const
export type DelayChoice = (typeof DELAY_CHOICES)[number]

const LABELS: Record<DelayChoice, string> = {
  light: 'light time',
  off: 'no delay',
  x2: 'light time x 2',
  x5: 'light time x 5',
  'fixed-1': 'fixed 1 s',
  'fixed-2.5': 'fixed 2.5 s',
  'fixed-10': 'fixed 10 s',
  'fixed-60': 'fixed 60 s',
}

export function delayLabel(choice: DelayChoice): string {
  return LABELS[choice]
}

/** The override a choice sends. */
export function delayOverride(choice: DelayChoice): DelayOverride {
  if (choice === 'light') return {}
  if (choice === 'off') return { scale: 0 }
  if (choice.startsWith('x')) return { scale: Number(choice.slice(1)) }
  return { fixed_s: Number(choice.slice('fixed-'.length)) }
}

/** The choice an override came from; one the list does not hold reads as the light time. */
export function delayChoice(override: DelayOverride | undefined): DelayChoice {
  if (!override) return 'light'
  if (override.fixed_s !== undefined) {
    const named = `fixed-${override.fixed_s}` as DelayChoice
    return DELAY_CHOICES.includes(named) ? named : 'light'
  }
  const scale = override.scale ?? 1
  if (scale === 0) return 'off'
  const named = `x${scale}` as DelayChoice
  return DELAY_CHOICES.includes(named) ? named : 'light'
}

/** A one-way delay for display: milliseconds below a second, seconds above. */
export function formatDelay(seconds: number | undefined): string {
  if (seconds === undefined || !Number.isFinite(seconds)) return '—'
  return seconds < 1 ? `${(seconds * 1000).toFixed(1)} ms` : `${seconds.toFixed(3)} s`
}
