<script setup lang="ts">
// Camera feeds beside the Visualize views: each shows its last frame at or before the time shown.
import { Camera, ImageOff, X } from 'lucide-vue-next'
import { computed, watch } from 'vue'
import type { Frame } from '@/api/types'
import { prefetchImage } from '@/api/images'
import ApiImage from '@/components/ui/ApiImage.vue'
import { formatElapsed } from '@/globe/time'
import { AHEAD, frameAt, timed } from './cameras'

export interface CameraFeed {
  id: string
  label: string
  frames: Frame[]
}

const props = defineProps<{ feeds: CameraFeed[]; time: number; urlFor: (name: string) => string }>()
defineEmits<{ close: [] }>()

const placed = computed(() => props.feeds.map((feed) => timed(feed.frames)))
const shown = computed(() =>
  props.feeds.map((feed, i) => {
    const frames = placed.value[i]
    const index = frameAt(frames, props.time)
    return { feed, frames, index, frame: index >= 0 ? frames[index] : null, untimed: feed.frames.length - frames.length }
  }),
)

watch(shown, (list) => {
  for (const { frames, index } of list)
    for (const next of frames.slice(index + 1, index + 1 + AHEAD)) prefetchImage(props.urlFor(next.name))
})
</script>

<template>
  <section class="cameras glass" aria-label="Camera feeds">
    <header class="head">
      <span class="title"><Camera />Cameras</span>
      <button class="btn btn-ghost btn-icon btn-sm" aria-label="Close the cameras" @click="$emit('close')">
        <X />
      </button>
    </header>
    <p v-if="!feeds.length" class="hint faint">This run has no camera frames.</p>
    <figure v-for="s in shown" :key="s.feed.id" class="feed">
      <div class="frame">
        <ApiImage v-if="s.frame" :src="urlFor(s.frame.name)" :alt="`${s.feed.label} at the time shown`" />
        <div v-else class="placeholder">
          <ImageOff />
          <span>{{ s.frames.length ? 'no frame yet at this time' : 'no timed frames' }}</span>
        </div>
      </div>
      <figcaption>
        <span class="mono">{{ s.feed.label }}</span>
        <span v-if="s.frame" class="faint mono">{{ formatElapsed(s.frame.sim_time!) }}</span>
        <span v-else-if="s.untimed" class="faint">{{ s.untimed }} frames without a time</span>
      </figcaption>
    </figure>
  </section>
</template>

<style scoped>
.cameras {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  overflow-y: auto;
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.title {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  font-weight: 600;
}
.title svg {
  width: 16px;
  height: 16px;
}
.feed {
  margin: 0;
}
.frame {
  aspect-ratio: 1;
  background: #000;
  border-radius: var(--radius-sm, 6px);
  overflow: hidden;
  display: grid;
  place-items: center;
}
.frame img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.placeholder {
  display: grid;
  justify-items: center;
  gap: var(--space-1);
  color: var(--text-muted);
  font-size: 12px;
}
figcaption {
  display: flex;
  justify-content: space-between;
  gap: var(--space-2);
  margin-top: var(--space-1);
  font-size: 12px;
}
</style>
