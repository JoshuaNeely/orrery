/**
 * Interpret the bskforge scenario JSON schema for the block editor.
 *
 * The schema uses a small subset of JSON Schema: `$ref`, nullable `anyOf [X, null]`,
 * discriminated `oneOf`, `const`/`enum`, tuples (`prefixItems`), scalar arrays, and open
 * maps (`params`). `fieldInfo` reduces any property to one of the kinds below.
 */

import type { DocPath } from '@/api/types'

export interface JsonSchema {
  $ref?: string
  $defs?: Record<string, JsonSchema>
  type?: string | string[]
  title?: string
  description?: string
  'x-doc'?: string
  'x-summary'?: string
  default?: unknown
  const?: unknown
  enum?: unknown[]
  properties?: Record<string, JsonSchema>
  required?: string[]
  additionalProperties?: boolean | JsonSchema
  items?: JsonSchema
  prefixItems?: JsonSchema[]
  minItems?: number
  maxItems?: number
  anyOf?: JsonSchema[]
  oneOf?: JsonSchema[]
  discriminator?: { propertyName: string; mapping?: Record<string, string> }
  minimum?: number
  maximum?: number
  exclusiveMinimum?: number
  exclusiveMaximum?: number
}

export type FieldKind =
  | 'object'
  | 'union'
  | 'list'
  | 'tuple'
  | 'array'
  | 'map'
  | 'enum'
  | 'boolean'
  | 'integer'
  | 'number'
  | 'string'
  | 'unknown'

export interface Variant {
  tag: string
  node: JsonSchema
  title: string
  summary: string
}

export interface FieldInfo {
  key: string
  kind: FieldKind
  /** The governing node: dereferenced, with any `null` branch removed. */
  node: JsonSchema
  nullable: boolean
  required: boolean
  hasDefault: boolean
  default: unknown
  label: string
  doc: string
  unit: string | null
  options: { value: unknown; label: string }[]
  /** Branches of a discriminated union, for `union` and for `list` items. */
  variants: Variant[]
  discriminator: string | null
}

const UNIT = /\[([^\][]{1,16})\]\.?\s*$/

/** Turn `field_of_view` into `Field of view`; keys with physics casing stay as written. */
export function humanize(key: string): string {
  if (/[A-Z]/.test(key)) return key
  const words = key.replace(/_/g, ' ').trim()
  return words.charAt(0).toUpperCase() + words.slice(1)
}

function types(node: JsonSchema): string[] {
  if (Array.isArray(node.type)) return node.type
  return node.type ? [node.type] : []
}

export class SchemaModel {
  readonly defs: Record<string, JsonSchema>

  constructor(readonly root: JsonSchema) {
    this.defs = root.$defs ?? {}
  }

  deref(node: JsonSchema): JsonSchema {
    let current = node
    for (let guard = 0; current.$ref && guard < 32; guard++) {
      const name = current.$ref.split('/').pop() ?? ''
      const target = this.defs[name]
      if (!target) throw new Error(`schema reference ${current.$ref} is not defined`)
      current = target
    }
    return current
  }

  /** Split a node into its non-null form and whether `null` is allowed. */
  unwrap(node: JsonSchema): { node: JsonSchema; nullable: boolean } {
    const resolved = this.deref(node)
    if (resolved.anyOf) {
      const nonNull = resolved.anyOf.filter((n) => this.deref(n).type !== 'null')
      const nullable = nonNull.length !== resolved.anyOf.length
      if (nonNull.length === 1) {
        const inner = this.unwrap(nonNull[0])
        return { node: inner.node, nullable: nullable || inner.nullable }
      }
      return { node: { ...resolved, anyOf: nonNull }, nullable }
    }
    return { node: resolved, nullable: false }
  }

  variants(node: JsonSchema): Variant[] {
    const resolved = this.deref(node)
    const branches = resolved.oneOf ?? resolved.anyOf
    if (!branches) return []
    const prop = resolved.discriminator?.propertyName ?? 'type'
    const out: Variant[] = []
    for (const branch of branches) {
      const target = this.deref(branch)
      const tagNode = target.properties?.[prop]
      const tag = tagNode?.const ?? tagNode?.default
      if (typeof tag !== 'string') continue
      out.push({
        tag,
        node: target,
        title: target.title ?? tag,
        summary: target['x-summary'] ?? '',
      })
    }
    return out
  }

  discriminatorOf(node: JsonSchema): string | null {
    const resolved = this.deref(node)
    if (resolved.discriminator) return resolved.discriminator.propertyName
    return this.variants(resolved).length > 0 ? 'type' : null
  }

  /** Return the branch of a union that `value` selects, or the node itself if not a union. */
  select(node: JsonSchema, value: unknown): JsonSchema {
    const { node: inner } = this.unwrap(node)
    const variants = this.variants(inner)
    if (variants.length === 0) return inner
    const prop = this.discriminatorOf(inner) ?? 'type'
    const tag = value && typeof value === 'object' ? (value as Record<string, unknown>)[prop] : null
    return variants.find((v) => v.tag === tag)?.node ?? variants[0].node
  }

  kindOf(node: JsonSchema): FieldKind {
    if (node.const !== undefined || node.enum) return 'enum'
    if (this.variants(node).length > 0) return 'union'
    const t = types(node)
    if (t.includes('object') || node.properties) {
      return node.properties && Object.keys(node.properties).length > 0 ? 'object' : 'map'
    }
    if (t.includes('array')) {
      if (node.prefixItems) return 'tuple'
      const items = node.items ? this.unwrap(node.items).node : null
      if (items && (this.kindOf(items) === 'object' || this.kindOf(items) === 'union')) return 'list'
      return 'array'
    }
    if (t.includes('boolean')) return 'boolean'
    if (t.includes('integer')) return 'integer'
    if (t.includes('number')) return 'number'
    if (t.includes('string')) return 'string'
    return 'unknown'
  }

  fieldInfo(key: string, prop: JsonSchema, parent: JsonSchema): FieldInfo {
    const { node, nullable } = this.unwrap(prop)
    const kind = this.kindOf(node)
    const doc = prop['x-doc'] ?? prop.description ?? node['x-summary'] ?? node.description ?? ''
    const unitMatch = UNIT.exec(doc) ?? UNIT.exec(prop.description ?? '')
    const hasDefault = 'default' in prop || 'default' in node
    const def = 'default' in prop ? prop.default : node.default
    let variants: Variant[] = []
    let discriminator: string | null = null
    if (kind === 'union') {
      variants = this.variants(node)
      discriminator = this.discriminatorOf(node)
    } else if (kind === 'list' && node.items) {
      const items = this.unwrap(node.items).node
      variants = this.variants(items)
      discriminator = variants.length ? this.discriminatorOf(items) : null
    }
    const options =
      node.const !== undefined
        ? [{ value: node.const, label: String(node.const) }]
        : (node.enum ?? []).map((v) => ({ value: v, label: String(v) }))
    return {
      key,
      kind,
      node,
      nullable,
      required: parent.required?.includes(key) ?? false,
      hasDefault,
      default: def,
      label: humanize(key),
      doc: doc.trim(),
      unit: unitMatch ? unitMatch[1] : null,
      options,
      variants,
      discriminator,
    }
  }

  /** The fields of an object node, in schema order, without the union tag. */
  fields(node: JsonSchema, omit: string | null = null): FieldInfo[] {
    return Object.entries(node.properties ?? {})
      .filter(([key]) => key !== omit)
      .map(([key, prop]) => this.fieldInfo(key, prop, node))
  }

  /** True for kinds edited in place rather than opened as their own block. */
  isLeaf(info: FieldInfo): boolean {
    return !['object', 'union', 'list'].includes(info.kind)
  }

  /** An object whose fields are all leaves renders inline as a fieldset. */
  isSimpleObject(node: JsonSchema): boolean {
    return this.fields(node).every((f) => this.isLeaf(f))
  }

  /** The schema node governing `path` in `doc`. */
  nodeAt(path: DocPath, doc: unknown): JsonSchema | null {
    let node: JsonSchema | null = this.root
    let value: unknown = doc
    for (const part of path) {
      if (!node) return null
      node = this.select(node, value)
      if (typeof part === 'number') {
        node = node.prefixItems?.[part] ?? node.items ?? null
        value = Array.isArray(value) ? value[part] : undefined
      } else {
        const next: JsonSchema | undefined = node.properties?.[part]
        if (next) node = next
        else if (node.additionalProperties && typeof node.additionalProperties === 'object')
          node = node.additionalProperties
        else return null
        value = value && typeof value === 'object' ? (value as Record<string, unknown>)[part] : undefined
      }
    }
    return node ? this.select(node, value) : null
  }

  /**
   * A new value for a node: its default, or for an object its union tag plus required
   * fields. `taken` lists sibling names so a new `name` does not collide.
   */
  skeleton(node: JsonSchema, tag?: string, taken: string[] = []): unknown {
    const { node: inner } = this.unwrap(node)
    let target = inner
    const variants = this.variants(inner)
    if (variants.length) target = variants.find((v) => v.tag === tag)?.node ?? variants[0].node
    const kind = this.kindOf(target)
    if (kind !== 'object' && kind !== 'map') {
      if (target.default !== undefined) return structuredClone(target.default)
      return emptyOf(this, target)
    }
    const out: Record<string, unknown> = {}
    const discriminator = variants.length ? this.discriminatorOf(inner) : null
    for (const [key, prop] of Object.entries(target.properties ?? {})) {
      const info = this.fieldInfo(key, prop, target)
      if (key === discriminator) {
        out[key] = info.node.const ?? info.default ?? tag
        continue
      }
      if (key === 'name' && (info.required || info.hasDefault)) {
        out[key] = uniqueName(String(info.default ?? tag ?? 'item'), taken)
        continue
      }
      if (!info.required) continue
      out[key] = info.hasDefault && info.default !== null
        ? structuredClone(info.default)
        : this.skeleton(prop, undefined, [])
    }
    return out
  }
}

function emptyOf(model: SchemaModel, node: JsonSchema): unknown {
  switch (model.kindOf(node)) {
    case 'number':
    case 'integer':
      return node.minimum ?? (node.exclusiveMinimum !== undefined ? 1 : 0)
    case 'boolean':
      return false
    case 'tuple':
      return (node.prefixItems ?? []).map((p) => emptyOf(model, model.unwrap(p).node))
    case 'array':
    case 'list':
      return []
    case 'enum':
      return node.const ?? node.enum?.[0] ?? ''
    default:
      return ''
  }
}

/** Return `base`, or `base2`, `base3`... whichever is not in `taken`. */
export function uniqueName(base: string, taken: string[]): string {
  const stem = base.replace(/\d+$/, '') || 'item'
  if (!taken.includes(base)) return base
  for (let n = 2; ; n++) {
    const candidate = `${stem}${n}`
    if (!taken.includes(candidate)) return candidate
  }
}

/** Read the value at `path` in a document. */
export function getAt(doc: unknown, path: DocPath): unknown {
  let value: unknown = doc
  for (const part of path) {
    if (value === null || value === undefined) return undefined
    value = (value as Record<string | number, unknown>)[part]
  }
  return value
}

/** A short label for one element of a list of blocks. */
export function itemLabel(section: string, value: unknown, index: number): string {
  const v = (value ?? {}) as Record<string, unknown>
  if (section === 'camera') return `camera ${v.camera_id ?? 1} · ${v.parent ?? '?'}`
  if (section === 'store') return `${v.parent ?? '?'} / ${v.payload ?? 'cam'}`
  if (typeof v.name === 'string' && v.name) return v.name
  if (typeof v.type === 'string') return `${v.type} ${index + 1}`
  if (typeof v.station === 'string') return `link → ${v.station}`
  return `#${index + 1}`
}
