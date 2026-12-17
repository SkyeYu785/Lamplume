import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  base: '/eval/',
  plugins: [react()],
  resolve: {
    alias: {
      '@shared': fileURLToPath(new URL('../../packages/shared/src', import.meta.url)),
    },
  },
  server: {
    port: 5174,
    proxy: {
      '/v1': 'http://127.0.0.1:17800',
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
});
