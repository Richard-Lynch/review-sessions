// managed by template-core: the web stack's Vite and Vitest settings. vite.config.ts (yours) merges
// its own over them (mergeConfig).
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

// The python app's dev server, set by web/services.yaml when the repo has one: the dev server
// proxies /api and /mcp to it, so the browser sees one origin.
const api = process.env['WEB_API_URL'];

export default defineConfig({
  plugins: [react()],
  // Outside node_modules and the checkout: the dev server's container may not write there.
  cacheDir: '/tmp/vite',
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    allowedHosts: ['web'], // compose's service name, as the dev container reaches it
    proxy: api ? { '/api': api, '/mcp': { target: api, ws: false } } : {},
  },
  build: { outDir: 'dist', emptyOutDir: true },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    setupFiles: ['src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/main.tsx', 'src/test/**'],
      // The template's coverage_floor, as python's .coveragerc.toml has it.
      thresholds: { lines: 95, functions: 95, statements: 95, branches: 95 },
    },
  },
});
