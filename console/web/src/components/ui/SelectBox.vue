<script setup lang="ts" generic="T extends string | number">
/**
 * A native select in its own component, so a parent that re-renders often never re-applies
 * its value while the menu is open.
 */
defineProps<{ options: { value: T; label: string }[] }>()
const model = defineModel<T>({ required: true })
</script>

<template>
  <select v-model="model" class="input select compact">
    <option v-for="o in options" :key="String(o.value)" :value="o.value">{{ o.label }}</option>
  </select>
</template>
