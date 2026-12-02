import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// The dashboard talks to the FastAPI backend through the dev-server proxy, so the
// browser only ever sees one origin (http://localhost:5173).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://localhost:8000', changeOrigin: true },
      '/ws': { target: 'ws://localhost:8000', ws: true },
    },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
  },
});
