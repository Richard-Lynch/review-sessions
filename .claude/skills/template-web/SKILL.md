---
# managed by template-core: updated with the template (lifecycles L2b, L9e). Your own skills go beside it.
name: template-web
description: Work on this repo's web app (web/, React + TypeScript + Vite) through make - add or remove a UI module, add a dependency, run its checks, or turn the hello example off. Use when the user changes the web UI, asks for a page or component, a frontend dependency, or the gate fails in web/.
user-invocable: true
disable-model-invocation: false
allowed-tools:
  - Bash(make web-add:*)
  - Bash(make web-test:*)
  - Bash(make web-types:*)
  - Bash(make web-lint:*)
  - Bash(make web-fix:*)
  - Bash(make web-example-off:*)
  - Bash(make web-check:*)
  - Bash(make module:*)
  - Bash(make module-remove:*)
  - Bash(make check:*)
  - Bash(make urls:*)
  - Bash(git status:*)
  - Bash(git diff:*)
---

# The web app (L2b, L9e)

The app is `web/`: `src/App.tsx` shows every module in `src/modules/` (each one's `module.tsx`).
A module is hex: `domain/` (zod schemas) < `ports/` (`<Name>Api`) < `adapters/` (`http<Name>Api`,
over the owned `src/common/http.ts`), `ui/` (React, given the port), `test/` (the port's fake, for
tests only), `module.tsx` wiring them. ESLint holds the layers. The dev server runs whenever the
devcontainer does (compose's `web` service): `make urls` prints its address; it proxies `/api` and
`/mcp` to the python app's `make serve`. `docs/template/web.md` has the details.

1. **Add a module:** `make module NAME=<name>` renders web's half beside python's (or web's alone,
   `STACK=web`). Grow it inside its layers: a new call is a port method, its http adapter and the
   fake; the page talks only to the port. Nothing registers it: `App.tsx` finds it.
2. **Remove a module:** `make module-remove NAME=<name>`. The `hello` example is removed only with
   `make web-example-off` (clean tree), never by hand: it is template-owned while `web_example` is on.
3. **A dependency:** `make web-add ARGS="<pkg>"` (`ARGS="-D <pkg>"` for a dev tool): an exact
   version, at least the cooldown old. Commit `web/package.json` with `web/pnpm-lock.yaml`.
4. **Check:** `make web-fix` formats and autofixes; `make web-check` (and `make check`) runs Prettier
   and ESLint (the layers too), `tsc`, Vitest with coverage, and the production build. Parse every
   answer with the domain's zod schema (common/http does), never `as`.
