// managed by template-core: the web stack's Vite and Vitest settings. vite.config.ts (yours) merges
// its own over them (mergeConfig).
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vitest/config';

// The python app's dev server, set by web/services.yaml when the repo has one: the dev server
// proxies /api and /mcp to it, so the browser sees one origin.
const api = process.env['WEB_API_URL'];

// `-t` with a name no test has: Vitest skips every test and passes. A typo must not look green.
const failIfNoTestRan: Plugin = {
  name: 'fail-if-no-test-ran',
  configureVitest({ vitest }) {
    const name = vitest.config.testNamePattern;
    if (!name || vitest.config.watch) return;
    vitest.config.reporters.push({
      onTestRunEnd(modules) {
        const tests = modules.flatMap((module) => [...module.children.allTests()]);
        if (tests.some((test) => test.result().state !== 'skipped')) return;
        console.error(`No test ran: -t ${String(name)} matches no test, or only skipped ones`);
        process.exitCode = 1;
      },
    });
  },
};

export default defineConfig({
  plugins: [react(), failIfNoTestRan],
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
    sequence: { setupFiles: 'list' }, // this one, then yours, so yours can change what it sets
    // Time limits are for a test that hangs, not for a slow machine. A page's first test takes 0.15 s
    // on an idle machine and 6 to 9 s on one with forty other busy containers, where Vitest's
    // default of 5 s failed it: https://github.com/Richard-Lynch/template-core/issues/109. Six
    // times the defaults for a test and for a wait inside one (src/test/setup.ts has Testing
    // Library's), so the wait still gives up first and says what was missing.
    testTimeout: 30_000,
    hookTimeout: 30_000,
    expect: { poll: { timeout: 6_000 } },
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
