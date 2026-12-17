import {
  Antenna,
  Box,
  Camera,
  CircleDot,
  Cog,
  Compass,
  Cpu,
  Database,
  Dices,
  Eye,
  FileText,
  Flame,
  Globe,
  HardDrive,
  Layers,
  ListOrdered,
  Link,
  Orbit,
  Puzzle,
  RadioTower,
  Rocket,
  Satellite,
  Sun,
  Thermometer,
  Timer,
  Users,
  Wind,
  Zap,
} from 'lucide-vue-next'
import type { Component } from 'vue'
import type { TreeNode } from '@/schema/tree'

const BY_KEY: Record<string, Component> = {
  simulation: Timer,
  world: Globe,
  environment: Wind,
  spacecraft: Satellite,
  ground_station: RadioTower,
  comm_links: Link,
  formations: Users,
  logging: FileText,
  visualization: Eye,
  camera: Camera,
  store: HardDrive,
  downlinks: Database,
  monte_carlo: Dices,
  modules: Puzzle,
  sensors: Compass,
  effectors: Cog,
  disturbances: Wind,
  fsw: Cpu,
  hub: Box,
  orbit: Orbit,
  attitude: Compass,
  link: Antenna,
  power: Zap,
  thermal: Thermometer,
  hinge: Layers,
  css_constellations: Sun,
  events: ListOrdered,
}

const BY_TYPE: Record<string, Component> = {
  thrusters: Flame,
  reactionWheels: Cog,
  starTracker: Sun,
  camera: Camera,
  gpsReceiver: Satellite,
  imuSensor: Compass,
}

/** The icon for an outline node: by its union tag, then by the key that holds it. */
export function sectionIcon(node: TreeNode): Component {
  if (node.detail && BY_TYPE[node.detail]) return BY_TYPE[node.detail]
  const section = [...node.path].reverse().find((p): p is string => typeof p === 'string') ?? ''
  if (node.kind === 'item' && section === 'spacecraft') return Rocket
  return BY_KEY[section] ?? CircleDot
}

export function keyIcon(key: string): Component {
  return BY_KEY[key] ?? CircleDot
}
