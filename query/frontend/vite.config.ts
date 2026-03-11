/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'
import fs from 'fs'

function readProjectVersion(): string {
  try {
    const pyproject = fs.readFileSync(path.resolve(__dirname, '../../pyproject.toml'), 'utf-8')
    const match = pyproject.match(/^version\s*=\s*"([^"]+)"/m)
    return match ? match[1] : '0.0.0'
  } catch {
    // pyproject.toml not available (e.g. Vercel deploys only the frontend dir)
    return process.env.VITE_APP_VERSION ?? '0.0.0'
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: {
    __APP_VERSION__: JSON.stringify(readProjectVersion()),
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  test: {
    globals: true,
  },
  server: {
    proxy: {
      // Documents and bundles are served by the ingestion service (port 8001).
      // These rules must come before the catch-all /api rule — Vite matches first-wins.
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
