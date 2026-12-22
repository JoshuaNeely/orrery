import type { DeviceTraceKind, DeviceTraceLine } from '@/api/types'

/** Each kind as the table names it: which way the bytes went. */
export const KIND_LABELS: Record<DeviceTraceKind, string> = {
  serial_in: 'serial, driver → device',
  serial_out: 'serial, device → driver',
  i2c: 'I2C transfer',
  i2c_nak: 'I2C, no acknowledge',
  can_in: 'CAN, driver → device',
  can_out: 'CAN, device → driver',
}

/** Hex as space-separated byte pairs: `0a1b` → `0a 1b`. */
export function spaced(hex: string | undefined): string {
  return (hex ?? '').match(/../g)?.join(' ') ?? ''
}

/** Bytes as text when every byte is printable or a line ending, with `\r` and `\n` shown; else null. */
export function asText(hex: string | undefined): string | null {
  if (!hex) return null
  let text = ''
  for (const pair of hex.match(/../g) ?? []) {
    const code = Number.parseInt(pair, 16)
    if (code === 0x0a) text += '\\n'
    else if (code === 0x0d) text += '\\r'
    else if (code >= 0x20 && code < 0x7f) text += String.fromCharCode(code)
    else return null
  }
  return text
}

/** A transaction's contents in one line: address or identifier, then the bytes. */
export function detail(line: DeviceTraceLine): string {
  if (line.dropped !== undefined) return `${line.dropped} records the flight image could not hold`
  const hex = (value: number, width: number) => `0x${value.toString(16).padStart(width, '0')}`
  if (line.kind === 'i2c' || line.kind === 'i2c_nak') {
    const head = `${hex(line.address ?? 0, 2)}`
    const wrote = line.write ? ` write ${spaced(line.write)}` : ''
    if (line.kind === 'i2c_nak') return `${head}${wrote}, not acknowledged`
    return `${head}${wrote}${line.read ? ` read ${spaced(line.read)}` : ''}`
  }
  if (line.kind === 'can_in' || line.kind === 'can_out') {
    const length = (line.data?.length ?? 0) / 2
    return `${hex(line.id ?? 0, 3)} [${length}] ${spaced(line.data)}`.trimEnd()
  }
  return asText(line.data) ?? spaced(line.data)
}

/** Keep the newest `cap` lines of a live tail. */
export function tail(lines: DeviceTraceLine[], more: DeviceTraceLine[], cap: number): DeviceTraceLine[] {
  const joined = more.length ? lines.concat(more) : lines
  return joined.length > cap ? joined.slice(joined.length - cap) : joined
}
