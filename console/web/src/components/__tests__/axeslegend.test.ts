import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import AxesLegend from '@/components/globe/AxesLegend.vue'
import { BODY_ARROWS, RIC_ARROWS, SUN_ARROW } from '@/globe/arrows'

const arrows = [...BODY_ARROWS, ...RIC_ARROWS, SUN_ARROW]

describe('AxesLegend', () => {
  it('hides one arrow from its own switch', async () => {
    const w = mount(AxesLegend, { props: { arrows, hidden: [], spacecraft: 'chief' } })
    await w.find('button[aria-label^="Y:"]').trigger('click')
    expect(w.emitted('update:hidden')?.[0]).toEqual([['body-y']])
  })

  it('shows a hidden arrow again', async () => {
    const w = mount(AxesLegend, { props: { arrows, hidden: ['sun', 'ric-c'], spacecraft: 'chief' } })
    await w.find('button[aria-label^="Sun:"]').trigger('click')
    expect(w.emitted('update:hidden')?.[0]).toEqual([['ric-c']])
  })

  it('turns a whole group off and on from its group switch', async () => {
    const w = mount(AxesLegend, { props: { arrows, hidden: [], spacecraft: 'chief' } })
    await w.find('button[aria-label="All RIC frame arrows"]').trigger('click')
    expect(w.emitted('update:hidden')?.[0]?.[0]).toEqual(['ric-r', 'ric-i', 'ric-c'])
    await w.setProps({ hidden: ['ric-r', 'ric-i', 'ric-c'] })
    await w.find('button[aria-label="All RIC frame arrows"]').trigger('click')
    expect(w.emitted('update:hidden')?.[1]?.[0]).toEqual([])
  })

  it('collapses to its header', async () => {
    const w = mount(AxesLegend, { props: { arrows, hidden: [], spacecraft: 'chief' } })
    await w.find('button[aria-label="Collapse the axes legend"]').trigger('click')
    expect(w.findAll('button[role="switch"]')).toHaveLength(0)
    expect(w.text()).toContain('chief')
  })

  it('asks for a selection when no spacecraft is selected', () => {
    const w = mount(AxesLegend, { props: { arrows, hidden: [], spacecraft: null } })
    expect(w.text()).toContain('Select a spacecraft')
  })
})
