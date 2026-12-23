# Web patterns (template-core)

<!-- managed by template-core: updated with the template; put your own notes elsewhere in docs/. -->

How the web stack (`web/`: React, TypeScript, Vite) is put together, and the patterns its strict
config (typescript-eslint `strictTypeChecked`, `tsc` with `exactOptionalPropertyTypes` and
`noUncheckedIndexedAccess`, Vitest coverage at the template's floor) expects.

## Running it

- The dev server is compose's `web` service (`web/services.yaml`): it starts with the devcontainer
  and serves `web/` with hot reload. `make urls` prints its address. With a python app in the repo,
  it proxies `/api` and `/mcp` to the app's `make serve` (in the dev container, `http://dev:8000`),
  so the browser sees one origin and the code calls relative URLs (`fetch('/api/...')`).
- `make setup` installs the dependencies into `web/node_modules` from `web/pnpm-lock.yaml`
  (commit it, like `python/uv.lock`); pnpm's store is the shared `pnpm-store` volume. Node and pnpm
  come from the dev image, one version each for every repo.
- `make web-check` (part of `make check`) is `web-lint` (the prek hooks: Prettier, ESLint, the
  lockfile), `web-types` (tsc), `web-test` (Vitest with coverage) and `web-build`; CI runs each as
  its own job. `make web-audit` checks every locked dependency.

## Config: owned bases, your overlays

| Tool       | Owned base           | Yours                                                      |
| ---------- | -------------------- | ---------------------------------------------------------- |
| TypeScript | `tsconfig.base.json` | `tsconfig.json` (`extends`; `include` is yours)            |
| ESLint     | `eslint.base.js`     | `eslint.config.js` (spreads the base, then your entries)   |
| Vite       | `vite.base.ts`       | `vite.config.ts` (`mergeConfig`: plugins, aliases, proxy)  |
| Vitest     | `vite.base.ts` `test` | the same `vite.config.ts`                                 |
| Prettier   | `.prettierrc.json`   | none: one format for every repo                            |
| pnpm       | `pnpm-workspace.yaml` | none (the cooldown is the template's `cooldown_days`)     |

## Modules

A module is hex, like python's (`make module NAME=notes` renders both halves):

```
src/modules/notes/
  domain/schemas.ts         zod schemas: the types, one source        (zod only)
  ports/NotesApi.ts         what the UI needs from the app            (domain)
  adapters/httpNotesApi.ts  the port over /api/notes, common/http     (domain, ports, common)
  ui/NotesPage.tsx          React, given the port                     (domain, ports, common)
  test/fakeNotesApi.ts      the port's fake, for tests only           (domain, ports)
  module.tsx                adapter -> page, as a WebModule           (its layers, common)
```

ESLint (`eslint.base.js`, eslint-plugin-boundaries) fails an import across that order, into
another module, of a fake outside a test, or of React in domain, ports or adapters. `App.tsx` finds
`modules/*/module.tsx` by `import.meta.glob`: nothing to register. `src/common/` is the template's:
`http.ts` (parses every answer with the module's schema), `errors.ts` (`HttpError`,
`ResponseShapeError`, `NetworkError`, and `describe` for the UI), `module.ts` (`WebModule`).

## Patterns

- **Responses are parsed, not cast.** `common/http.ts` hands back what the domain schema parsed,
  or throws one of `errors.ts`'s classes; the page shows `describe(error)`.
- **Promises in handlers.** typescript-eslint forbids a floating promise: `onSubmit={(e) => void
  send(e)}`, and a handler that only calls a setter gets braces.
- **Tests** live next to the code (`*.test.ts(x)`), query by role or label (Testing Library), and
  give the page the module's fake; the http adapter's test gives `createHttpClient` a stub `fetch`.
- **Audit.** `make web-audit` covers every locked dependency. An accepted advisory goes in
  `pnpm-workspace.yaml`'s `auditConfig.ignoreGhsas` (the template's), with why and a revisit date.
