import { describe, expect, it } from 'vitest'
import fixture from './__fixtures__/scenario-schema.json'
import { getAt, humanize, itemLabel, SchemaModel, uniqueName, type JsonSchema } from './model'

const model = new SchemaModel(fixture as JsonSchema)

const doc = {
  spacecraft: [
    {
      name: 'chief',
      hub: { mass: 300 },
      orbit: { type: 'rv', rv: { position: [7e6, 0, 0], velocity: [0, 7546, 0] } },
      sensors: [{ type: 'starTracker', name: 'st', white_noise: 1e-4 }],
    },
  ],
  camera: [{ parent: 'chief', camera_id: 1 }],
}

describe('SchemaModel', () => {
  it('classifies the top-level sections', () => {
    const kinds = Object.fromEntries(
      model.fields(model.root).map((f) => [f.key, model.isLeaf(f) ? 'leaf' : f.kind]),
    )
    expect(kinds.spacecraft).toBe('list')
    expect(kinds.camera).toBe('list')
    expect(kinds.simulation).toBe('object')
  })

  it('offers every sensor type as a variant of the sensors list', () => {
    const spacecraft = model.nodeAt(['spacecraft', 0], doc)!
    const sensors = model.fields(spacecraft).find((f) => f.key === 'sensors')!
    expect(sensors.kind).toBe('list')
    expect(sensors.discriminator).toBe('type')
    expect(sensors.variants.map((v) => v.tag)).toEqual(
      expect.arrayContaining(['starTracker', 'imuSensor', 'coarseSunSensor', 'gpsReceiver']),
    )
  })

  it('resolves a path through a discriminated union to the selected branch', () => {
    const node = model.nodeAt(['spacecraft', 0, 'sensors', 0], doc)!
    expect(node.title).toBe('StarTrackerConfig')
    const orbit = model.nodeAt(['spacecraft', 0, 'orbit'], doc)!
    expect(orbit.title).toBe('RVOrbit')
  })

  it('unwraps nullable fields and reads units from their help text', () => {
    const tracker = model.nodeAt(['spacecraft', 0, 'sensors', 0], doc)!
    const white = model.fields(tracker).find((f) => f.key === 'white_noise')!
    expect(white.kind).toBe('number')
    expect(white.nullable).toBe(true)
    expect(white.unit).toBe('rad')
  })

  it('treats fixed-length vectors as tuples', () => {
    const camera = model.nodeAt(['camera', 0], doc)!
    const resolution = model.fields(camera).find((f) => f.key === 'resolution')!
    expect(resolution.kind).toBe('tuple')
    expect(resolution.node.prefixItems).toHaveLength(2)
  })

  it('builds a new block with its tag, required fields and an unused name', () => {
    const spacecraft = model.nodeAt(['spacecraft', 0], doc)!
    const sensors = model.fields(spacecraft).find((f) => f.key === 'sensors')!
    const fresh = model.skeleton(sensors.node.items!, 'starTracker', ['st']) as Record<string, unknown>
    expect(fresh.type).toBe('starTracker')
    expect(fresh.name).toBe('st2')
    const store = model.skeleton(model.nodeAt(['store', 0], {})!) as Record<string, unknown>
    expect(Object.keys(store).sort()).toEqual(['capacity_bytes', 'capacity_files', 'parent'])
  })

  it('renders leaf-only tables inline', () => {
    const sim = model.nodeAt(['simulation'], doc)!
    const dt = model.fields(sim).find((f) => f.key === 'dt')!
    expect(model.isSimpleObject(dt.node)).toBe(true)
    expect(model.isSimpleObject(model.nodeAt(['spacecraft', 0], doc)!)).toBe(false)
  })
})

describe('helpers', () => {
  it('humanizes snake case and keeps physics notation', () => {
    expect(humanize('field_of_view')).toBe('Field of view')
    expect(humanize('sigma_BN')).toBe('sigma_BN')
  })

  it('picks the next free name', () => {
    expect(uniqueName('chief', [])).toBe('chief')
    expect(uniqueName('css1', ['css1', 'css2'])).toBe('css3')
  })

  it('reads nested values and labels list items', () => {
    expect(getAt(doc, ['spacecraft', 0, 'hub', 'mass'])).toBe(300)
    expect(getAt(doc, ['spacecraft', 3, 'hub'])).toBeUndefined()
    expect(itemLabel('camera', doc.camera[0], 0)).toBe('camera 1 · chief')
    expect(itemLabel('sensors', { type: 'imuSensor' }, 1)).toBe('imuSensor 2')
  })
})
