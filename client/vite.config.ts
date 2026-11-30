/// <reference types="vitest/config" />
import { resolve } from 'path';
import { stripVTControlCharacters } from 'util';

import react from '@vitejs/plugin-react';
import { createLogger, defineConfig } from 'vite';

const logger = createLogger();
const logError = logger.error.bind(logger);

function isConnectionRefused(error: unknown): boolean {
  if (!error || typeof error !== 'object') {
    return false;
  }
  if ('errors' in error && Array.isArray(error.errors)) {
    return error.errors.length > 0 && error.errors.every(isConnectionRefused);
  }
  return 'code' in error && error.code === 'ECONNREFUSED';
}

logger.error = (message, options) => {
  // Readiness polling is expected to race the backend's listening socket.
  if (
    stripVTControlCharacters(message).startsWith('http proxy error: /api/ready\n') &&
    isConnectionRefused(options?.error)
  ) {
    return;
  }
  logError(message, options);
};

// https://vite.dev/config/
export default defineConfig({
  customLogger: logger,
  plugins: [react()],
  resolve: {
    alias: {
      '@': resolve(__dirname, './src'),
    },
  },
  server: {
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        secure: false,
      },
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    css: false,
  },
});
