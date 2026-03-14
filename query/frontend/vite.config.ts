/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  test: {
    globals: true,
  },
  server: {
    host: true, // bind to 0.0.0.0 so phones on the same network can reach the dev server
    allowedHosts: true, // allow ngrok and similar tunnels
    proxy: {
      // User/account endpoints are served by the accounts service (port 8002).
      // These rules must come before the catch-all /api rule — Vite matches first-wins.
      '/api/me': {
        target: 'http://localhost:8002',
        changeOrigin: true,
      },
      // Documents and bundles are served by the ingestion service (port 8001).
      '/api/documents': {
        target: 'http://localhost:8001',
        changeOrigin: true,
      },
      '/api/bundles': {
        target: 'http://localhost:8001',
        changeOrigin: true,
      },
      // All other /api routes go to the query service (port 8000).
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
