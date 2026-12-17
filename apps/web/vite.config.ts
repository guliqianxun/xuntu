import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import i18n from './i18n/transform.ts';

export default defineConfig({
  plugins: [i18n(), react()],
  server: { proxy: { '/api': 'http://127.0.0.1:8010' } },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replaceAll('\\', '/');
          if (
            normalized.includes('/node_modules/pdfjs-dist/') ||
            normalized.includes('/node_modules/react-pdf/')
          ) {
            return 'pdf-vendor';
          }
          if (normalized.includes('/node_modules/katex/')) {
            return 'katex-vendor';
          }
        },
      },
    },
  },
});
