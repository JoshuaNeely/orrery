import * as THREE from 'three'
import type { MujocoGeom } from '@/api/types'

/** A geom's shape about its own frame, MuJoCo's long axis along +z; null for a type not drawn. */
export function geomShape(geom: MujocoGeom): THREE.BufferGeometry | null {
  const [a, b, c] = geom.size
  switch (geom.type) {
    case 'box':
      return new THREE.BoxGeometry(2 * a, 2 * b, 2 * c)
    case 'sphere':
      return new THREE.SphereGeometry(a, 32, 16)
    case 'ellipsoid':
      return new THREE.SphereGeometry(1, 32, 16).scale(a, b, c)
    case 'cylinder':
      return new THREE.CylinderGeometry(a, a, 2 * b, 32).rotateX(Math.PI / 2)
    case 'capsule':
      return new THREE.CapsuleGeometry(a, 2 * b, 8, 32).rotateX(Math.PI / 2)
    default:
      return null
  }
}

/** A drawn geom as a mesh placed in the model frame, in its MuJoCo colour; null when not drawn. */
export function geomMesh(geom: MujocoGeom): THREE.Mesh | null {
  const shape = geom.drawn ? geomShape(geom) : null
  if (!shape) return null
  const [r, g, b, alpha] = geom.rgba
  const material = new THREE.MeshStandardMaterial({
    color: new THREE.Color(r, g, b),
    roughness: 0.7,
    metalness: 0.1,
    transparent: alpha < 1,
    opacity: alpha,
  })
  const mesh = new THREE.Mesh(shape, material)
  mesh.name = `${geom.body} ${geom.type}`
  mesh.position.set(...geom.position)
  const [w, x, y, z] = geom.quaternion
  mesh.quaternion.set(x, y, z, w)
  return mesh
}
