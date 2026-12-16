<script setup lang="ts">
import { CircleAlert, CircleCheck, Info, X } from 'lucide-vue-next'
import { useToasts } from '@/stores/toasts'

const toasts = useToasts()
const icons = { info: Info, success: CircleCheck, error: CircleAlert }
</script>

<template>
  <div class="toasts" role="status" aria-live="polite">
    <TransitionGroup name="toast">
      <div v-for="t in toasts.items" :key="t.id" class="toast" :class="t.kind">
        <component :is="icons[t.kind]" class="icon" />
        <span class="message">{{ t.message }}</span>
        <button class="btn btn-ghost btn-icon btn-sm" aria-label="Dismiss" @click="toasts.dismiss(t.id)">
          <X />
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.toasts {
  position: fixed;
  right: var(--space-5);
  bottom: var(--space-5);
  z-index: 100;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  max-width: 440px;
}
.toast {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-3) var(--space-3) var(--space-4);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  background: var(--surface);
  box-shadow: var(--shadow);
}
.icon {
  width: 18px;
  height: 18px;
  flex: none;
  margin-top: 1px;
}
.info .icon {
  color: var(--accent);
}
.success .icon {
  color: var(--success);
}
.error {
  border-color: var(--danger);
}
.error .icon {
  color: var(--danger);
}
.message {
  flex: 1;
  word-break: break-word;
}
.toast-enter-active,
.toast-leave-active {
  transition: all 180ms ease;
}
.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(8px);
}
</style>
