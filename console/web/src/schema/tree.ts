import type { DocPath, ScenarioDoc } from '@/api/types'
import { itemLabel, type FieldInfo, type JsonSchema, type SchemaModel } from './model'

export interface TreeNode {
  path: DocPath
  label: string
  /** The union tag of a list element (`starTracker`), when it has one. */
  detail: string | null
  kind: 'list' | 'item' | 'object'
  present: boolean
  children: TreeNode[]
  info: FieldInfo | null
}

/** True when a field opens as its own block rather than rendering inline. */
export function isBlockField(model: SchemaModel, info: FieldInfo): boolean {
  if (info.kind === 'list' || info.kind === 'union') return true
  return info.kind === 'object' && !model.isSimpleObject(info.node)
}

function childrenOf(model: SchemaModel, path: DocPath, value: unknown, node: JsonSchema): TreeNode[] {
  const out: TreeNode[] = []
  const record = (value ?? {}) as Record<string, unknown>
  const omit = model.discriminatorOf(node)
  for (const info of model.fields(node, omit)) {
    if (!isBlockField(model, info)) continue
    const child = record[info.key]
    if (child === undefined) continue
    out.push(fieldNode(model, [...path, info.key], child, info))
  }
  return out
}

function fieldNode(model: SchemaModel, path: DocPath, value: unknown, info: FieldInfo): TreeNode {
  if (info.kind === 'list') {
    const items = Array.isArray(value) ? value : []
    const itemSchema = info.node.items ?? {}
    return {
      path,
      label: info.label,
      detail: null,
      kind: 'list',
      present: items.length > 0,
      info,
      children: items.map((item, index) => {
        const branch = model.select(itemSchema, item)
        const tag = info.discriminator ? (item as Record<string, unknown>)?.[info.discriminator] : null
        return {
          path: [...path, index],
          label: itemLabel(String(info.key), item, index),
          detail: typeof tag === 'string' ? tag : null,
          kind: 'item' as const,
          present: true,
          info: null,
          children: childrenOf(model, [...path, index], item, branch),
        }
      }),
    }
  }
  const branch = model.select(info.node, value)
  const tag = info.discriminator ? (value as Record<string, unknown>)?.[info.discriminator] : null
  return {
    path,
    label: info.label,
    detail: typeof tag === 'string' ? tag : null,
    kind: 'object',
    present: value !== undefined,
    info,
    children: value === undefined ? [] : childrenOf(model, path, value, branch),
  }
}

/** The outline: every top-level section, present or not, with the blocks inside it. */
export function buildTree(model: SchemaModel, doc: ScenarioDoc | null): TreeNode[] {
  const root = model.root
  return model
    .fields(root)
    .filter((info) => !model.isLeaf(info))
    .map((info) => fieldNode(model, [info.key], doc?.[info.key], info))
}
