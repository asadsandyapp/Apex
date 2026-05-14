import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const BACKEND = process.env.VITE_BACKEND || 'http://127.0.0.1:8000';
const WS_BACKEND = BACKEND.replace(/^http/, 'ws');

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      '/api': { target: BACKEND, changeOrigin: true },
      '/ws':  { target: WS_BACKEND, ws: true, changeOrigin: true },
    },
  },
  build: { sourcemap: true },
});
