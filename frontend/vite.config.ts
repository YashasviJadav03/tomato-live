import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: Object.fromEntries(['/api', '/health', '/docs', '/openapi.json'].map((path) => [
      path, process.env.TOMATO_API_PROXY ?? 'http://127.0.0.1:8000',
    ])),
  },
  test: { include: ['src/**/*.test.{ts,tsx}'], environment: 'jsdom' },
})
