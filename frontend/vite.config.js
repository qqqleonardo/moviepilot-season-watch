import { fileURLToPath } from 'node:url'
import { federation } from '@module-federation/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  base: './',
  plugins: [vue(), federation({
    name: 'SeasonWatch',
    filename: 'assets/remoteEntry.js',
    manifest: false,
    dts: false,
    exposes: { './Page': './src/Page.vue', './Config': './src/Config.vue' },
    shared: { vue: { requiredVersion: false, import: false, singleton: true } },
  })],
  build: {
    target: 'esnext',
    outDir: fileURLToPath(new URL('../plugins.v3/seasonwatch/dist', import.meta.url)),
    emptyOutDir: true,
  },
})
