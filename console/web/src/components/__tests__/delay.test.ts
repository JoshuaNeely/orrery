import { describe, expect, it } from 'vitest'
import {
  DELAY_CHOICES,
  delayChoice,
  delayOverride,
  formatDelay,
} from '@/components/run/delay'

describe('delay overrides', () => {
  it('sends a scale, a fixed delay, or nothing for the light time', () => {
    expect(delayOverride('light')).toEqual({})
    expect(delayOverride('off')).toEqual({ scale: 0 })
    expect(delayOverride('x5')).toEqual({ scale: 5 })
    expect(delayOverride('fixed-2.5')).toEqual({ fixed_s: 2.5 })
  })

  it('reads every choice back from the override it sends', () => {
    for (const choice of DELAY_CHOICES) {
      expect(delayChoice(delayOverride(choice))).toBe(choice)
    }
    expect(delayChoice(undefined)).toBe('light')
    expect(delayChoice({ fixed_s: 7 })).toBe('light')
  })

  it('shows milliseconds below a second and seconds above', () => {
    expect(formatDelay(0.0234)).toBe('23.4 ms')
    expect(formatDelay(1.2817)).toBe('1.282 s')
    expect(formatDelay(undefined)).toBe('—')
  })
})
