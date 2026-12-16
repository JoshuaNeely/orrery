<script setup lang="ts">
import { ChevronRight, Plus } from 'lucide-vue-next'
import { computed } from 'vue'
import type { DocPath } from '@/api/types'
import { useBlockOps } from '@/composables/useBlockOps'
import { getAt, itemLabel, type FieldInfo, type JsonSchema } from '@/schema/model'
import { isBlockField } from '@/schema/tree'
import { pathKey, useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import AddMenu from './AddMenu.vue'
import SchemaField from './SchemaField.vue'
import { keyIcon } from './icons'

const props = defineProps<{ path: DocPath; node: JsonSchema; value: unknown; readonly: boolean }>()

const editor = useEditorStore()
const schema = useSchemaStore()
const ops = useBlockOps()

const record = computed(() => (props.value ?? {}) as Record<string, unknown>)
const discriminator = computed(() => schema.model!.discriminatorOf(props.node))
const fields = computed(() => schema.model!.fields(props.node, discriminator.value))

const leaves = computed(() => fields.value.filter((f) => schema.model!.isLeaf(f) && f.kind !== 'map'))
const maps = computed(() => fields.value.filter((f) => f.kind === 'map'))
const groups = computed(() =>
  fields.value.filter((f) => f.kind === 'object' && !isBlockField(schema.model!, f)),
)
const blocks = computed(() => fields.value.filter((f) => isBlockField(schema.model!, f)))

function childPath(info: FieldInfo, ...rest: DocPath): DocPath {
  return [...props.path, info.key, ...rest]
}

function groupFields(info: FieldInfo): FieldInfo[] {
  return schema.model!.fields(info.node)
}

function listItems(info: FieldInfo): unknown[] {
  const v = record.value[info.key]
  return Array.isArray(v) ? v : []
}

function issueCount(p: DocPath): number {
  return editor.issuesByPath.within.get(pathKey(p)) ?? 0
}

function variantOf(info: FieldInfo): string | null {
  const v = record.value[info.key] as Record<string, unknown> | undefined
  const tag = info.discriminator && v ? v[info.discriminator] : null
  return typeof tag === 'string' ? tag : null
}

function wakes(info: FieldInfo): string[] {
  return [...new Set(info.variants.flatMap((v) => schema.appsFor(v.tag)))]
}

/** The union this object is a branch of, when its key holds a union (an orbit's type). */
const unionInfo = computed<FieldInfo | null>(() => {
  const key = props.path.at(-1)
  if (typeof key !== 'string') return null
  const parent = schema.model!.nodeAt(props.path.slice(0, -1), editor.doc)
  const prop = parent?.properties?.[key]
  if (!parent || !prop) return null
  const info = schema.model!.fieldInfo(key, prop, parent)
  return info.kind === 'union' ? info : null
})
const currentVariant = computed(() => {
  const d = unionInfo.value?.discriminator
  const tag = d ? record.value[d] : null
  return typeof tag === 'string' ? tag : null
})

function switchVariant(tag: string): void {
  if (!unionInfo.value || tag === currentVariant.value) return
  const ok = window.confirm(`Switch to ${tag}? The fields of ${currentVariant.value ?? 'the current form'} are replaced.`)
  if (ok) void ops.setVariant(props.path, unionInfo.value, tag)
}

function itemTag(info: FieldInfo, item: unknown): string | null {
  const tag = info.discriminator ? (item as Record<string, unknown>)?.[info.discriminator] : null
  return typeof tag === 'string' ? tag : null
}
</script>

<template>
  <div class="panel">
    <div v-if="unionInfo" class="variants" role="radiogroup" :aria-label="`${unionInfo.label} form`">
      <button
        v-for="v in unionInfo.variants"
        :key="v.tag"
        role="radio"
        class="variant"
        :class="{ on: v.tag === currentVariant }"
        :aria-checked="v.tag === currentVariant"
        :disabled="readonly"
        :title="v.summary"
        @click="switchVariant(v.tag)"
      >
        {{ v.tag }}
      </button>
    </div>

    <div v-if="leaves.length" class="grid">
      <SchemaField
        v-for="f in leaves"
        :key="f.key"
        :info="f"
        :path="childPath(f)"
        :value="record[f.key]"
        :owner="node.title"
        :readonly="readonly"
      />
    </div>

    <fieldset v-for="g in groups" :key="g.key" class="group">
      <legend>
        <component :is="keyIcon(g.key)" />
        {{ g.label }}
        <span v-if="record[g.key] === undefined" class="faint unset">defaults</span>
      </legend>
      <p v-if="g.doc" class="group-doc faint">{{ g.doc }}</p>
      <div class="grid">
        <SchemaField
          v-for="f in groupFields(g)"
          :key="f.key"
          :info="f"
          :path="childPath(g, f.key)"
          :value="getAt(record[g.key], [f.key])"
          :owner="g.node.title"
          :readonly="readonly"
        />
      </div>
    </fieldset>

    <div v-if="maps.length" class="grid">
      <SchemaField
        v-for="f in maps"
        :key="f.key"
        :info="f"
        :path="childPath(f)"
        :value="record[f.key]"
        :owner="node.title"
        :readonly="readonly"
      />
    </div>

    <template v-if="blocks.length">
      <div class="panel-title blocks-title">Components</div>
      <div class="blocks">
        <article
          v-for="b in blocks"
          :key="b.key"
          class="block card"
          :class="{ absent: record[b.key] === undefined, bad: issueCount(childPath(b)) }"
        >
          <header>
            <component :is="keyIcon(b.key)" class="block-icon" />
            <h3>{{ b.label }}</h3>
            <span v-if="b.kind === 'union' && variantOf(b)" class="badge badge-accent mono">{{ variantOf(b) }}</span>
            <span v-if="b.kind === 'list'" class="faint">{{ listItems(b).length }}</span>
            <span v-if="issueCount(childPath(b))" class="badge badge-danger">{{ issueCount(childPath(b)) }}</span>
          </header>
          <p v-if="b.doc" class="block-doc faint">{{ b.doc }}</p>

          <template v-if="b.kind === 'list'">
            <div v-if="listItems(b).length" class="items">
              <button
                v-for="(item, i) in listItems(b)"
                :key="i"
                class="item"
                :class="{ bad: issueCount(childPath(b, i)) }"
                @click="editor.select(childPath(b, i))"
              >
                <span class="mono">{{ itemLabel(b.key, item, i) }}</span>
                <span v-if="itemTag(b, item) && itemTag(b, item) !== itemLabel(b.key, item, i)" class="faint">
                  {{ itemTag(b, item) }}
                </span>
              </button>
            </div>
            <div class="block-actions">
              <AddMenu
                v-if="!readonly"
                :label="`Add ${b.variants.length ? '' : 'item'}`.trim()"
                :variants="b.variants"
                :wakes="wakes(b)"
                @pick="(tag) => ops.addToList(childPath(b), b, tag)"
              />
              <button v-if="listItems(b).length" class="btn btn-ghost btn-sm" @click="editor.select(childPath(b))">
                Manage<ChevronRight />
              </button>
            </div>
          </template>

          <template v-else>
            <div class="block-actions">
              <button v-if="record[b.key] !== undefined" class="btn btn-sm" @click="editor.select(childPath(b))">
                Open<ChevronRight />
              </button>
              <template v-else-if="!readonly">
                <AddMenu
                  v-if="b.kind === 'union'"
                  label="Add"
                  :variants="b.variants"
                  @pick="(tag) => ops.addObject(childPath(b), b, tag ?? undefined)"
                />
                <button v-else class="btn btn-sm" @click="ops.addObject(childPath(b), b)"><Plus />Add</button>
              </template>
            </div>
          </template>
        </article>
      </div>
    </template>

    <div v-if="!leaves.length && !groups.length && !blocks.length && !maps.length" class="empty">
      Nothing to set here.
    </div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-5);
  max-width: 1100px;
}
.variants {
  display: inline-flex;
  align-self: flex-start;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
}
.variant {
  height: 28px;
  padding: 0 var(--space-4);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-muted);
  font: inherit;
  font-family: var(--font-mono);
  font-size: 13px;
  cursor: pointer;
}
.variant.on {
  background: var(--accent-soft);
  color: var(--accent-strong);
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: var(--space-4) var(--space-4);
}
.group {
  margin: 0;
  padding: var(--space-3) var(--space-4) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}
legend {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 6px;
  font-weight: 600;
  font-size: 13px;
}
legend svg {
  width: 14px;
  height: 14px;
  color: var(--text-faint);
}
.unset {
  font-weight: 400;
  font-size: 12px;
}
.group-doc {
  margin: 0 0 var(--space-3);
  font-size: 12px;
}
.blocks-title {
  margin-bottom: calc(-1 * var(--space-2));
}
.blocks {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: var(--space-3);
}
.block {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
}
.block.absent {
  border-style: dashed;
  background: transparent;
}
.block.bad {
  border-color: var(--danger);
}
.block header {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.block h3 {
  flex: 1;
}
.block-icon {
  width: 16px;
  height: 16px;
  color: var(--accent);
}
.absent .block-icon {
  color: var(--text-faint);
}
.block-doc {
  margin: 0;
  font-size: 12px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.items {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.item:hover {
  border-color: var(--accent);
}
.item.bad {
  border-color: var(--danger);
}
.block-actions {
  display: flex;
  gap: var(--space-2);
  margin-top: auto;
  padding-top: var(--space-1);
}
</style>
