<script setup lang="ts">
import { Boxes, Moon, PlaneTakeoff, Server, Sun } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'
import { RouterLink, RouterView } from 'vue-router'
import ToastHost from '@/components/ui/ToastHost.vue'
import { useRunsStore } from '@/stores/runs'
import { statusLabel } from '@/components/run/status'

const runs = useRunsStore()
const theme = ref(document.documentElement.dataset.theme ?? 'dark')

function toggleTheme(): void {
  theme.value = theme.value === 'dark' ? 'light' : 'dark'
  document.documentElement.dataset.theme = theme.value
  localStorage.setItem('orrery-console-theme', theme.value)
}

onMounted(() => {
  runs.follow()
  void runs.refresh().catch(() => undefined)
})

const nav = [
  { to: '/scenarios', label: 'Scenarios', icon: Boxes },
  { to: '/runs', label: 'Runs', icon: PlaneTakeoff },
  { to: '/system', label: 'System', icon: Server },
]
</script>

<template>
  <div class="shell">
    <nav class="rail" aria-label="Main">
      <RouterLink to="/scenarios" class="brand" aria-label="orrery console home">
        <svg viewBox="0 0 32 32" aria-hidden="true">
          <circle cx="16" cy="16" r="5" fill="var(--accent)" />
          <ellipse
            cx="16"
            cy="16"
            rx="13"
            ry="6"
            fill="none"
            stroke="var(--accent)"
            stroke-width="2"
            transform="rotate(-25 16 16)"
          />
          <circle cx="27" cy="11" r="2.5" fill="var(--teal)" />
        </svg>
      </RouterLink>
      <RouterLink v-for="item in nav" :key="item.to" :to="item.to" class="rail-link">
        <component :is="item.icon" />
        <span>{{ item.label }}</span>
      </RouterLink>
      <div class="rail-spacer" />
      <RouterLink
        v-if="runs.active"
        :to="`/runs/${runs.active.id}`"
        class="rail-live"
        :title="`${runs.active.stem}: ${statusLabel(runs.active.status)}`"
      >
        <span class="dot pulse" />
        <span>{{ statusLabel(runs.active.status) }}</span>
      </RouterLink>
      <button class="rail-link rail-button" :aria-label="`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`" @click="toggleTheme">
        <Sun v-if="theme === 'dark'" />
        <Moon v-else />
      </button>
    </nav>
    <main class="main">
      <RouterView />
    </main>
    <ToastHost />
  </div>
</template>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: var(--rail-width) 1fr;
  height: 100%;
}
.rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-3) 0;
  background: var(--bg-elevated);
  border-right: 1px solid var(--border);
}
.brand {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  margin-bottom: var(--space-3);
}
.brand svg {
  width: 30px;
  height: 30px;
}
.rail-link {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  width: 56px;
  padding: var(--space-2) 0;
  border-radius: var(--radius);
  color: var(--text-faint);
  font-size: 10.5px;
  font-weight: 500;
  transition:
    color var(--transition),
    background var(--transition);
}
.rail-link svg {
  width: 20px;
  height: 20px;
}
.rail-link:hover {
  color: var(--text);
  background: var(--surface-hover);
}
.rail-link.router-link-active {
  color: var(--accent-strong);
  background: var(--accent-soft);
}
.rail-button {
  border: none;
  background: none;
  cursor: pointer;
}
.rail-spacer {
  flex: 1;
}
.rail-live {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  width: 56px;
  padding: var(--space-2) 0;
  margin-bottom: var(--space-2);
  border-radius: var(--radius);
  background: var(--teal-soft);
  color: var(--teal);
  font-size: 10px;
  font-weight: 600;
  text-transform: capitalize;
}
.main {
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}
@media (max-width: 760px) {
  .shell {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(0, 1fr) auto;
  }
  .rail {
    order: 2;
    flex-direction: row;
    justify-content: space-around;
    padding: var(--space-1) var(--space-2);
    padding-bottom: max(var(--space-1), env(safe-area-inset-bottom));
    border-right: none;
    border-top: 1px solid var(--border);
  }
  .brand,
  .rail-spacer {
    display: none;
  }
  .rail-live {
    margin-bottom: 0;
  }
}
</style>
