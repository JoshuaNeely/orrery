import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { FlightGrade, ObjectiveResult } from '@/api/types'
import GradePanel from '@/components/run/GradePanel.vue'
import { flightName, formatDecided, formatMeasured, gradeLabel, objectiveTone } from '@/components/run/grade'

const RECOVER: ObjectiveResult = {
  id: 'recover',
  description: 'Body rate back under 0.01 deg/s within 40 s of the wheel returning',
  kind: 'recover',
  vehicle: 'chief',
  required: false,
  weight: 2,
  status: 'met',
  measured: 12.000001,
  unit: 's',
  target: '< 0.01 deg/s within 40 s of wheel-back',
  decided_s: 192,
  evidence: ['wheel-back fired at t=180 s: 0.09 deg/s'],
}
const SAFE: ObjectiveResult = {
  ...RECOVER,
  id: 'no-safe-mode',
  description: 'FCS never trips to safe mode',
  kind: 'safe_mode',
  required: true,
  weight: 1,
  status: 'missed',
  measured: 1,
  unit: '',
  target: '<= 0',
  decided_s: 75,
  evidence: ['1 safe-mode entries'],
}
const GRADE: FlightGrade = { objectives: [RECOVER, SAFE], met: 1, total: 2, score: 66.7, passed: false }

describe('grade helpers', () => {
  it('labels a grade summary and leaves an ungraded flight blank', () => {
    expect(gradeLabel({ met: 6, total: 7, score: 90, passed: false })).toBe('FAILED 6/7')
    expect(gradeLabel({ met: 7, total: 7, score: 100, passed: true })).toBe('PASSED 7/7')
    expect(gradeLabel({ met: 0, total: 0, score: null, passed: null })).toBe('')
    expect(gradeLabel(undefined)).toBe('')
  })

  it('formats measured values with their unit and the decision time', () => {
    expect(formatMeasured(RECOVER)).toBe('12.00 s')
    expect(formatMeasured(SAFE)).toBe('1')
    expect(formatMeasured({ ...SAFE, measured: null })).toBe('—')
    expect(formatDecided(RECOVER)).toBe('t=192.0 s')
    expect(formatDecided({ ...RECOVER, decided_s: null })).toBe('')
  })

  it('tones met, missed and no-data objectives apart', () => {
    expect(objectiveTone('met')).toBe('badge-success')
    expect(objectiveTone('missed')).toBe('badge-danger')
    expect(objectiveTone('no data')).toBe('badge-warning')
  })

  it('names the flight record a run points at', () => {
    expect(flightName('/var/lib/orrery/control/flights/lesson-20261217T094243Z')).toBe('lesson-20261217T094243Z')
    expect(flightName(null)).toBeNull()
  })
})

describe('GradePanel', () => {
  it('lists every objective with its status, measured value and target', async () => {
    const spy = vi.spyOn(api, 'flightGrade').mockResolvedValue(GRADE)
    const wrapper = mount(GradePanel, { props: { flight: 'lesson-20261217T094243Z' } })
    await flushPromises()
    expect(spy).toHaveBeenCalledWith('lesson-20261217T094243Z')
    expect(wrapper.get('[data-test="grade-outcome"]').text()).toBe('failed')
    const recover = wrapper.get('[data-test="objective-recover"]').text()
    expect(recover).toContain('met')
    expect(recover).toContain('12.00 s')
    expect(recover).toContain('t=192.0 s')
    const safe = wrapper.get('[data-test="objective-no-safe-mode"]').text()
    expect(safe).toContain('missed')
    expect(safe).toContain('required')
    expect(safe).toContain('<= 0')
    spy.mockRestore()
  })

  it('says so when the scenario has no objectives', async () => {
    const spy = vi
      .spyOn(api, 'flightGrade')
      .mockResolvedValue({ objectives: [], met: 0, total: 0, score: null, passed: null })
    const wrapper = mount(GradePanel, { props: { flight: 'chief-20261217T000000Z' } })
    await flushPromises()
    expect(wrapper.text()).toContain('declares no')
    spy.mockRestore()
  })
})
