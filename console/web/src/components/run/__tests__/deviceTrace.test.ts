import { describe, expect, it } from 'vitest'
import type { DeviceTraceLine } from '@/api/types'
import { asText, detail, spaced, tail } from '@/components/run/deviceTrace'

const base = { n: 1, t: 3, vehicle: 'chief', step: 3, faulted: false }

describe('device trace lines', () => {
  it('spaces hex into byte pairs', () => {
    expect(spaced('0a1bff')).toBe('0a 1b ff')
    expect(spaced(undefined)).toBe('')
  })

  it('shows printable serial bytes as text and anything else as hex', () => {
    expect(asText('2441540d0a')).toBe('$AT\\r\\n')
    expect(asText('2400')).toBeNull()
    expect(detail({ ...base, device: 'tracker', kind: 'serial_out', data: '2400' })).toBe('24 00')
  })

  it('names the address, the bytes written and the bytes read of an I2C transfer', () => {
    const transfer: DeviceTraceLine = { ...base, device: 'gyro', kind: 'i2c', address: 0x68, write: '10', read: '0012' }
    expect(detail(transfer)).toBe('0x68 write 10 read 00 12')
    expect(detail({ ...transfer, kind: 'i2c_nak', read: undefined })).toBe('0x68 write 10, not acknowledged')
  })

  it('names the identifier and length of a CAN frame', () => {
    expect(detail({ ...base, device: 'wheels', kind: 'can_out', id: 0x181, data: '0000803f' })).toBe(
      '0x181 [4] 00 00 80 3f',
    )
  })

  it('counts the records a dropped line stands for', () => {
    expect(detail({ ...base, dropped: 7 })).toBe('7 records the flight image could not hold')
  })

  it('keeps the newest lines of a live tail', () => {
    const lines = [1, 2, 3].map((n) => ({ ...base, n }))
    expect(tail(lines, [{ ...base, n: 4 }], 3).map((l) => l.n)).toEqual([2, 3, 4])
    expect(tail(lines, [], 5)).toBe(lines)
  })
})
