import { onBeforeUnmount, ref, watch, type Ref } from 'vue'

type Handlers = Record<string, (data: unknown) => void>

/**
 * Follow a server-sent event stream while the component lives. The browser reconnects
 * on its own and resumes with `Last-Event-ID`; the server's `end` event closes it.
 */
export function useEventStream(url: Ref<string | null>, handlers: Handlers) {
  const connected = ref(false)
  let source: EventSource | null = null

  function close(): void {
    source?.close()
    source = null
    connected.value = false
  }

  function open(target: string): void {
    close()
    source = new EventSource(target)
    source.onopen = () => (connected.value = true)
    source.onerror = () => (connected.value = false)
    for (const [kind, handle] of Object.entries(handlers)) {
      source.addEventListener(kind, (event) => {
        try {
          handle(JSON.parse((event as MessageEvent<string>).data))
        } catch (err) {
          console.error(`bad ${kind} event`, err)
        }
      })
    }
    source.addEventListener('end', close)
  }

  watch(url, (target) => (target ? open(target) : close()), { immediate: true })
  onBeforeUnmount(close)
  return { connected, close }
}
