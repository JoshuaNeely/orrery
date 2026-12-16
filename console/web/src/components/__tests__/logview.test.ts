import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import type { LogLine } from '@/api/types'
import LogView from '@/components/run/LogView.vue'

const lines: LogLine[] = [
  { seq: 1, source: 'build', line: 'sat01: queued firmware abc' },
  { seq: 2, source: 'build', line: 'sat02: building firmware def' },
  { seq: 3, source: 'world', line: 'world up' },
  { seq: 4, source: 'sat02', line: 'ES Startup: booted' },
]

const shownText = (w: ReturnType<typeof mount>) => w.findAll('.line .txt').map((n) => n.text())

describe('LogView', () => {
  it('lists every spacecraft as a source before any of them has logged', async () => {
    const w = mount(LogView, { props: { lines: [], vehicles: ['sat01', 'sat02', 'sat03'] } })
    await w.find('button.sources').trigger('click')
    const labels = w.findAll('.popover .label').map((n) => n.text())
    expect(labels).toEqual(expect.arrayContaining(['build', 'world', 'sat01', 'sat02', 'sat03']))
  })

  it('shows a spacecraft its own output and its build lines when only it is chosen', async () => {
    const w = mount(LogView, { props: { lines, vehicles: ['sat01', 'sat02'] } })
    await w.find('button.sources').trigger('click')
    const row = w.findAll('.popover .row').find((r) => r.find('.label').text() === 'sat02')!
    await row.find('button.only').trigger('click')
    expect(shownText(w)).toEqual(['sat02: building firmware def', 'ES Startup: booted'])
    expect(w.find('button.sources').text()).toContain('sat02')
  })

  it('keeps following once more lines arrive than it displays', async () => {
    const many = Array.from({ length: 10 }, (_, i) => ({ seq: i, source: 'world', line: `line ${i}` }))
    const w = mount(LogView, { props: { lines: many, max: 5 }, attachTo: document.body })
    const box = w.find('.lines').element as HTMLElement
    let height = 1000
    Object.defineProperty(box, 'scrollHeight', { get: () => height })
    await w.setProps({ lines: [...many, { seq: 10, source: 'world', line: 'line 10' }] })
    await nextTick()
    expect(box.scrollTop, 'scrolled to the newest line after the cap').toBe(1000)
    height = 2000
    await w.setProps({ lines: [...many, { seq: 10, source: 'world', line: 'line 10' }, { seq: 11, source: 'world', line: 'line 11' }] })
    await nextTick()
    expect(box.scrollTop, 'scrolled again on the next line').toBe(2000)
    w.unmount()
  })
})
