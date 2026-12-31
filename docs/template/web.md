# The web stack (template-core)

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
- After a failed hook, `run_hook.py:` gives the exit status, the signal if there was one, and the
  command, and says if the kernel killed something for memory meanwhile. A tool ended by a signal
  did not finish, so it says nothing about your code. With no report and neither of those, the cause
  is not known: run the command by itself (`make run ARGS="cd web && <command>"`).
- **A commit is not type-checked.** The git hooks run Prettier, ESLint and the lockfile check at
  each commit, and nothing at a push. `tsc` runs in `make check` and CI (`make web-types` is `tsc`
  alone).

## Rules for agents

- **Web modules** (`web/src/modules/<name>/`) are hex: `domain/` (zod schemas) < `ports/` <
  `adapters/` (over the owned `src/common/http.ts`), `ui/` on the ports, fakes in `test/` for tests
  only, `module.tsx` wiring them; ESLint holds the layers. Add one with `make module NAME=notes`
  (never by hand); `App.tsx` finds it. While the `hello` example is on, `make web-example-off`
  removes it for good.
- Suppressions name the rule and give a reason (`// eslint-disable-next-line rule -- why`); no
  `any`, no `as` where a zod schema or a type guard does.
- Dependencies: `make web-add ARGS=<pkg>` (exact version, respects the cooldown), then commit
  `web/pnpm-lock.yaml`.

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

A module is hex. `make module NAME=notes` renders web's half; in a repo that also has a python
app, the same command renders the app's half too:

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
- **Some tests, or one test many times.** `make web-test ARGS="src/App.test.tsx"`, and with `-t
  'part of a name'` only the tests so named (it fails if that leaves none, or only skipped ones).
  With `ARGS` the coverage floor isn't applied, and the last line of a green run says so; without
  `ARGS` it is, and in `make check` always. `--repeats=50` runs each test 50 times more,
  `beforeEach` included, in one process: Vitest reports them as one result, and they don't stop at a
  failure.
- **Time limits.** A test may take 30 s, and `findBy*`, `waitFor` and `expect.poll` wait up to 6 s
  (`vite.base.ts`, `src/test/setup.ts`): enough for a very busy machine, so a test that reaches one
  is stuck. Yours win: `test: { testTimeout: 60_000 }` in `vite.config.ts`, a third argument to one
  slow `test(...)`, or `configure({ asyncUtilTimeout })` in a setup file of your own (add it to
  `test.setupFiles` there; it runs after the template's).
  `Failed to start forks worker` is Vitest's own 60 s limit, on a machine busier still: `make
  web-test ARGS=--maxWorkers=1` needs a third of the CPU at once.
- **Audit.** `make web-audit` covers every locked dependency. If it names one a newer version fixes,
  `make web-upgrade` takes the fix once it is past the cooldown. An advisory the template accepts is
  in `pnpm-workspace.yaml`'s `audit.ignore`, with why and a revisit date; template-core's CI watches
  the date, yours never fails on it.

## Files without an ownership header

Every other file of this stack says in its first lines whose it is ([core.md](core.md) has the words).
These can't say it themselves:

| Files | Owner | Why there is no header |
| --- | --- | --- |
| `web/package.json`, `web/.prettierrc.json`, `web/tsconfig.base.json` | owned | JSON has no comments |
| `web/scaffold/*/src/**` | owned | `make module` would copy it into your module; the kind's `copier.yml` has it |
| `web/src/modules/hello/**` | owned | the example, generated from the scaffold; updated while it is on, removed by `make example-off` |
