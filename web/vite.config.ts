// This project's Vite settings (seeded by template-core; yours). They merge over the template's
// vite.base.ts (owned): add plugins, aliases or proxy routes here.
import { defineConfig, mergeConfig } from 'vitest/config';

import base from './vite.base.ts';

// Every web test but the backlog journey (which sets its own) runs in at most 0.6 s beside the full
// suite on a host at load 25-35 (measured 2026-12-24), and busy shared hosts run them several times
// slower: the 10 s limit keeps that ten times over, and a hung test costs 10 s, not more.
export default mergeConfig(base, defineConfig({ test: { testTimeout: 10_000 } }));
