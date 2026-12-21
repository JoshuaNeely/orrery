import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import * as THREE from 'three'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { MujocoEntry, MujocoGeom } from '@/api/types'
import MujocoModelField from '@/components/models/MujocoModelField.vue'
import { geomMesh, geomShape } from '@/components/models/mujocoShapes'
import { libraryName } from '@/stores/mujoco'

const MINE: MujocoEntry = {
  name: 'my_arms',
  library: 'mine',
  writable: true,
  sha256: 'b'.repeat(64),
  summary: { bodies: ['hub', 'arm'], geoms: 3, drawn: 2, joints: ['swing'], actuators: ['drive'], size_m: [2, 1, 1] },
  warnings: ['1 geom (mesh) is not drawn in camera images'],
}
const ARMS: MujocoEntry = { ...MINE, name: 'thruster_arms', library: 'examples', writable: false, warnings: [] }

const stubs = { MujocoPreview: true, UploadMujocoDialog: true, RouterLink: { template: '<a><slot /></a>' } }

function field(value: unknown) {
  return mount(MujocoModelField, { props: { value, inputId: 'f-mujoco' }, global: { stubs } })
}

function geom(type: string, size: number[], changes: Partial<MujocoGeom> = {}): MujocoGeom {
  return {
    body: 'hub',
    type,
    size,
    position: [0, 0, 0],
    quaternion: [1, 0, 0, 0],
    rgba: [0.5, 0.5, 0.5, 1],
    drawn: true,
    ...changes,
  }
}

function extent(shape: THREE.BufferGeometry): number[] {
  shape.computeBoundingBox()
  const size = shape.boundingBox!.getSize(new THREE.Vector3())
  return [size.x, size.y, size.z].map((v) => Math.round(v * 1000) / 1000)
}

describe('libraryName', () => {
  it('reads the library name from "<name>.xml" and nothing else', () => {
    expect(libraryName('thruster_arms.xml')).toBe('thruster_arms')
    expect(libraryName('models/arms.xml')).toBeNull()
    expect(libraryName('Arms.xml')).toBeNull()
    expect(libraryName(undefined)).toBeNull()
  })
})

describe('MujocoModelField', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(api, 'mujocoModels').mockResolvedValue({ models: [MINE, ARMS] })
  })

  it('offers uploads and examples by file name', async () => {
    const wrapper = field('thruster_arms.xml')
    await flushPromises()
    const groups = wrapper.findAll('optgroup').map((g) => [g.attributes('label'), g.findAll('option').map((o) => o.text())])
    expect(groups).toEqual([
      ['My models', ['my_arms.xml']],
      ['Examples', ['thruster_arms.xml']],
    ])
  })

  it('shows the chosen model with its bodies, joints and warnings', async () => {
    const wrapper = field('my_arms.xml')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'MujocoPreview' }).exists()).toBe(true)
    expect(wrapper.text()).toContain('2 bodies')
    expect(wrapper.text()).toContain('1 joint')
    expect(wrapper.text()).not.toContain('1 joints')
    expect(wrapper.text()).toContain('1 geom (mesh) is not drawn')
  })

  it('marks a path as not a library model', async () => {
    const wrapper = field('models/arms.xml')
    await flushPromises()
    expect(wrapper.find('select').classes()).toContain('invalid')
    expect(wrapper.text()).toContain('named as "<name>.xml"')
  })

  it('marks a name the library lacks', async () => {
    const wrapper = field('ghost.xml')
    await flushPromises()
    expect(wrapper.text()).toContain('No MuJoCo model named ghost in the library')
    expect(wrapper.findComponent({ name: 'MujocoPreview' }).exists()).toBe(false)
  })

  it('commits the file name of the model picked', async () => {
    const wrapper = field('thruster_arms.xml')
    await flushPromises()
    await wrapper.find('select').setValue('my_arms.xml')
    expect(wrapper.emitted('commit')).toEqual([['my_arms.xml']])
  })
})

describe('geom shapes', () => {
  it('sizes each primitive from MuJoCo half-sizes, long axis along +z', () => {
    expect(extent(geomShape(geom('box', [0.7, 0.6, 0.5]))!)).toEqual([1.4, 1.2, 1])
    expect(extent(geomShape(geom('cylinder', [0.1, 0.5]))!)).toEqual([0.2, 0.2, 1])
    expect(extent(geomShape(geom('capsule', [0.1, 0.5]))!)).toEqual([0.2, 0.2, 1.2])
    expect(extent(geomShape(geom('ellipsoid', [0.3, 0.2, 0.1]))!)).toEqual([0.6, 0.4, 0.2])
    expect(geomShape(geom('mesh', [1, 1, 1]))).toBeNull()
  })

  it('places a mesh at its pose in its colour, and none for a geom not drawn', () => {
    const half = Math.SQRT1_2
    const mesh = geomMesh(geom('sphere', [0.2], { position: [1, 2, 3], quaternion: [half, 0, 0, half], rgba: [1, 0, 0, 0.5] }))!
    expect(mesh.position.toArray()).toEqual([1, 2, 3])
    expect(mesh.quaternion.z).toBeCloseTo(half)
    const material = mesh.material as THREE.MeshStandardMaterial
    expect(material.color.getHex()).toBe(0xff0000)
    expect(material.transparent && material.opacity === 0.5).toBe(true)
    expect(geomMesh(geom('sphere', [0.2], { drawn: false }))).toBeNull()
  })
})
