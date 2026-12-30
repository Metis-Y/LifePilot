import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const entry = fileURLToPath(new URL('./web/src/main.js', import.meta.url))

export default defineConfig({
  root: 'web',
  plugins: [vue()],
  publicDir: false,
  // FastAPI serves the same HTML and asset URLs as the dev server.
  resolve: { alias: { '/assets/app.js': entry } },
  server: {
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  build: {
    outDir: 'assets',
    emptyOutDir: false, // Keep the existing stylesheet and SVG files.
    rollupOptions: {
      input: entry,
      output: { entryFileNames: 'app.js' },
    },
  },
})
