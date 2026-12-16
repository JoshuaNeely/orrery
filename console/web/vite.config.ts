import { fileURLToPath, URL } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { viteStaticCopy } from 'vite-plugin-static-copy'
import { defineConfig } from 'vitest/config'

// The dev server proxies the API to `python -m console` (ORRERY_CONSOLE_PORT, default 8470).
const apiPort = process.env.ORRERY_CONSOLE_PORT ?? '8470'

// CesiumJS loads its workers, imagery and star field from /cesium at run time; all of it
// ships with the app, so the 3D view reaches no outside server.
const cesium = 'node_modules/cesium/Build/Cesium'

export default defineConfig({
  plugins: [
    vue(),
    viteStaticCopy({
      targets: [
        {
          src: `${cesium}/{Workers,ThirdParty,Assets,Widgets}/**/*`,
          dest: 'cesium',
          // Drops node_modules/cesium/Build/Cesium, so /cesium/Workers/... is served.
          rename: { stripBase: 4 },
        },
      ],
    }),
  ],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: `http://127.0.0.1:${apiPort}`, changeOrigin: false },
    },
  },
  build: {
    // CesiumJS is one large chunk, loaded only by the 3D view.
    chunkSizeWarningLimit: 6000,
  },
  test: {
    environment: 'jsdom',
  },
})
