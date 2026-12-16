/**
 * A 3D view of the formation in one spacecraft's RIC frame, with no Earth: the reference at
 * the origin, the others where they are relative to it, their trails, axes and a grid.
 *
 * Local axes are x in-track, y cross-track and z radial, so up on screen is away from Earth.
 * The frame sits far from Cesium's Earth, whose camera code assumes an ellipsoid at the origin.
 */
import * as Cesium from 'cesium'
import 'cesium/Build/Cesium/Widgets/CesiumWidget/CesiumWidget.css'
import { norm, type Vec3 } from './math'
import { niceTicks, relativeHistory, relativeNow, roundLimit, tickLabel, type RelPoint } from './relative'
import type { Track } from './track'

;(window as unknown as { CESIUM_BASE_URL: string }).CESIUM_BASE_URL = '/cesium/'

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

interface Picked {
  kind: 'craft' | 'trail'
  index: number
}

const ORIGIN = new Cesium.Cartesian3(0, 0, 4.0e7)
const TRANSFORM = Cesium.Matrix4.fromTranslation(ORIGIN)
const AXES: { label: string; color: string; dir: Vec3 }[] = [
  { label: 'R', color: '#ff6b7a', dir: [0, 0, 1] },
  { label: 'I', color: '#7ee787', dir: [1, 0, 0] },
  { label: 'C', color: '#5fb3ff', dir: [0, 1, 0] },
]
const color = (css: string, alpha = 1) => Cesium.Color.fromCssColorString(css).withAlpha(alpha)

/** A RIC vector `[R, I, C]` as a world position. */
function world(ric: Vec3): Cesium.Cartesian3 {
  return new Cesium.Cartesian3(ORIGIN.x + ric[1], ORIGIN.y + ric[2], ORIGIN.z + ric[0])
}

/** A local `[x, y, z]` (in-track, cross-track, radial) as a world position. */
function local(v: Vec3): Cesium.Cartesian3 {
  return new Cesium.Cartesian3(ORIGIN.x + v[0], ORIGIN.y + v[1], ORIGIN.z + v[2])
}

export class RicScene {
  private readonly widget: Cesium.CesiumWidget
  private readonly scene: Cesium.Scene
  private readonly points: Cesium.PointPrimitiveCollection
  private readonly lines: Cesium.PolylineCollection
  private readonly frameLines: Cesium.PolylineCollection
  private readonly labels: Cesium.LabelCollection
  private readonly handler: Cesium.ScreenSpaceEventHandler
  private track: Track | null = null
  private options: RicSceneOptions
  private reference = 0
  private hidden = new Set<number>()
  private colors: string[]
  private craft: Cesium.PointPrimitive[] = []
  private craftLabels: Cesium.Label[] = []
  private trails: Cesium.Polyline[] = []
  private paths = new Map<number, RelPoint[]>()
  private trailsAt: number | null = null
  private axisLabels: Cesium.Label[] = []
  /** The sim time last drawn. */
  private now = 0
  private limit = 0
  private framed = false
  private destroyed = false

  constructor(
    container: HTMLElement,
    options: RicSceneOptions,
    colors: string[],
    private readonly events: {
      select: (index: number) => void
      hover: (hover: RicHover | null) => void
      error: (message: string) => void
    },
  ) {
    this.options = { ...options }
    this.colors = colors
    this.widget = new Cesium.CesiumWidget(container, {
      globe: false,
      skyBox: false,
      skyAtmosphere: false,
      baseLayer: false,
      requestRenderMode: true,
      maximumRenderTimeChange: Number.POSITIVE_INFINITY,
      shouldAnimate: false,
      useBrowserRecommendedResolution: true,
      showRenderLoopErrors: false,
    })
    this.scene = this.widget.scene
    const scene = this.scene
    scene.renderError.addEventListener((_: Cesium.Scene, error: unknown) => {
      this.events.error(`The RIC view stopped drawing: ${error instanceof Error ? error.message : String(error)}`)
    })
    scene.backgroundColor = Cesium.Color.fromCssColorString('#05070b')
    if (scene.sun) scene.sun.show = false
    if (scene.moon) scene.moon.show = false
    scene.fog.enabled = false
    scene.screenSpaceCameraController.minimumZoomDistance = 0.5
    scene.screenSpaceCameraController.maximumZoomDistance = 2e7
    this.frameLines = scene.primitives.add(new Cesium.PolylineCollection())
    this.lines = scene.primitives.add(new Cesium.PolylineCollection())
    this.points = scene.primitives.add(new Cesium.PointPrimitiveCollection())
    this.labels = scene.primitives.add(new Cesium.LabelCollection())
    this.handler = new Cesium.ScreenSpaceEventHandler(scene.canvas)
    this.handler.setInputAction((e: Cesium.ScreenSpaceEventHandler.PositionedEvent) => {
      const picked = this.pick(e.position)
      if (picked) this.events.select(picked.index)
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK)
    this.handler.setInputAction((e: Cesium.ScreenSpaceEventHandler.MotionEvent) => {
      this.events.hover(this.hoverAt(e.endPosition))
    }, Cesium.ScreenSpaceEventType.MOUSE_MOVE)
  }

  destroy(): void {
    if (this.destroyed) return
    this.destroyed = true
    this.handler.destroy()
    this.widget.destroy()
  }

  setTrack(track: Track): void {
    this.track = track
    this.points.removeAll()
    this.lines.removeAll()
    this.labels.removeAll()
    const font = '500 12px Inter, system-ui, sans-serif'
    const n = track.header.spacecraft.length
    this.craft = Array.from({ length: n }, (_, k) =>
      this.points.add({
        pixelSize: 9,
        color: color(this.colors[k % this.colors.length]),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 2,
        id: { kind: 'craft', index: k } satisfies Picked,
      }),
    )
    this.craftLabels = track.header.spacecraft.map((name, k) =>
      this.labels.add({
        position: ORIGIN,
        text: name,
        font,
        fillColor: color(this.colors[k % this.colors.length]),
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        pixelOffset: new Cesium.Cartesian2(10, -10),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
        id: { kind: 'craft', index: k } satisfies Picked,
      }),
    )
    this.trails = Array.from({ length: n }, (_, k) =>
      this.lines.add({
        width: 1.8,
        material: Cesium.Material.fromType('Color', { color: color(this.colors[k % this.colors.length], 0.8) }),
        id: { kind: 'trail', index: k } satisfies Picked,
      }),
    )
    this.paths.clear()
    this.trailsAt = null
    this.framed = false
  }

  setReference(index: number): void {
    if (index === this.reference) return
    this.reference = index
    this.paths.clear()
    this.trailsAt = null
    this.framed = false
  }

  setHidden(indices: Iterable<number>): void {
    this.hidden = new Set(indices)
    this.trailsAt = null
  }

  setOptions(options: RicSceneOptions): void {
    if (options.trailSeconds !== this.options.trailSeconds) this.trailsAt = null
    this.options = { ...options }
    this.limit = 0
  }

  /** Frame the formation from the default viewpoint on the next update. */
  recenter(): void {
    this.framed = false
  }

  /** Draw the formation at sim time `t` and render one frame. */
  update(t: number): void {
    const track = this.track
    if (this.destroyed || !track || !track.samples.length) return
    this.now = t
    const ref = Math.min(this.reference, track.header.spacecraft.length - 1)
    const shown = (k: number) => k === ref || !this.hidden.has(k)
    // Trails cost a frame-change per sample, so they follow time in steps of half a period.
    const stale = this.trailsAt === null || Math.abs(t - this.trailsAt) >= track.header.period_s / 2
    if (stale) {
      this.paths.clear()
      track.header.spacecraft.forEach((_, k) => {
        if (k !== ref && shown(k)) this.paths.set(k, relativeHistory(track, ref, k, t - this.options.trailSeconds, t))
      })
      this.trailsAt = t
    }
    let extent = 1
    track.header.spacecraft.forEach((_, k) => {
      const on = shown(k)
      const ric: Vec3 = k === ref ? [0, 0, 0] : relativeNow(track, ref, k, t).ric
      const point = this.craft[k]
      point.show = on
      point.position = world(ric)
      point.pixelSize = k === ref ? 12 : 9
      point.outlineColor = k === ref ? Cesium.Color.WHITE : Cesium.Color.BLACK
      this.craftLabels[k].show = on && this.options.labels
      this.craftLabels[k].position = world(ric)
      const path = this.paths.get(k)
      const trail = this.trails[k]
      trail.show = on && this.options.trails && !!path && path.length > 1
      if (trail.show && path) trail.positions = [...path.slice(0, -1).map((p) => world(p.ric)), world(ric)]
      if (on && k !== ref) {
        extent = Math.max(extent, norm(ric))
        if (this.options.trails && path) for (const p of path) extent = Math.max(extent, norm(p.ric))
      }
    })
    const limit = roundLimit(extent)
    if (limit !== this.limit) this.drawFrame(limit)
    if (!this.framed) {
      this.framed = true
      this.scene.camera.lookAtTransform(TRANSFORM, new Cesium.HeadingPitchRange(Math.PI / 2 - 0.6, -0.5, limit * 3.2))
    }
    this.scene.requestRender()
  }

  /** Axes and the in-track/cross-track grid, sized to `limit` metres. */
  private drawFrame(limit: number): void {
    this.limit = limit
    this.frameLines.removeAll()
    for (const l of this.axisLabels) this.labels.remove(l)
    this.axisLabels = []
    if (this.options.grid) {
      const ticks = niceTicks(-limit, limit, 8)
      const lo = ticks[0]
      const hi = ticks[ticks.length - 1]
      const grid = Cesium.Material.fromType('Color', { color: color('#a8d8ff', 0.12) })
      for (const v of ticks) {
        this.frameLines.add({ positions: [local([v, lo, 0]), local([v, hi, 0])], width: 1, material: grid })
        this.frameLines.add({ positions: [local([lo, v, 0]), local([hi, v, 0])], width: 1, material: grid })
      }
      const step = ticks.length > 1 ? ticks[1] - ticks[0] : limit
      this.axisLabels.push(
        this.labels.add({
          position: local([hi, lo, 0]),
          text: `grid ${tickLabel(step, limit)}`,
          font: '11px Inter, system-ui, sans-serif',
          fillColor: color('#a8d8ff', 0.55),
          horizontalOrigin: Cesium.HorizontalOrigin.RIGHT,
          pixelOffset: new Cesium.Cartesian2(0, 14),
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        }),
      )
    }
    for (const axis of AXES) {
      const tip: Vec3 = [axis.dir[0] * limit, axis.dir[1] * limit, axis.dir[2] * limit]
      this.frameLines.add({
        positions: [local([0, 0, 0]), local(tip)],
        width: 6,
        material: Cesium.Material.fromType('PolylineArrow', { color: color(axis.color, 0.85) }),
      })
      this.frameLines.add({
        positions: [local([0, 0, 0]), local([-tip[0], -tip[1], -tip[2]])],
        width: 1.2,
        material: Cesium.Material.fromType('PolylineDash', { color: color(axis.color, 0.35), dashLength: 10 }),
      })
      this.axisLabels.push(
        this.labels.add({
          position: local([tip[0] * 1.08, tip[1] * 1.08, tip[2] * 1.08]),
          text: axis.label,
          font: '600 13px Inter, system-ui, sans-serif',
          fillColor: color(axis.color),
          outlineColor: Cesium.Color.BLACK,
          outlineWidth: 3,
          style: Cesium.LabelStyle.FILL_AND_OUTLINE,
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        }),
      )
    }
  }

  private pick(position: Cesium.Cartesian2): Picked | null {
    const picked = this.scene.pick(position, 6, 6) as { id?: Picked } | undefined
    return picked?.id?.kind ? picked.id : null
  }

  /** The current point or nearest trail point under the cursor. */
  private hoverAt(position: Cesium.Cartesian2): RicHover | null {
    const picked = this.pick(position)
    const track = this.track
    if (!picked || !track) return null
    const t = this.now
    if (picked.kind === 'craft') {
      const ric: Vec3 = picked.index === this.reference ? [0, 0, 0] : relativeNow(track, this.reference, picked.index, t).ric
      return { index: picked.index, point: { t, ric }, x: position.x, y: position.y }
    }
    let best: RelPoint | null = null
    let bestD = Number.POSITIVE_INFINITY
    for (const p of this.paths.get(picked.index) ?? []) {
      const screen = Cesium.SceneTransforms.worldToWindowCoordinates(this.scene, world(p.ric))
      if (!screen) continue
      const d = (screen.x - position.x) ** 2 + (screen.y - position.y) ** 2
      if (d < bestD) {
        bestD = d
        best = p
      }
    }
    return best ? { index: picked.index, point: best, x: position.x, y: position.y } : null
  }
}
