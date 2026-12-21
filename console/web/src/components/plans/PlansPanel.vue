<script setup lang="ts">
// The Plans panel beside the Visualize views: a run's predictions, the plan being written, and
// a plan set beside its coast (`docs/forward-prediction.md`).
import { LoaderCircle, Trash2, X } from 'lucide-vue-next'
import { ref } from 'vue'
import Modal from '@/components/ui/Modal.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { FRAMES, HORIZONS, MAX_MANEUVERS, METHODS, type Predictions } from '@/composables/usePredictions'
import { flownLine, when } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{
  plans: Predictions
  /** Spacecraft names, for a maneuver's vehicle. */
  craft: string[]
  /** Whether the viewer may predict and plan now: an instructor on a flying run. */
  canPredict: boolean
  /** Whether the viewer may delete predictions. */
  canDelete: boolean
}>()
defineEmits<{ close: [] }>()

const {
  predictions,
  shown,
  stepping,
  choices,
  choice,
  lines,
  coastOfPlan,
  comparison,
  horizon,
  busy,
  error,
  predictNow,
  deletedWith,
  deleteShown,
  draft,
  draftFrom,
  startPlan,
  addManeuver,
  draftError,
  flyPlan,
} = props.plans
const confirming = ref(false)
const craftChoices = () => props.craft.map((n) => ({ value: n, label: n }))

function toggleStepping(): void {
  stepping.value = !stepping.value
}

function cancelDraft(): void {
  draft.value = null
}

function removeManeuver(i: number): void {
  draft.value?.splice(i, 1)
}

function confirmDelete(): void {
  confirming.value = false
  void deleteShown()
}
</script>

<template>
  <aside class="plans" aria-label="Predictions and plans">
    <header>
      <span class="panel-title">Predictions and plans</span>
      <button class="btn btn-ghost btn-icon btn-sm" aria-label="Close the plans panel" title="Close" @click="$emit('close')">
        <X />
      </button>
    </header>

    <div v-if="canPredict" class="row">
      <SelectBox v-model="horizon" :options="HORIZONS" aria-label="How far ahead to predict" />
      <button class="btn btn-sm" :disabled="busy" title="Snapshot the run now and coast a copy ahead" @click="predictNow">
        <LoaderCircle v-if="busy" class="spin" />
        Predict
      </button>
    </div>
    <p v-else-if="!predictions.length" class="hint faint">
      An instructor can predict a flying run: a copy of it flown ahead from now, without touching the run.
    </p>

    <label v-if="predictions.length" class="toggle">
      <span>Show</span>
      <SelectBox v-model="choice" :options="choices" aria-label="Prediction shown" />
    </label>
    <p v-if="error" class="hint error-text">{{ error }}</p>
    <p v-else-if="shown?.state === 'failed'" class="hint error-text">{{ shown.error || 'The prediction failed.' }}</p>
    <p v-else-if="shown?.state === 'running'" class="hint faint">Flying the copy ahead…</p>

    <template v-if="shown?.summary">
      <p class="hint faint">
        <template v-if="shown.plan.length">
          A plan from {{ formatElapsed(shown.summary.from.t) }} to {{ formatElapsed(shown.summary.until) }}<template
            v-if="coastOfPlan"
            >, beside the coast of {{ coastOfPlan.id }}</template
          >.
        </template>
        <template v-else>
          Coasting from {{ formatElapsed(shown.summary.from.t) }} to {{ formatElapsed(shown.summary.until) }}: no
          commands, wheels hold their speed.
        </template>
        {{ stepping ? 'The views show the predicted future; the run flies on.' : 'Dashed on the globe and in RIC 3D.' }}
      </p>
      <label class="toggle">
        <span>Step through it</span>
        <button
          class="switch"
          role="switch"
          :aria-checked="stepping"
          aria-label="Step through the prediction"
          @click="toggleStepping"
        />
      </label>
      <table v-if="comparison.length" class="compare">
        <thead>
          <tr><th /><th>plan</th><th>coast</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in comparison" :key="row.what">
            <th>{{ row.what }}</th>
            <td class="mono">{{ row.plan }}</td>
            <td class="mono faint">{{ row.coast }}</td>
          </tr>
        </tbody>
      </table>
      <ul v-if="shown.summary.maneuvers?.length" class="list">
        <li v-for="(m, i) in shown.summary.maneuvers" :key="i" class="mono">{{ flownLine(m) }}</li>
      </ul>
      <ul class="list">
        <li v-if="!lines.length" class="faint">No passes, eclipses or approaches in the window.</li>
        <li v-for="(line, i) in lines" :key="i">
          <span class="mono">{{ when(line.at, 'under way') }}</span>
          {{ line.what }} · <span class="faint">{{ line.who }}</span>
          <span v-if="line.until !== line.at" class="faint mono"> until {{ when(line.until, 'past the window') }}</span>
        </li>
      </ul>
    </template>

    <div v-if="shown && (canPredict || canDelete)" class="row">
      <button v-if="canPredict && shown.summary && !draft" class="btn btn-sm" @click="startPlan">
        {{ shown.plan.length ? 'Change this plan' : 'Plan a maneuver' }}
      </button>
      <button
        v-if="canDelete && shown.state !== 'running'"
        class="btn btn-ghost btn-sm"
        :title="`Delete ${shown.id}`"
        @click="confirming = true"
      >
        <Trash2 />Delete {{ shown.id }}
      </button>
    </div>

    <section v-if="draft" class="plan">
      <div class="panel-title">Plan from {{ draftFrom }}'s snapshot</div>
      <div v-for="(m, i) in draft" :key="i" class="maneuver">
        <div class="row">
          <SelectBox v-model="m.spacecraft" :options="craftChoices()" aria-label="Spacecraft" />
          <input v-model="m.at" class="field mono" aria-label="Run time" title="Run time, as T+m:ss or h:mm:ss" />
          <button class="btn btn-ghost btn-icon btn-sm" aria-label="Remove this maneuver" title="Remove" @click="removeManeuver(i)">
            <X />
          </button>
        </div>
        <div class="row">
          <SelectBox v-model="m.method" :options="METHODS" aria-label="How the Δv is flown" />
          <SelectBox v-model="m.frame" :options="FRAMES" aria-label="Frame of the Δv" />
        </div>
        <div class="row dv">
          <label v-for="(axis, j) in m.frame === 'ric' ? ['R', 'I', 'C'] : ['X', 'Y', 'Z']" :key="axis">
            <span class="faint">{{ axis }}</span>
            <input v-model.number="m.dv[j]" class="field mono" type="number" step="0.01" :aria-label="`Δv ${axis} m/s`" />
          </label>
          <span class="faint">m/s</span>
        </div>
      </div>
      <p v-if="draftError" class="hint error-text">{{ draftError }}</p>
      <div class="row">
        <button class="btn btn-sm" :disabled="draft.length >= MAX_MANEUVERS" @click="addManeuver">Add maneuver</button>
        <button class="btn btn-sm btn-primary" :disabled="busy || !draft.length || !!draftError" @click="flyPlan">
          <LoaderCircle v-if="busy" class="spin" />
          Fly plan
        </button>
        <button class="btn btn-ghost btn-sm" @click="cancelDraft">Cancel</button>
      </div>
      <p class="hint faint">
        Each plan is flown in a copy from the same snapshot. Thruster burns use the vehicle's own thrusters and tank, the
        attitude held by an ideal controller; RIC is the vehicle's own frame at the maneuver.
      </p>
    </section>

    <Modal :open="confirming" :title="`Delete ${shown?.id ?? ''}`" @close="confirming = false">
      <p>
        Delete {{ shown?.id }}'s snapshot, track and summary<template v-if="deletedWith.length"
          >, and the plans flown from it: {{ deletedWith.join(', ') }}</template
        >? A finished flight's record keeps its copy.
      </p>
      <template #footer>
        <button class="btn" @click="confirming = false">Cancel</button>
        <button class="btn btn-danger" @click="confirmDelete"><Trash2 />Delete</button>
      </template>
    </Modal>
  </aside>
</template>

<style scoped>
.plans {
  overflow: auto;
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.row {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  font-size: 12.5px;
}
.hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.45;
}
.error-text {
  color: var(--danger);
}
.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: 12px;
}
.compare {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.compare th,
.compare td {
  text-align: left;
  padding: 2px 4px;
  font-weight: normal;
}
.compare thead th {
  color: var(--text-faint);
  font-size: 11px;
}
.plan {
  display: grid;
  gap: 8px;
}
.maneuver {
  display: grid;
  gap: 4px;
  padding: 6px 0;
  border-top: 1px solid var(--border);
}
.field {
  min-width: 0;
  flex: 1;
  padding: 3px 6px;
  font-size: 12px;
  background: transparent;
  color: inherit;
  border: 1px solid var(--border);
  border-radius: 4px;
}
.dv label {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 1;
}
</style>
