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
      path: '/runs/:id/3d',
      name: 'run-3d',
      component: () => import('./views/GlobeView.vue'),
      props: true,
      meta: { title: '3D view' },
    },
    {
      path: '/flights/:name/3d',
      name: 'flight-3d',
      component: () => import('./views/GlobeView.vue'),
      props: true,
      meta: { title: '3D view' },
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
