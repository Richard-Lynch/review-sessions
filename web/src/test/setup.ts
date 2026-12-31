// managed by template-core: Vitest's setup (vite.base.ts): jest-dom's matchers, a clean DOM after
// each test, and more patience on a slow machine.
import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { afterEach } from 'vitest';

// How long `findBy*` and `waitFor` wait (default 1 s); vite.base.ts says why, beside a test's limit.
configure({ asyncUtilTimeout: 6_000 });
afterEach(cleanup);
