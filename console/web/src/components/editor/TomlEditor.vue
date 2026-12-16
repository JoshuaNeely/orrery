<script setup lang="ts">
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands'
import { bracketMatching, HighlightStyle, StreamLanguage, syntaxHighlighting } from '@codemirror/language'
import { toml } from '@codemirror/legacy-modes/mode/toml'
import { lintGutter, setDiagnostics, type Diagnostic as CmDiagnostic } from '@codemirror/lint'
import { highlightSelectionMatches, search, searchKeymap } from '@codemirror/search'
import { Compartment, EditorState } from '@codemirror/state'
import {
  drawSelection,
  EditorView,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
} from '@codemirror/view'
import { tags as t } from '@lezer/highlight'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Diagnostic } from '@/api/types'

const props = defineProps<{ modelValue: string; diagnostics: Diagnostic[]; readonly?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const host = ref<HTMLElement | null>(null)
let view: EditorView | null = null
const readOnly = new Compartment()

const highlight = HighlightStyle.define([
  { tag: t.comment, color: 'var(--text-faint)', fontStyle: 'italic' },
  { tag: [t.heading, t.typeName, t.className], color: 'var(--accent-strong)', fontWeight: '600' },
  { tag: [t.string, t.special(t.string)], color: 'var(--teal)' },
  { tag: [t.number, t.bool, t.atom], color: 'var(--warning)' },
  { tag: [t.propertyName, t.variableName, t.definition(t.variableName)], color: 'var(--text)' },
  { tag: [t.bracket, t.punctuation, t.operator], color: 'var(--text-muted)' },
])

const theme = EditorView.theme({
  '&': { height: '100%', backgroundColor: 'var(--bg-elevated)', color: 'var(--text)' },
  '.cm-scroller': { fontFamily: 'var(--font-mono)', fontSize: '13px', lineHeight: '1.6' },
  '.cm-content': { caretColor: 'var(--accent)' },
  '.cm-gutters': {
    backgroundColor: 'var(--bg-elevated)',
    color: 'var(--text-faint)',
    border: 'none',
    borderRight: '1px solid var(--border)',
  },
  '.cm-activeLine': { backgroundColor: 'var(--surface)' },
  '.cm-activeLineGutter': { backgroundColor: 'var(--surface)', color: 'var(--text-muted)' },
  '&.cm-focused .cm-selectionBackground, .cm-selectionBackground': {
    backgroundColor: 'var(--accent-soft) !important',
  },
  '.cm-cursor': { borderLeftColor: 'var(--accent)' },
  '.cm-panels': { backgroundColor: 'var(--surface)', color: 'var(--text)' },
  '.cm-panels input, .cm-panels button': { font: 'inherit' },
  '.cm-tooltip': { backgroundColor: 'var(--surface)', border: '1px solid var(--border-strong)' },
  '.cm-searchMatch': { backgroundColor: 'var(--warning-soft)' },
})

function toCm(state: EditorState, list: Diagnostic[]): CmDiagnostic[] {
  const out: CmDiagnostic[] = []
  for (const d of list) {
    if (!d.line || d.line > state.doc.lines) continue
    const line = state.doc.line(d.line)
    const from = d.column ? Math.min(line.from + d.column - 1, line.to) : line.from
    out.push({ from, to: line.to, severity: d.severity, message: d.message, source: d.source })
  }
  return out
}

onMounted(() => {
  view = new EditorView({
    parent: host.value!,
    state: EditorState.create({
      doc: props.modelValue,
      extensions: [
        lineNumbers(),
        highlightActiveLineGutter(),
        highlightActiveLine(),
        history(),
        drawSelection(),
        bracketMatching(),
        search({ top: true }),
        highlightSelectionMatches(),
        lintGutter(),
        StreamLanguage.define(toml),
        syntaxHighlighting(highlight),
        theme,
        readOnly.of(EditorState.readOnly.of(!!props.readonly)),
        keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap, indentWithTab]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) emit('update:modelValue', update.state.doc.toString())
        }),
      ],
    }),
  })
  view.dispatch(setDiagnostics(view.state, toCm(view.state, props.diagnostics)))
})

watch(
  () => props.modelValue,
  (text) => {
    if (!view || text === view.state.doc.toString()) return
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } })
  },
)

watch(
  () => props.diagnostics,
  (list) => view?.dispatch(setDiagnostics(view.state, toCm(view.state, list))),
)

watch(
  () => props.readonly,
  (value) => view?.dispatch({ effects: readOnly.reconfigure(EditorState.readOnly.of(!!value)) }),
)

/** Scroll to a line, put the cursor there and focus the editor. */
function revealLine(lineNumber: number): void {
  if (!view) return
  const line = view.state.doc.line(Math.max(1, Math.min(lineNumber, view.state.doc.lines)))
  view.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: 'center' }) })
  view.focus()
}

defineExpose({ revealLine })
onBeforeUnmount(() => view?.destroy())
</script>

<template>
  <div ref="host" class="toml-editor" />
</template>

<style scoped>
.toml-editor {
  height: 100%;
  overflow: hidden;
}
</style>
