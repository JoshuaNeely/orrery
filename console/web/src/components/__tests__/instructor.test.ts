import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { RunComponents, RunRecord, TimelineEvent } from '@/api/types'
import EventTimeline from '@/components/run/EventTimeline.vue'
import InstructorPanel from '@/components/run/InstructorPanel.vue'
import { activeFaults, describeScheduled, faultCommand, parseValue } from '@/components/run/instructor'

const RUN = {
  id: '20261217T000000Z-abcdef',
  scenario_id: 'examples/chief',
  stem: 'chief',
  title: null,
  created: '2026-12-17T00:00:00Z',
  status: 'flying',
  options: { duration: 600, pace: 1 },
  vehicles: ['chief'],
  cameras: [],
  firmware: null,
  phases: { flying: '2026-12-17T00:00:10Z' },
  finished: null,
  exit_code: null,
  flight_dir: null,
  flight: null,
  error: null,
} as RunRecord

const COMPONENTS: RunComponents = {
  vehicles: {
    chief: [
      { name: 'rw1', kind: 'wheel', faults: [{ fault: 'fail', unit: null, help: 'no torque' }] },
      {
        name: 'imu',
        kind: 'imu',
        faults: [
          { fault: 'bias', unit: 'rad/s', help: 'adds a rate bias' },
          { fault: 'dropout', unit: null, help: 'repeats the last reading' },
        ],
      },
    ],
  },
  apps: { chief: ['bsk_link', 'fcs', 'sc'] },
}

function applied(kind: string, args: Record<string, unknown>, result: Record<string, unknown> = {}): TimelineEvent {
  return { kind, source: 'instructor', args: { kind, ...args }, result, tick: 1, sim_time_s: 0 }
}

describe('instructor helpers', () => {
  it('keeps faults active until a clear names them', () => {
    const events = [
      applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' }),
      applied('fault', { vehicle: 'chief', component: 'imu', fault: 'bias' }),
      applied('clear', { vehicle: 'chief', component: 'imu' }, { cleared: ['bias'] }),
    ]
    expect(activeFaults(events)).toEqual({ chief: { rw1: ['fail'] } })
  })

  it('reads one number or three, and refuses anything else', () => {
    expect(parseValue('0.02')).toBe(0.02)
    expect(parseValue('1e-4, 0 0')).toEqual([1e-4, 0, 0])
    expect(parseValue('1 2')).toBeNull()
    expect(parseValue('fast')).toBeNull()
  })

  it('sends a value and an app only when given', () => {
    expect(faultCommand('chief', 'rw1', 'fail', null, null)).toEqual({
      kind: 'fault',
      vehicle: 'chief',
      component: 'rw1',
      fault: 'fail',
    })
    expect(faultCommand('chief', 'fsw', 'app_kill', null, 'sc').app).toBe('sc')
  })

  it('describes a conditional event by its condition', () => {
    const text = describeScheduled({
      index: 0,
      fired: false,
      when: { vehicle: 'chief', field: 'rate_dps', op: '<', value: 0.5 },
      action: { kind: 'note', text: 'settled' },
    })
    expect(text).toBe('when chief rate_dps < 0.5: note text settled')
  })
})

describe('InstructorPanel', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('injects the chosen fault with its value and lists it as active', async () => {
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 42, sim_time_s: 41 })
    const events = [applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' })]
    const panel = mount(InstructorPanel, { props: { run: RUN, components: COMPONENTS, events } })
    await panel.find('select[aria-label="Component"]').setValue('imu')
    await panel.find('input[aria-label="Fault value"]').setValue('1e-4 0 0')
    await panel.find('button.btn-danger').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenCalledWith(RUN.id, {
      kind: 'fault',
      vehicle: 'chief',
      component: 'imu',
      fault: 'bias',
      value: [1e-4, 0, 0],
    })
    expect(panel.find('.chip').text()).toContain('rw1 fail')
    expect(panel.emitted('applied')).toHaveLength(1)
  })

  it('clears an active fault by name', async () => {
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 50, sim_time_s: 49 })
    const events = [applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' })]
    const panel = mount(InstructorPanel, { props: { run: RUN, components: COMPONENTS, events } })
    await panel.find('button[aria-label="Clear rw1 fail"]').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenCalledWith(RUN.id, { kind: 'clear', vehicle: 'chief', component: 'rw1', fault: 'fail' })
  })
})

describe('EventTimeline', () => {
  it('lists applied commands with their tick and source, then pending events', () => {
    const view = mount(EventTimeline, {
      props: {
        timeline: {
          events: [{ ...applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' }), tick: 61 }],
          scheduled: [
            { index: 0, fired: true, at: 60, action: { kind: 'fault' } },
            { index: 1, fired: false, at: 120, action: { kind: 'clear', vehicle: 'chief', component: 'rw1' } },
          ],
        },
      },
    })
    const rows = view.findAll('li')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('tick 61')
    expect(rows[0].text()).toContain('chief rw1 fail')
    expect(rows[1].text()).toContain('at 120 s: clear')
  })
})
