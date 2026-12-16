import { onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { api } from '@/api/client'
import type { TrackWindow } from '@/api/types'
import { Track, type TrackHeader, type TrackSample } from './track'

export type TrackSource = { kind: 'run'; id: string } | { kind: 'flight'; name: string }

/** Samples the first window asks for; a longer flight comes back evenly thinned. */
const WINDOW_SAMPLES = 20_000

/**
 * Load a run's or flight record's track and, while the run flies, follow it.
 * `revision` changes whenever samples arrive, for views that redraw on new data.
 */
export function useTrack(source: Ref<TrackSource>) {
  const track = shallowRef<Track | null>(null)
  const live = ref(false)
  const loading = ref(true)
  const error = ref<string | null>(null)
  const revision = ref(0)
  let stream: EventSource | null = null
  let generation = 0

  function close(): void {
    stream?.close()
    stream = null
  }

  function adopt(header: TrackHeader, samples: TrackSample[]): void {
    if (!track.value) track.value = new Track(header)
    if (track.value.append(samples)) revision.value++
  }

  function follow(id: string, mine: number): void {
    close()
    const after = track.value?.end ?? null
    stream = new EventSource(api.runTrackEventsUrl(id, after))
    stream.addEventListener('header', (e) => {
      if (mine !== generation || track.value) return
      track.value = new Track(JSON.parse((e as MessageEvent<string>).data) as TrackHeader)
      revision.value++
    })
    stream.addEventListener('samples', (e) => {
      if (mine !== generation || !track.value) return
      if (track.value.append(JSON.parse((e as MessageEvent<string>).data) as TrackSample[])) revision.value++
    })
    stream.addEventListener('end', () => {
      if (mine !== generation) return
      live.value = false
      close()
    })
    // The browser reconnects on its own; a reconnect resumes after the last sample held.
    stream.onerror = () => {
      if (mine !== generation || stream?.readyState !== EventSource.CLOSED) return
      window.setTimeout(() => mine === generation && live.value && follow(id, mine), 3000)
    }
  }

  async function load(): Promise<void> {
    const mine = ++generation
    close()
    track.value = null
    error.value = null
    loading.value = true
    const s = source.value
    try {
      const window: TrackWindow =
        s.kind === 'run'
          ? await api.runTrack(s.id, { max_samples: WINDOW_SAMPLES })
          : await api.flightTrack(s.name, { max_samples: WINDOW_SAMPLES })
      if (mine !== generation) return
      if (window.header) adopt(window.header, window.samples)
      live.value = window.live
      if (s.kind === 'run' && window.live) follow(s.id, mine)
      else if (!window.header) error.value = 'This flight recorded no track.'
    } catch (err) {
      if (mine === generation) error.value = err instanceof Error ? err.message : String(err)
    } finally {
      if (mine === generation) loading.value = false
    }
  }

  watch(source, () => void load(), { immediate: true, deep: true })
  onBeforeUnmount(() => {
    generation++
    close()
  })
  return { track, live, loading, error, revision, reload: load }
}
