<script setup lang="ts">
import { computed } from 'vue'
import PickList from '@/components/ui/PickList.vue'
import { formatDistance, type Relative } from '@/globe/relative'

/** Every other spacecraft relative to the reference, checked to show it in the plots. */
const props = withDefaults(
  defineProps<{ rows: Relative[]; hidden: number[]; compact?: boolean; maxHeight?: string }>(),
  { compact: false, maxHeight: '180px' },
)
const emit = defineEmits<{ 'update:hidden': [indices: number[]] }>()

const items = computed(() => props.rows.map((r) => ({ ...r, key: String(r.index), label: r.name })))
const hiddenSet = computed(() => new Set(props.hidden))

const checked = computed({
  get: () => props.rows.filter((r) => !hiddenSet.value.has(r.index)).map((r) => String(r.index)),
  set: (keys: string[]) => {
    const on = new Set(keys)
    emit(
      'update:hidden',
      props.rows.filter((r) => !on.has(String(r.index))).map((r) => r.index),
    )
  },
})
</script>

<template>
  <PickList v-model="checked" :items="items" placeholder="Find a spacecraft" :max-height="maxHeight">
    <template #header>
      <div class="cols head" :class="{ compact }" aria-hidden="true">
        <span class="who">{{ checked.length }}{{ compact ? '/' : ' of ' }}{{ rows.length }}{{ compact ? '' : ' shown' }}</span>
        <span>Range</span>
        <span v-if="!compact">Rate</span>
        <span>R</span>
        <span>I</span>
        <span>C</span>
      </div>
    </template>
    <template #row="{ item }">
      <span class="cols" :class="{ compact }">
        <span class="who"><span class="swatch" :style="{ background: item.color }" />{{ item.label }}</span>
        <span class="mono">{{ formatDistance(item.range) }}</span>
        <span v-if="!compact" class="mono">{{ item.rate.toFixed(3) }}</span>
        <span class="mono">{{ formatDistance(item.ric[0]) }}</span>
        <span class="mono">{{ formatDistance(item.ric[1]) }}</span>
        <span class="mono">{{ formatDistance(item.ric[2]) }}</span>
      </span>
    </template>
  </PickList>
</template>

<style scoped>
.cols {
  flex: 1;
  min-width: 0;
  display: grid;
  grid-template-columns: minmax(64px, 1fr) 62px 48px 58px 58px 58px;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
}
.cols.compact {
  grid-template-columns: minmax(52px, 1fr) 58px 54px 58px 54px;
  font-size: 11px;
}
.cols > span:not(.who) {
  text-align: right;
  white-space: nowrap;
}
.head {
  padding: 0 36px 0 30px;
  color: #9aa3b8;
  font-size: 11px;
}
.who {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.swatch {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
</style>
