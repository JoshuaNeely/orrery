/** Vector, rotation and orbit-frame math for the Visualize views; no rendering library involved. */

export type Vec3 = [number, number, number]
/** A 3x3 matrix in row-major order. */
export type Mat3 = number[]
/** A unit quaternion, scalar first. */
export type Quat = [number, number, number, number]

export const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
export const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
export const scale = (a: Vec3, k: number): Vec3 => [a[0] * k, a[1] * k, a[2] * k]
export const dot = (a: Vec3, b: Vec3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
export const norm = (a: Vec3): number => Math.hypot(a[0], a[1], a[2])
export const cross = (a: Vec3, b: Vec3): Vec3 => [
  a[1] * b[2] - a[2] * b[1],
  a[2] * b[0] - a[0] * b[2],
  a[0] * b[1] - a[1] * b[0],
]

export function normalize(a: Vec3): Vec3 {
  const n = norm(a)
  return n > 0 ? scale(a, 1 / n) : [0, 0, 0]
}

/** `m · v` for a row-major `m`. */
export function apply(m: Mat3, v: Vec3): Vec3 {
  return [
    m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
    m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
    m[6] * v[0] + m[7] * v[1] + m[8] * v[2],
  ]
}

/** `mᵀ · v` for a row-major `m`. */
export function applyT(m: Mat3, v: Vec3): Vec3 {
  return [
    m[0] * v[0] + m[3] * v[1] + m[6] * v[2],
    m[1] * v[0] + m[4] * v[1] + m[7] * v[2],
    m[2] * v[0] + m[5] * v[1] + m[8] * v[2],
  ]
}

/** Rows of `m` made orthonormal (Gram-Schmidt), for an interpolated rotation. */
export function orthonormalize(m: Mat3): Mat3 {
  const r0 = normalize([m[0], m[1], m[2]])
  const r1raw: Vec3 = [m[3], m[4], m[5]]
  const r1 = normalize(sub(r1raw, scale(r0, dot(r0, r1raw))))
  const r2 = cross(r0, r1)
  return [...r0, ...r1, ...r2]
}

/** The rotation between `a` and `b` at fraction `f`, as an orthonormal matrix. */
export function lerpRotation(a: Mat3, b: Mat3, f: number): Mat3 {
  return orthonormalize(a.map((x, i) => x + (b[i] - x) * f))
}

/** Cubic Hermite position at `t` from positions and velocities at `t0` and `t1`. */
export function hermite(t0: number, p0: Vec3, v0: Vec3, t1: number, p1: Vec3, v1: Vec3, t: number): Vec3 {
  const h = t1 - t0
  if (h <= 0) return [...p0]
  const s = (t - t0) / h
  const s2 = s * s
  const s3 = s2 * s
  const h00 = 2 * s3 - 3 * s2 + 1
  const h10 = s3 - 2 * s2 + s
  const h01 = -2 * s3 + 3 * s2
  const h11 = s3 - s2
  return [0, 1, 2].map((i) => h00 * p0[i] + h10 * h * v0[i] + h01 * p1[i] + h11 * h * v1[i]) as Vec3
}

/** The derivative of {@link hermite}: the interpolated velocity. */
export function hermiteVelocity(t0: number, p0: Vec3, v0: Vec3, t1: number, p1: Vec3, v1: Vec3, t: number): Vec3 {
  const h = t1 - t0
  if (h <= 0) return [...v0]
  const s = (t - t0) / h
  const s2 = s * s
  const d00 = (6 * s2 - 6 * s) / h
  const d10 = 3 * s2 - 4 * s + 1
  const d01 = (-6 * s2 + 6 * s) / h
  const d11 = 3 * s2 - 2 * s
  return [0, 1, 2].map((i) => d00 * p0[i] + d10 * v0[i] + d01 * p1[i] + d11 * v1[i]) as Vec3
}

/** Radial, in-track and cross-track unit vectors of the orbit at `r`, `v` (Hill frame). */
export interface RicBasis {
  r: Vec3
  i: Vec3
  c: Vec3
}

export function ricBasis(r: Vec3, v: Vec3): RicBasis {
  const rhat = normalize(r)
  const chat = normalize(cross(r, v))
  return { r: rhat, i: cross(chat, rhat), c: chat }
}

/** Components of `d` along the RIC axes. */
export const toRic = (b: RicBasis, d: Vec3): Vec3 => [dot(d, b.r), dot(d, b.i), dot(d, b.c)]

/** The vector whose RIC components are `ric`. */
export const fromRic = (b: RicBasis, ric: Vec3): Vec3 =>
  add(add(scale(b.r, ric[0]), scale(b.i, ric[1])), scale(b.c, ric[2]))

/** Quaternion of a modified Rodrigues parameter set. */
export function mrpToQuat(s: Vec3): Quat {
  const s2 = dot(s, s)
  const d = 1 + s2
  return [(1 - s2) / d, (2 * s[0]) / d, (2 * s[1]) / d, (2 * s[2]) / d]
}

/** Spherical interpolation between unit quaternions on the shorter arc. */
export function slerp(a: Quat, b: Quat, f: number): Quat {
  let cos = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
  const target: Quat = cos < 0 ? [-b[0], -b[1], -b[2], -b[3]] : [...b]
  cos = Math.abs(cos)
  if (cos > 0.9995) {
    const q = a.map((x, i) => x + (target[i] - x) * f) as Quat
    const n = Math.hypot(...q)
    return q.map((x) => x / n) as Quat
  }
  const theta = Math.acos(cos)
  const sin = Math.sin(theta)
  const wa = Math.sin((1 - f) * theta) / sin
  const wb = Math.sin(f * theta) / sin
  return a.map((x, i) => wa * x + wb * target[i]) as Quat
}

/** The direction cosine matrix [BN] of a quaternion (maps frame N vectors into B). */
export function quatToDcm(q: Quat): Mat3 {
  const [b0, b1, b2, b3] = q
  return [
    b0 * b0 + b1 * b1 - b2 * b2 - b3 * b3,
    2 * (b1 * b2 + b0 * b3),
    2 * (b1 * b3 - b0 * b2),
    2 * (b1 * b2 - b0 * b3),
    b0 * b0 - b1 * b1 + b2 * b2 - b3 * b3,
    2 * (b2 * b3 + b0 * b1),
    2 * (b1 * b3 + b0 * b2),
    2 * (b2 * b3 - b0 * b1),
    b0 * b0 - b1 * b1 - b2 * b2 + b3 * b3,
  ]
}

const WGS84_A = 6378137.0
const WGS84_E2 = 6.69437999014e-3

/** Geodetic latitude and longitude [deg] and height [m] of an Earth-fixed position (WGS84). */
export function geodetic(p: Vec3): { lat: number; lon: number; alt: number } {
  const lon = Math.atan2(p[1], p[0])
  const rho = Math.hypot(p[0], p[1])
  let lat = Math.atan2(p[2], rho * (1 - WGS84_E2))
  let alt = 0
  for (let k = 0; k < 6; k++) {
    const sin = Math.sin(lat)
    const n = WGS84_A / Math.sqrt(1 - WGS84_E2 * sin * sin)
    alt = Math.abs(Math.cos(lat)) > 1e-6 ? rho / Math.cos(lat) - n : Math.abs(p[2]) - n * (1 - WGS84_E2)
    lat = Math.atan2(p[2], rho * (1 - (WGS84_E2 * n) / (n + alt)))
  }
  return { lat: (lat * 180) / Math.PI, lon: (lon * 180) / Math.PI, alt }
}

/** A `[lon, lat]` line cut where it crosses ±180° or runs along a pole, the seams of the map data. */
export function splitAtSeams(line: number[][]): number[][][] {
  const out: number[][][] = []
  let part: number[][] = []
  line.forEach((p, i) => {
    const prev = line[i - 1]
    const seam = prev && (Math.abs(p[0] - prev[0]) > 180 || (Math.abs(p[1]) > 89.9 && Math.abs(prev[1]) > 89.9))
    if (seam) {
      if (part.length > 1) out.push(part)
      part = []
    }
    part.push(p)
  })
  if (part.length > 1) out.push(part)
  return out
}

/** A `[lon, lat]` line with points added so no segment spans more than `maxDeg` degrees. */
export function densify(line: number[][], maxDeg = 1): number[][] {
  const out: number[][] = []
  line.forEach(([lon, lat], i) => {
    if (i > 0) {
      const [lon0, lat0] = line[i - 1]
      const steps = Math.ceil(Math.max(Math.abs(lon - lon0), Math.abs(lat - lat0)) / maxDeg)
      for (let s = 1; s < steps; s++) out.push([lon0 + ((lon - lon0) * s) / steps, lat0 + ((lat - lat0) * s) / steps])
    }
    out.push([lon, lat])
  })
  return out
}
