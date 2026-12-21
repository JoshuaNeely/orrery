/**
 * A 3D view of the formation in one spacecraft's RIC frame, drawn with three.js: the reference
 * at the origin, the others where they are relative to it, their trails, axes and a grid.
 *
 * Scene axes are x in-track, y radial and z minus cross-track, which keeps the frame
 * right-handed with radial up on screen. Hover and click pick the nearest point on screen.
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { CSS2DObject, CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js'
import { RIC_COLORS } from './arrows'
import { norm, type Vec3 } from './math'
import { vertex, type Path, type PathSet } from './paths'
import { niceTicks, relativeHistory, relativeNow, roundLimit, tickLabel, type RelPoint } from './relative'
import type { Track } from './track'

export interface RicSceneOptions {
  trails: boolean
  labels: boolean
  grid: boolean
  /** Sim seconds of history each trail shows. */
  trailSeconds: number
}

/** What the cursor is over: a spacecraft's current point or a point on its trail. */
export interface RicHover {
  index: number
  point: RelPoint
  x: number
  y: number
}

const BACKGROUND = '#05070b'
const AXES: { label: string; color: string; ric: Vec3 }[] = [
  { label: 'R', color: RIC_COLORS.r, ric: [1, 0, 0] },
  { label: 'I', color: RIC_COLORS.i, ric: [0, 1, 0] },
  { label: 'C', color: RIC_COLORS.c, ric: [0, 0, 1] },
]
/** Pixels from a point within which the cursor picks it. */
const PICK_PX = 12
const MARKER_PX = 10
const REFERENCE_PX = 15

/** A RIC vector `[R, I, C]` as a scene position. */
function scenePoint(ric: Vec3, out = new THREE.Vector3()): THREE.Vector3 {
  return out.set(ric[1], ric[0], -ric[2])
}

/** A round marker sprite: a white fill, which vertex colours tint, inside a `rim` ring. */
function markerTexture(rim: string): THREE.Texture {
  const size = 64
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = size
  const ctx = canvas.getContext('2d')!
  ctx.beginPath()
  ctx.arc(size / 2, size / 2, size / 2 - 2, 0, Math.PI * 2)
  ctx.fillStyle = rim
  ctx.fill()
  ctx.beginPath()
  ctx.arc(size / 2, size / 2, size / 2 - 12, 0, Math.PI * 2)
  ctx.fillStyle = '#ffffff'
  ctx.fill()
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  return texture
}

function label(text: string, color: string, axis = false, opacity = 1): CSS2DObject {
  const el = document.createElement('div')
  el.textContent = text
  Object.assign(el.style, {
    color,
    opacity: String(opacity),
    font: axis ? '600 13px Inter, system-ui, sans-serif' : opacity < 1 ? '11px Inter, system-ui, sans-serif' : '500 12px Inter, system-ui, sans-serif',
    textShadow: '0 0 3px #000, 0 0 3px #000',
    whiteSpace: 'nowrap',
    pointerEvents: 'none',
    userSelect: 'none',
  })
  return new CSS2DObject(el)
}

/** Free the GPU buffers of everything under `root`. */
function dispose(root: THREE.Object3D): void {
  root.traverse((object) => {
    const drawn = object as THREE.Mesh
    drawn.geometry?.dispose()
    const material = drawn.material as THREE.Material | THREE.Material[] | undefined
    for (const m of Array.isArray(material) ? material : material ? [material] : []) {
      ;(m as THREE.PointsMaterial).map?.dispose()
      m.dispose()
    }
  })
}

export class RicScene {
  private readonly renderer: THREE.WebGLRenderer
  private readonly labelRenderer = new CSS2DRenderer()
  private readonly scene = new THREE.Scene()
  private readonly camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1e6)
  private readonly controls: OrbitControls
  private readonly resize: ResizeObserver
  /** The unit-length axes, scaled to the formation. */
  private readonly axes = new THREE.Group()
  private readonly ticks = new THREE.Group()
  private readonly grid = new THREE.LineSegments(
    new THREE.BufferGeometry(),
    new THREE.LineBasicMaterial({ color: '#a8d8ff', transparent: true, opacity: 0.12, depthWrite: false }),
  )
  private readonly trailGroup = new THREE.Group()
  private readonly markers: THREE.Points
  private readonly halo: THREE.Points
  private track: Track | null = null
  private options: RicSceneOptions
  private reference = 0
  private hidden = new Set<number>()
  private trails: THREE.Line[] = []
  /** Another track's RIC paths, drawn dashed for comparison, by spacecraft. */
  private comparison: { k: number; line: THREE.Line }[] = []
  private labels: CSS2DObject[] = []
  private positions: Vec3[] = []
  private paths = new Map<number, RelPoint[]>()
  /** The largest distance from the reference along all trails, computed when they rebuild. */
  private pathExtent = 1
  private trailsAt: number | null = null
  /** The RIC paths the trails are drawn from. */
  private pathSet: PathSet | null = null
  /** The sim time last drawn. */
  private now = 0
  private limit = 0
  private framed = false
  private destroyed = false
  private pressedAt: { x: number; y: number } | null = null

  constructor(
    private readonly container: HTMLElement,
    options: RicSceneOptions,
    private readonly colors: string[],
    private readonly events: {
      select: (index: number) => void
      hover: (hover: RicHover | null) => void
      error: (message: string) => void
    },
  ) {
    this.options = { ...options }
    this.renderer = new THREE.WebGLRenderer({ antialias: true })
    this.renderer.setPixelRatio(window.devicePixelRatio)
    this.renderer.setClearColor(BACKGROUND)
    const canvas = this.renderer.domElement
    Object.assign(canvas.style, { display: 'block', cursor: 'grab' })
    container.appendChild(canvas)
    Object.assign(this.labelRenderer.domElement.style, { position: 'absolute', inset: '0', pointerEvents: 'none' })
    container.appendChild(this.labelRenderer.domElement)

    this.controls = new OrbitControls(this.camera, canvas)
    this.controls.addEventListener('change', () => this.render())

    this.markers = new THREE.Points(
      new THREE.BufferGeometry(),
      new THREE.PointsMaterial({
        size: MARKER_PX * window.devicePixelRatio,
        sizeAttenuation: false,
        vertexColors: true,
        map: markerTexture('#000000'),
        alphaTest: 0.5,
        depthTest: false,
      }),
    )
    this.markers.renderOrder = 3
    this.halo = new THREE.Points(
      new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0], 3)),
      new THREE.PointsMaterial({
        size: REFERENCE_PX * window.devicePixelRatio,
        sizeAttenuation: false,
        map: markerTexture('#ffffff'),
        alphaTest: 0.5,
        depthTest: false,
      }),
    )
    this.halo.renderOrder = 2
    this.buildAxes()
    this.scene.add(this.grid, this.axes, this.ticks, this.trailGroup, this.halo, this.markers)

    canvas.addEventListener('pointermove', this.onMove)
    canvas.addEventListener('pointerleave', this.onLeave)
    canvas.addEventListener('pointerdown', this.onDown)
    canvas.addEventListener('pointerup', this.onUp)
    this.resize = new ResizeObserver(() => this.fit())
    this.resize.observe(container)
    this.fit()
  }

  destroy(): void {
    if (this.destroyed) return
    this.destroyed = true
    this.resize.disconnect()
    this.controls.dispose()
    const canvas = this.renderer.domElement
    canvas.removeEventListener('pointermove', this.onMove)
    canvas.removeEventListener('pointerleave', this.onLeave)
    canvas.removeEventListener('pointerdown', this.onDown)
    canvas.removeEventListener('pointerup', this.onUp)
    dispose(this.scene)
    this.renderer.dispose()
    canvas.remove()
    this.labelRenderer.domElement.remove()
  }

  setTrack(track: Track): void {
    this.track = track
    dispose(this.trailGroup)
    this.trailGroup.clear()
    for (const l of this.labels) l.removeFromParent()
    const names = track.header.spacecraft
    this.trails = names.map((_, k) => {
      const line = new THREE.Line(
        new THREE.BufferGeometry(),
        new THREE.LineBasicMaterial({ color: this.colorOf(k), transparent: true, opacity: 0.8 }),
      )
      line.frustumCulled = false
      this.trailGroup.add(line)
      return line
    })
    this.labels = names.map((name, k) => {
      const l = label(name, this.colorOf(k))
      l.center.set(-0.15, 1.2)
      this.scene.add(l)
      return l
    })
    const colors = new Float32Array(names.length * 3)
    names.forEach((_, k) => new THREE.Color(this.colorOf(k)).toArray(colors, k * 3))
    this.markers.geometry.dispose()
    this.markers.geometry = new THREE.BufferGeometry()
      .setAttribute('position', new THREE.BufferAttribute(new Float32Array(names.length * 3), 3))
      .setAttribute('color', new THREE.BufferAttribute(colors, 3))
    this.positions = names.map(() => [0, 0, 0])
    this.paths.clear()
    this.trailsAt = null
    this.framed = false
    this.limit = 0
  }

  setReference(index: number): void {
    if (index === this.reference) return
    this.reference = index
    this.paths.clear()
    this.trailsAt = null
    this.framed = false
    this.limit = 0
  }

  /** Draw trails from `set`, a RIC path set relative to the reference. */
  setPaths(set: PathSet | null): void {
    this.pathSet = set
    this.trailsAt = null
  }

  /**
   * Draw `craft`, another track's paths in the reference's RIC frame (metres), dashed in
   * each spacecraft's colour; null draws none.
   */
  setComparison(craft: Path[] | null): void {
    for (const { line } of this.comparison) {
      line.geometry.dispose()
      ;(line.material as THREE.Material).dispose()
      line.removeFromParent()
    }
    this.comparison = []
    if (!craft) return
    const p = new THREE.Vector3()
    craft.forEach((path, k) => {
      const count = path.t.length
      if (k === this.reference || count < 2) return
      const buffer = new Float32Array(count * 3)
      let extent = 1
      for (let i = 0; i < count; i++) {
        const q = vertex(path, i)
        scenePoint(q, p).toArray(buffer, i * 3)
        extent = Math.max(extent, norm(q))
      }
      const line = new THREE.Line(
        new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(buffer, 3)),
        new THREE.LineDashedMaterial({
          color: this.colorOf(k),
          transparent: true,
          opacity: 0.6,
          dashSize: extent / 60,
          gapSize: extent / 90,
        }),
      )
      line.computeLineDistances()
      line.frustumCulled = false
      this.scene.add(line)
      this.comparison.push({ k, line })
    })
    this.render()
  }

  /** Metres that span half a pixel at the orbit target, the finest the trails need. */
  tolerance(): number {
    const height = this.container.clientHeight || 1
    const distance = this.camera.position.distanceTo(this.controls.target)
    return (distance * Math.tan(((this.camera.fov / 2) * Math.PI) / 180)) / height
  }

  setHidden(indices: Iterable<number>): void {
    this.hidden = new Set(indices)
    this.trailsAt = null
  }

  setOptions(options: RicSceneOptions): void {
    if (options.trailSeconds !== this.options.trailSeconds || options.trails !== this.options.trails) this.trailsAt = null
    this.options = { ...options }
    this.grid.visible = options.grid
  }

  /** Frame the formation from the default viewpoint on the next update. */
  recenter(): void {
    this.framed = false
    this.limit = 0
  }

  /** Draw the formation at sim time `t`. */
  update(t: number): void {
    const track = this.track
    if (this.destroyed || !track || !track.holds(t)) return
    this.now = t
    const n = track.header.spacecraft.length
    const ref = Math.min(this.reference, n - 1)
    const shown = (k: number) => k === ref || !this.hidden.has(k)
    // Trail history follows time in steps of a second; the newest point joins each frame.
    if (this.trailsAt === null || Math.abs(t - this.trailsAt) >= 1) {
      this.rebuildTrails(track, ref, shown, t)
      this.trailsAt = t
    }
    const attr = this.markers.geometry.getAttribute('position') as THREE.BufferAttribute
    const p = new THREE.Vector3()
    let extent = 1
    for (let k = 0; k < n; k++) {
      const on = shown(k)
      const ric: Vec3 = k === ref ? [0, 0, 0] : relativeNow(track, ref, k, t).ric
      this.positions[k] = ric
      scenePoint(ric, p)
      // A hidden marker is drawn far behind the camera's far plane.
      if (on) attr.setXYZ(k, p.x, p.y, p.z)
      else attr.setXYZ(k, 1e12, 1e12, 1e12)
      this.labels[k].visible = on && this.options.labels
      this.labels[k].position.copy(p)
      const trail = this.trails[k]
      if (trail.visible) {
        // Only the newest vertex moves between rebuilds.
        const line = trail.geometry.getAttribute('position') as THREE.BufferAttribute
        line.setXYZ(line.count - 1, p.x, p.y, p.z)
        line.clearUpdateRanges()
        line.addUpdateRange((line.count - 1) * 3, 3)
        line.needsUpdate = true
      }
      if (on && k !== ref) extent = Math.max(extent, norm(ric))
    }
    for (const { k, line } of this.comparison) line.visible = shown(k)
    if (this.options.trails) extent = Math.max(extent, this.pathExtent)
    attr.needsUpdate = true
    this.markers.frustumCulled = false
    // Grow at once, shrink only well inside, so a formation near a step does not flip the scale.
    const limit = roundLimit(extent)
    if (!this.framed || limit > this.limit || limit < this.limit / 2) this.drawFrame(limit)
    if (!this.framed) {
      this.framed = true
      this.camera.position.set(0.55, 0.45, 0.7).normalize().multiplyScalar(limit * 3.2)
      this.controls.target.set(0, 0, 0)
      this.controls.update()
    }
    this.render()
  }

  /** Recompute every shown trail's history and load it into its line. */
  private rebuildTrails(track: Track, ref: number, shown: (k: number) => boolean, t: number): void {
    const n = track.header.spacecraft.length
    this.paths.clear()
    this.pathExtent = 1
    const p = new THREE.Vector3()
    for (let k = 0; k < n; k++) {
      const trail = this.trails[k]
      const from = Math.max(t - this.options.trailSeconds, track.start ?? t)
      const path = k !== ref && shown(k) ? relativeHistory(track, this.pathSet, ref, k, from, t) : null
      trail.visible = this.options.trails && !!path && path.length > 1
      if (!path) continue
      this.paths.set(k, path)
      const buffer = new Float32Array(path.length * 3)
      path.forEach((q, i) => {
        scenePoint(q.ric, p).toArray(buffer, i * 3)
        this.pathExtent = Math.max(this.pathExtent, norm(q.ric))
      })
      trail.geometry.dispose()
      trail.geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(buffer, 3))
    }
  }

  private colorOf(k: number): string {
    return this.colors[k % this.colors.length]
  }

  /** Match the canvas to the container; a hidden container keeps the last size. */
  private fit(): void {
    const width = this.container.clientWidth
    const height = this.container.clientHeight
    if (!width || !height) return
    this.renderer.setSize(width, height)
    this.labelRenderer.setSize(width, height)
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
    this.render()
  }

  private render(): void {
    if (this.destroyed || !this.container.clientWidth) return
    try {
      this.renderer.render(this.scene, this.camera)
      this.labelRenderer.render(this.scene, this.camera)
    } catch (error) {
      console.error(error)
      this.events.error(`The RIC view stopped drawing: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  /** Size the axes, ticks and grid to `limit` metres; materials persist, so no shader recompiles. */
  private drawFrame(limit: number): void {
    this.limit = limit
    this.camera.near = limit / 1000
    this.camera.far = limit * 1000
    this.camera.updateProjectionMatrix()
    this.controls.minDistance = limit / 200
    this.controls.maxDistance = limit * 50
    this.axes.scale.setScalar(limit)

    const ticks = niceTicks(-limit, limit, 8)
    const lo = ticks[0]
    const hi = ticks[ticks.length - 1]
    const vertices: number[] = []
    for (const v of ticks) {
      vertices.push(...scenePoint([0, v, lo]).toArray(), ...scenePoint([0, v, hi]).toArray())
      vertices.push(...scenePoint([0, lo, v]).toArray(), ...scenePoint([0, hi, v]).toArray())
    }
    this.grid.geometry.dispose()
    this.grid.geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3))
    this.grid.visible = this.options.grid

    // Distances along each axis, both directions, so the scale reads from any viewpoint.
    for (const tick of [...this.ticks.children]) tick.removeFromParent()
    for (const axis of AXES)
      for (const v of niceTicks(-limit, limit, 6)) {
        if (v === 0) continue
        const tick = label(tickLabel(v, limit), axis.color, false, 0.6)
        tick.position.copy(scenePoint([axis.ric[0] * v, axis.ric[1] * v, axis.ric[2] * v]))
        tick.center.set(-0.12, 0.5)
        this.ticks.add(tick)
      }
  }

  /** Arrows, dashed negative halves and names of the three axes, one unit long. */
  private buildAxes(): void {
    for (const axis of AXES) {
      const dir = scenePoint(axis.ric).normalize()
      this.axes.add(new THREE.ArrowHelper(dir, new THREE.Vector3(), 1, axis.color, 0.07, 0.03))
      const back = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), dir.clone().negate()]),
        new THREE.LineDashedMaterial({ color: axis.color, transparent: true, opacity: 0.4, dashSize: 0.025, gapSize: 0.025 }),
      )
      back.computeLineDistances()
      this.axes.add(back)
      const name = label(axis.label, axis.color, true)
      name.position.copy(dir.multiplyScalar(1.1))
      this.axes.add(name)
    }
  }

  // ---- picking ----------------------------------------------------------------------

  /** The point nearest the cursor within `PICK_PX`: current positions first, then trails. */
  private nearest(x: number, y: number): { index: number; point: RelPoint } | null {
    const track = this.track
    if (!track) return null
    const width = this.container.clientWidth
    const height = this.container.clientHeight
    const ref = Math.min(this.reference, track.header.spacecraft.length - 1)
    const v = new THREE.Vector3()
    let best: { index: number; point: RelPoint } | null = null
    let bestD = PICK_PX ** 2
    const consider = (index: number, point: RelPoint) => {
      scenePoint(point.ric, v).project(this.camera)
      if (v.z > 1) return
      const d = (((v.x + 1) / 2) * width - x) ** 2 + (((1 - v.y) / 2) * height - y) ** 2
      if (d < bestD) {
        bestD = d
        best = { index, point }
      }
    }
    this.positions.forEach((ric, k) => {
      if (k === ref || !this.hidden.has(k)) consider(k, { t: this.now, ric })
    })
    if (best || !this.options.trails) return best
    // Newest first, so a spacecraft holding station reads its latest sample.
    for (const [k, path] of this.paths) for (let i = path.length - 1; i >= 0; i--) consider(k, path[i])
    return best
  }

  private local(event: PointerEvent): { x: number; y: number } {
    const rect = this.renderer.domElement.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  private readonly onMove = (event: PointerEvent): void => {
    if (event.buttons) {
      this.events.hover(null)
      return
    }
    const { x, y } = this.local(event)
    const hit = this.nearest(x, y)
    this.renderer.domElement.style.cursor = hit ? 'pointer' : 'grab'
    this.events.hover(hit ? { ...hit, x, y } : null)
  }

  private readonly onLeave = (): void => this.events.hover(null)

  private readonly onDown = (event: PointerEvent): void => {
    this.pressedAt = this.local(event)
  }

  /** A click without a drag makes the spacecraft under the cursor the reference. */
  private readonly onUp = (event: PointerEvent): void => {
    const down = this.pressedAt
    this.pressedAt = null
    if (!down || event.button !== 0) return
    const { x, y } = this.local(event)
    if ((x - down.x) ** 2 + (y - down.y) ** 2 > 16) return
    const hit = this.nearest(x, y)
    if (hit) this.events.select(hit.index)
  }
}
