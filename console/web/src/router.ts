import { createRouter, createWebHistory } from 'vue-router'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/scenarios' },
    {
      path: '/scenarios',
      name: 'scenarios',
      component: () => import('./views/ScenariosView.vue'),
      meta: { title: 'Scenarios' },
    },
    {
      path: '/scenarios/:library/:stem',
      name: 'editor',
      component: () => import('./views/EditorView.vue'),
      props: true,
      meta: { title: 'Editor' },
    },
    {
      path: '/runs',
      name: 'runs',
      component: () => import('./views/RunsView.vue'),
      meta: { title: 'Runs' },
    },
    {
      path: '/runs/:id',
      name: 'run',
      component: () => import('./views/RunView.vue'),
      props: true,
      meta: { title: 'Run' },
    },
    {
      path: '/runs/:id/visualize',
      name: 'run-visualize',
      component: () => import('./views/VisualizeView.vue'),
      props: true,
      meta: { title: 'Visualize' },
    },
    {
      path: '/flights/:name/visualize',
      name: 'flight-visualize',
      component: () => import('./views/VisualizeView.vue'),
      props: true,
      meta: { title: 'Visualize' },
    },
    { path: '/runs/:id/3d', redirect: (to) => `/runs/${to.params.id}/visualize` },
    { path: '/flights/:name/3d', redirect: (to) => `/flights/${to.params.name}/visualize` },
    {
      path: '/flights/:name/debrief',
      redirect: (to) => ({ path: `/flights/${to.params.name}/visualize`, query: { debrief: '1' } }),
    },
    {
      path: '/flights/:name',
      name: 'flight',
      component: () => import('./views/FlightView.vue'),
      props: true,
      meta: { title: 'Flight record' },
    },
    {
      path: '/system',
      name: 'system',
      component: () => import('./views/SystemView.vue'),
      meta: { title: 'System' },
    },
    { path: '/:pathMatch(.*)*', redirect: '/scenarios' },
  ],
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = title ? `${title} · orrery console` : 'orrery console'
})
