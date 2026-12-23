// This project's Vite settings (seeded by template-core; yours). They merge over the template's
// vite.base.ts (owned): add plugins, aliases or proxy routes here.
import { defineConfig, mergeConfig } from 'vitest/config';

import base from './vite.base.ts';

export default mergeConfig(base, defineConfig({}));
