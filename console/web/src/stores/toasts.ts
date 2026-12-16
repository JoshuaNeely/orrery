import { defineStore } from 'pinia'
import { ref } from 'vue'
import { ApiError } from '@/api/client'

export interface Toast {
  id: number
  kind: 'info' | 'success' | 'error'
  message: string
}

/** Short notices in the corner of the screen. */
export const useToasts = defineStore('toasts', () => {
  const items = ref<Toast[]>([])
  let next = 1

  function push(kind: Toast['kind'], message: string, ms = kind === 'error' ? 7000 : 3500): void {
    const id = next++
    items.value.push({ id, kind, message })
    window.setTimeout(() => dismiss(id), ms)
  }

  function dismiss(id: number): void {
    items.value = items.value.filter((t) => t.id !== id)
  }

  function error(err: unknown, prefix = ''): void {
    const message = err instanceof ApiError || err instanceof Error ? err.message : String(err)
    push('error', prefix ? `${prefix}: ${message}` : message)
  }

  return {
    items,
    dismiss,
    error,
    info: (m: string) => push('info', m),
    success: (m: string) => push('success', m),
  }
})
