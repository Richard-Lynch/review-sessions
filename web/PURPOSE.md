---
# managed by template-core
name: web
purpose: The web stack - the React app, its tests, its tool config and its make targets.
owner: template
committed: true
contents: [src/, scaffold/, index.html, package.json, stack.mk, tool config]
---

# web

The web layer of template-core: React, TypeScript and Vite. Who owns what here:

- **template (owned, updated by `make update`):** `stack.mk`, `services.yaml`, `package.json`
  (3-way merged: its dependencies are yours), `pnpm-workspace.yaml`, the `*.base.*` tool configs,
  `.prettierrc.json`, `.pre-commit-config.yaml` and `run_hook.py` (runs its hooks), `scaffold/` (the
  module kind), `src/common/` (the HTTP client, errors, `WebModule`), `src/test/setup.ts`, and the
  `hello` example (`src/modules/hello/`) while `web_example` is on.
- **seeded (yours from the first commit):** the overlays `eslint.config.js`, `tsconfig.json`,
  `vite.config.ts`; `README.md`; `index.html`, `src/main.tsx`, `src/App.tsx` and its test.
- **project:** every other module under `src/modules/` (`make module NAME=x`), and anything you add.

`pnpm-lock.yaml` is created by `make setup` and committed, like `python/uv.lock`.
