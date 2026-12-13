import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      }
    }
  },
  build: {
    // Output to ../static (bundled, not excluded from workspace snapshots). 
    // The server also falls back to ./dist for local dev builds.
    outDir: '../static',
    emptyOutDir: true,
    sourcemap: false,
  }
})
