import type { DocPath, EditOp } from '@/api/types'
import { getAt, uniqueName, type FieldInfo } from '@/schema/model'
import { useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import { useToasts } from '@/stores/toasts'

function siblingNames(list: unknown): string[] {
  if (!Array.isArray(list)) return []
  return list
    .map((item) => (item && typeof item === 'object' ? (item as Record<string, unknown>).name : null))
    .filter((n): n is string => typeof n === 'string')
}

const ALONG_TRACK_M = 1000
const DEFAULT_DESIGN = {
  hub: { mass: 300.0 },
  orbit: { type: 'rv', rv: { position: [7.0e6, 0.0, 0.0], velocity: [0.0, 7546.1, 0.0] } },
}

/**
 * Hub and orbit for a new spacecraft: the first vehicle's, placed ahead along-track so the
 * two do not start at one point; the blank template's when the fleet is empty.
 */
function spacecraftDesign(fleet: unknown): Record<string, unknown> {
  const first = Array.isArray(fleet) ? (fleet[0] as Record<string, unknown> | undefined) : undefined
  if (!first?.hub || !first.orbit) return structuredClone(DEFAULT_DESIGN)
  const design = structuredClone({ hub: first.hub, orbit: first.orbit }) as Record<string, any>
  const rv = design.orbit?.type === 'rv' ? design.orbit.rv : null
  if (rv && Array.isArray(rv.position) && rv.position.length === 3) {
    const k = (fleet as unknown[]).length
    rv.position = [rv.position[0], rv.position[1] + k * ALONG_TRACK_M, rv.position[2]]
  }
  return design
}

/** Add, remove, duplicate and reorder blocks in the open scenario. */
export function useBlockOps() {
  const editor = useEditorStore()
  const schema = useSchemaStore()
  const toasts = useToasts()

  async function run(ops: EditOp[], select?: DocPath): Promise<boolean> {
    try {
      await editor.applyOps(ops)
      if (select) editor.select(select)
      return true
    } catch (err) {
      toasts.error(err, 'Edit failed')
      return false
    }
  }

  /** A new element for a list, with names and references that fit the document. */
  function newItem(listPath: DocPath, info: FieldInfo, tag: string | null): unknown {
    const model = schema.model!
    const doc = editor.doc ?? {}
    const list = getAt(doc, listPath)
    const value = model.skeleton(info.node.items ?? {}, tag ?? undefined, siblingNames(list)) as Record<
      string,
      unknown
    >
    const spacecraft = siblingNames(doc.spacecraft)
    const section = listPath.length === 1 ? listPath[0] : null
    if (section === 'spacecraft') {
      value.name = uniqueName(spacecraft.length ? 'sc' : 'chief', spacecraft)
      Object.assign(value, spacecraftDesign(doc.spacecraft))
    }
    if ((section === 'camera' || section === 'store') && spacecraft.length) value.parent = spacecraft[0]
    if (section === 'camera') {
      const ids = (Array.isArray(list) ? list : []).map((c) => Number((c as Record<string, unknown>).camera_id ?? 1))
      value.camera_id = ids.length ? Math.max(...ids) + 1 : 1
    }
    if (section === 'ground_station') value.name = uniqueName('station', siblingNames(list))
    return value
  }

  function addToList(listPath: DocPath, info: FieldInfo, tag: string | null): Promise<boolean> {
    const list = getAt(editor.doc, listPath)
    const index = Array.isArray(list) ? list.length : 0
    const ops: EditOp[] = [{ op: 'append', path: listPath, value: newItem(listPath, info, tag) }]
    // Rendered cameras need the visualization interface switched on.
    const viz = (editor.doc?.visualization ?? {}) as Record<string, unknown>
    if (listPath.length === 1 && listPath[0] === 'camera' && viz.enabled !== true) {
      ops.push({ op: 'set', path: ['visualization', 'enabled'], value: true })
    }
    return run(ops, [...listPath, index])
  }

  function addObject(path: DocPath, info: FieldInfo, tag?: string): Promise<boolean> {
    const value = schema.model!.skeleton(info.node, tag) ?? {}
    return run([{ op: 'set', path, value }], path)
  }

  function remove(path: DocPath): Promise<boolean> {
    const parent = path.slice(0, -1)
    return run([{ op: 'remove', path }], typeof path.at(-1) === 'number' ? parent : parent)
  }

  function move(listPath: DocPath, from: number, to: number): Promise<boolean> {
    return run([{ op: 'move', path: listPath, value: from, to }], [...listPath, to])
  }

  function duplicate(listPath: DocPath, index: number): Promise<boolean> {
    const list = getAt(editor.doc, listPath)
    if (!Array.isArray(list)) return Promise.resolve(false)
    const copy = structuredClone(list[index]) as Record<string, unknown>
    if (typeof copy.name === 'string') copy.name = uniqueName(`${copy.name}`, siblingNames(list))
    if (listPath[0] === 'camera' && listPath.length === 1) {
      const ids = list.map((c) => Number((c as Record<string, unknown>).camera_id ?? 1))
      copy.camera_id = Math.max(...ids) + 1
    }
    return run([{ op: 'append', path: listPath, value: copy }], [...listPath, list.length])
  }

  function setVariant(path: DocPath, info: FieldInfo, tag: string): Promise<boolean> {
    return run([{ op: 'set', path, value: schema.model!.skeleton(info.node, tag) }], path)
  }

  return { addToList, addObject, remove, move, duplicate, setVariant }
}
