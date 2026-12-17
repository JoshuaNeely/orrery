// Render only the rows of a long scrolling list that are in view, plus a margin.
// Rows must share one height; spacers above and below keep the scroll height true.
import { computed, onBeforeUnmount, onUpdated, ref, watch, type Ref } from 'vue'

export interface RowWindow {
  start: number
  end: number
  /** Spacer heights, px, standing in for the rows not rendered. */
  top: number
  bottom: number
}

/** A window over `count()` rows of the scrolling element `list`; lists up to `threshold` render whole. */
export function useWindowed(list: Ref<HTMLElement | null>, count: () => number, threshold = 80, overscan = 10) {
  const scrollTop = ref(0)
  const viewHeight = ref(400)
  /** Row pitch, px: one row's top to the next's, gaps included. */
  const pitch = ref(30)
  let observer: ResizeObserver | null = null

  const onScroll = () => {
    if (list.value) scrollTop.value = list.value.scrollTop
  }
  /** Measure the pitch from two rendered rows marked `data-row`. */
  const measure = () => {
    const rows = list.value?.querySelectorAll<HTMLElement>('[data-row]')
    if (rows && rows.length > 1) {
      const p = rows[1].offsetTop - rows[0].offsetTop
      if (p > 0 && p !== pitch.value) pitch.value = p
    }
  }
  // The list can mount and unmount after its component does, so follow the element itself.
  watch(
    list,
    (el, old) => {
      old?.removeEventListener('scroll', onScroll)
      observer?.disconnect()
      if (!el) return
      el.addEventListener('scroll', onScroll, { passive: true })
      viewHeight.value = el.clientHeight || viewHeight.value
      if (typeof ResizeObserver !== 'undefined') {
        observer = new ResizeObserver(() => (viewHeight.value = el.clientHeight))
        observer.observe(el)
      }
      scrollTop.value = el.scrollTop
      measure()
    },
    { immediate: true, flush: 'post' },
  )
  onUpdated(measure)
  onBeforeUnmount(() => {
    list.value?.removeEventListener('scroll', onScroll)
    observer?.disconnect()
  })

  const range = computed<RowWindow>(() => {
    const n = count()
    if (n <= threshold) return { start: 0, end: n, top: 0, bottom: 0 }
    const start = Math.max(0, Math.floor(scrollTop.value / pitch.value) - overscan)
    const end = Math.min(n, Math.ceil((scrollTop.value + viewHeight.value) / pitch.value) + overscan)
    return { start, end, top: start * pitch.value, bottom: (n - end) * pitch.value }
  })

  /** Scroll so row `i` is in view, whether or not it is rendered. */
  function reveal(i: number): void {
    const el = list.value
    if (!el || i < 0) return
    const top = i * pitch.value
    if (top < el.scrollTop) el.scrollTop = top
    else if (top + pitch.value > el.scrollTop + el.clientHeight) el.scrollTop = top + pitch.value - el.clientHeight
  }

  return { range, reveal }
}
