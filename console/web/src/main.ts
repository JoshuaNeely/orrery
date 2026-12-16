import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import './styles/main.css'

const stored = localStorage.getItem('orrery-console-theme')
document.documentElement.dataset.theme = stored === 'light' ? 'light' : 'dark'

createApp(App).use(createPinia()).use(router).mount('#app')
