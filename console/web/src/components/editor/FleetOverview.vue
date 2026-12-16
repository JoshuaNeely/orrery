<script setup lang="ts">
import { Camera, Cpu, HardDrive, Plus, RadioTower, Rocket } from 'lucide-vue-next'
import { computed } from 'vue'
import { useBlockOps } from '@/composables/useBlockOps'
import { buildTree } from '@/schema/tree'
import { pathKey, useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import { keyIcon } from './icons'

const editor = useEditorStore()
const schema = useSchemaStore()
const ops = useBlockOps()

type Rec = Record<string, unknown>
const doc = computed(() => (editor.doc ?? {}) as Rec)
const list = (v: unknown): Rec[] => (Array.isArray(v) ? (v as Rec[]) : [])

const vehicles = computed(() =>
  list(doc.value.spacecraft).map((sc, index) => {
    const name = String(sc.name ?? `#${index + 1}`)
    const orbit = sc.orbit as Rec | undefined
    const hub = sc.hub as Rec | undefined
    const devices = [...list(sc.sensors), ...list(sc.effectors)].map((d) => String(d.type ?? '?'))
    const counts = new Map<string, number>()
    for (const d of devices) counts.set(d, (counts.get(d) ?? 0) + 1)
    const plan = editor.plan?.vehicles.find((v) => v.vehicle === name)
    return {
      index,
      name,
      orbit: orbit?.type ? String(orbit.type) : null,
      mass: typeof hub?.mass === 'number' ? hub.mass : null,
      devices: [...counts.entries()],
      cameras: list(doc.value.camera).filter((c) => c.parent === name),
      stores: list(doc.value.store).filter((s) => s.parent === name),
      stations: Array.isArray(sc.ground_stations) ? (sc.ground_stations as string[]) : [],
      plan,
      issues: editor.issuesByPath.within.get(pathKey(['spacecraft', index])) ?? 0,
    }
  }),
)

const spacecraftInfo = computed(() => {
  const root = schema.model!.root
  return schema.model!.fieldInfo('spacecraft', root.properties!.spacecraft, root)
})

const sections = computed(() =>
  schema.model ? buildTree(schema.model, editor.doc).filter((n) => n.path[0] !== 'spacecraft') : [],
)

const sim = computed(() => (doc.value.simulation ?? {}) as Rec)
const dt = computed(() => (sim.value.dt ?? {}) as Rec)
const world = computed(() => (doc.value.world ?? {}) as Rec)

const planTone: Record<string, string> = {
  current: 'badge-success',
  cached: 'badge-success',
  rebuild: 'badge-warning',
  build: 'badge-warning',
  blocked: 'badge-danger',
}
const planText: Record<string, string> = {
  current: 'firmware up to date',
  cached: 'firmware cached',
  rebuild: 'firmware rebuilds',
  build: 'first firmware build',
  blocked: 'firmware blocked',
}
</script>

<template>
  <div class="overview">
    <section class="facts card">
      <div>
        <span class="label">Simulation</span>
        <strong>{{ sim.name ?? 'Untitled' }}</strong>
      </div>
      <div>
        <span class="label">Duration</span>
        <strong class="mono">{{ sim.duration ?? '—' }} s</strong>
      </div>
      <div>
        <span class="label">Steps</span>
        <strong class="mono">dyn {{ dt.dynamics ?? '—' }} s · fsw {{ dt.fsw ?? '—' }} s</strong>
      </div>
      <div>
        <span class="label">Central body</span>
        <strong>{{ world.central_body ?? 'earth' }}</strong>
      </div>
      <button class="btn btn-sm" @click="editor.select(['simulation'])">Edit</button>
    </section>

    <div class="section-head">
      <h2>Fleet</h2>
      <span class="badge">{{ vehicles.length }}</span>
      <div class="spacer" />
      <button v-if="editor.writable" class="btn btn-sm" @click="ops.addToList(['spacecraft'], spacecraftInfo, null)">
        <Plus />Add spacecraft
      </button>
    </div>

    <div v-if="vehicles.length === 0" class="empty card">
      <Rocket />No spacecraft yet. A fleet needs at least one.
    </div>
    <div class="fleet">
      <article
        v-for="v in vehicles"
        :key="v.index"
        class="vehicle card"
        :class="{ bad: v.issues }"
        tabindex="0"
        @click="editor.select(['spacecraft', v.index])"
        @keydown.enter="editor.select(['spacecraft', v.index])"
      >
        <header>
          <Rocket class="rocket" />
          <h3 class="mono">{{ v.name }}</h3>
          <span v-if="v.issues" class="badge badge-danger">{{ v.issues }}</span>
        </header>
        <dl>
          <div><dt>orbit</dt><dd class="mono">{{ v.orbit ?? '—' }}</dd></div>
          <div><dt>mass</dt><dd class="mono">{{ v.mass !== null ? `${v.mass} kg` : '—' }}</dd></div>
        </dl>
        <div class="chips">
          <span v-for="[type, n] in v.devices" :key="type" class="badge mono">{{ type }}{{ n > 1 ? ` ×${n}` : '' }}</span>
          <span v-for="c in v.cameras" :key="`c${c.camera_id}`" class="badge badge-teal"><Camera />cam {{ c.camera_id ?? 1 }}</span>
          <span v-for="(_, i) in v.stores" :key="`s${i}`" class="badge"><HardDrive />store</span>
          <span v-for="s in v.stations" :key="`g${s}`" class="badge"><RadioTower />{{ s }}</span>
        </div>
        <footer v-if="v.plan">
          <span class="badge" :class="planTone[v.plan.status]"><Cpu />{{ planText[v.plan.status] }}</span>
          <span class="faint apps mono">{{ v.plan.apps.join(' · ') }}</span>
        </footer>
      </article>
    </div>

    <div class="section-head">
      <h2>Sections</h2>
    </div>
    <div class="sections">
      <button
        v-for="s in sections"
        :key="String(s.path[0])"
        class="section card"
        :class="{ absent: !s.present }"
        @click="editor.select(s.path)"
      >
        <component :is="keyIcon(String(s.path[0]))" class="section-icon" />
        <span class="section-label">{{ s.label }}</span>
        <span v-if="s.kind === 'list'" class="faint">{{ s.children.length }}</span>
        <span v-else-if="!s.present" class="faint">not set</span>
        <span
          v-if="editor.issuesByPath.within.get(pathKey(s.path))"
          class="badge badge-danger"
        >{{ editor.issuesByPath.within.get(pathKey(s.path)) }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.overview {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  max-width: 1200px;
}
.facts {
  display: flex;
  align-items: center;
  gap: var(--space-6);
  padding: var(--space-4) var(--space-5);
}
.facts > div {
  display: flex;
  flex-direction: column;
}
.facts .btn {
  margin-left: auto;
}
.section-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-top: var(--space-3);
}
.spacer {
  flex: 1;
}
.fleet {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: var(--space-3);
}
.vehicle {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4);
  cursor: pointer;
  transition: border-color var(--transition);
}
.vehicle:hover,
.vehicle:focus-visible {
  border-color: var(--accent);
  outline: none;
}
.vehicle.bad {
  border-color: var(--danger);
}
.vehicle header {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.vehicle h3 {
  flex: 1;
  font-size: 15px;
}
.rocket {
  width: 18px;
  height: 18px;
  color: var(--accent);
}
dl {
  display: flex;
  gap: var(--space-5);
  margin: 0;
}
dl div {
  display: flex;
  gap: 6px;
}
dt {
  color: var(--text-faint);
}
dd {
  margin: 0;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.vehicle footer {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border);
}
.apps {
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sections {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: var(--space-2);
}
.section {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  height: 44px;
  padding: 0 var(--space-3);
  color: var(--text);
  font: inherit;
  cursor: pointer;
  text-align: left;
}
.section:hover {
  border-color: var(--border-strong);
  background: var(--surface-hover);
}
.section.absent {
  border-style: dashed;
  background: transparent;
  color: var(--text-muted);
}
.section-icon {
  width: 16px;
  height: 16px;
  color: var(--accent);
}
.absent .section-icon {
  color: var(--text-faint);
}
.section-label {
  flex: 1;
}
</style>
