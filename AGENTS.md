<!-- Seeded by template-core: this file is yours. -->
# AGENTS.md

Rules for any agent working in review-sessions.

## Find your way: REPO.md → PURPOSE.md → MODULE.md

Read the docs before the code. Three kinds of doc describe this repo, each with validated YAML
frontmatter (a flat subset: `key: value` or `key: [a, b]`, one per line):

- **`REPO.md`** (root): what the repo is, its stacks and entrypoints, and an index of every
  directory and module (between the `dk:index` markers; generated, never edited by hand).
- **`PURPOSE.md`** (every top-level directory): what the directory is for, who owns it (`template`
  or `project`) and whether it is committed.
- **`MODULE.md`** (every module under `python/src/<package>/modules/`): what the module does, its
  status, the interfaces it serves and `depends_on`, the other modules it may import.

## Rules

- **`make <target>` is the only entrypoint**, on the host and inside the devcontainer alike: on the
  host it runs the target in this checkout's devcontainer (starting or rebuilding it if needed).
  Never install tools on the host. `make check` is the gate: run it before declaring work done.
- **Git:** edit, commit and push from the host; the hooks run in the devcontainer. Work on a branch
  and open a PR (`gh pr create`); `main` takes squash-merged PRs. CI, rulesets, Renovate and the
  rest of the template's operational configuration are withheld until the owner approves each item
  separately, each on its own issue (https://github.com/Richard-Lynch/review-sessions/issues/13
  proposes only one read-only validation workflow), so the gate is the local `make check` on a
  clean checkout. Until then, do not run `make bootstrap` (without
  `ARGS=--local`), `repo-apply`, `update`, `regenerate`, `add-stack`, `remove-stack`,
  `example-off` or `web-example-off`, and do not use the template skills that grant them:
  `docs/operational-config.md` lists what is withheld, those skills and why. The make targets the
  withheld skills drive for modules and web modules are described inline below.
- **Lifecycles** (change the schema, sync module dependencies, clean up...) each have a make target
  (`make` lists them), and most have a `.claude/skills/template-*` skill that drives it: use them
  rather than the tools underneath, except those `docs/operational-config.md` says not to. Adding
  or removing a module has no kept skill: its make targets are described inline below.
- **Is it the template's problem?** If a failure involves a file headed `managed by template-core`
  or `Seeded by template-core`, `dk`, the make bridge, a hook, the devcontainer, CI or a Renovate
  preset, or began with a template update, `make template-why FILE=<path>` says whose it is. Don't
  patch an owned file: report it with the `template-friction` skill (`make friction`), and work
  around it only in a project-owned place, with a comment linking the issue.
- Every development operation is a make target (`make` lists them). Add this project's own to
  `project.mk`, with a `## ` description; never edit the template-owned `Makefile` or `stack.mk`.
- **Ownership.** Files headed `managed by template-core` are the template's: never edit them here;
  change the template upstream. Files headed `Seeded by template-core` (this one, README.md,
  REPO.md, the config overlays such as `python/ruff.toml`) were written once and are yours. A
  template release and a changed answer both arrive through `make update`, which is not run here
  until the owner approves it on its own issue (`docs/operational-config.md`, T3).
- **Modules:** each group of related capabilities is a module under
  `python/src/review_sessions/modules/<name>/` (`domain/`, `ports/`, `application/`, `adapters/`,
  `MODULE.md`; domain < ports < application < adapters).
  Add one with `make module NAME=notes [KIND=feature] DESCRIPTION="..."` (never by hand; `make
  module` alone lists the kinds): it renders `python/scaffold/<kind>/`, registers a module that
  serves interfaces in `registry.py`, records its kind in MODULE.md, and passes `make check` as made,
  except that a new REST module's generated `test_invalid_query_is_422` must be updated once to this
  project's `{detail, recovery}` problem shape (https://github.com/Richard-Lynch/template-core/issues/272#issuecomment-7973645084).
  Remove one with `make module-remove NAME=notes` (its code, tests, registry lines and index entry;
  `ARGS=--keep-code` keeps the code).
- **Integrations:** talking to another system is an integration module (`make module
  KIND=integration NAME=<system>`): a port, its errors, an httpx2 adapter and a contract suite that
  the fake and every adapter run (`docs/template/python.md`). Fakes are for tests only: the app
  never falls back to one, and a missing credential fails startup.
- **Module dependencies:** a module imports `common` freely and another module only through its
  `ports`, and only if its MODULE.md lists it in `depends_on`. **Never edit `depends_on`: run
  `make deps-sync`**, which writes it from the imports (`make deps` shows the graph). A forbidden
  import (a cycle, `common` importing a module, reaching into another module's internals, a
  framework in `domain` or `application`) fails `make lint` with the file, the line and the fix.
- Python: suppressions name the rule and give a reason (`# ruff: ignore[rule-name] why`); no `Any`,
  no `cast`. Dependencies: `make python-add ARGS=<pkg>` (respects the cooldown), then commit
  `python/uv.lock`. Patterns for typing and pydantic: `docs/template/python.md`.
- **Database:** a module reaches Postgres only through a repository port (`ports/outbound.py`)
  implemented in `adapters/db.py`; `make module NAME=x DB=1` makes one. After changing rows, `make db-revision
  MSG="..."` writes the migration (never by hand from scratch, never edit an applied one); tests that
  need Postgres are marked `integration` and use `db_sessions`. See `docs/template/db.md`.
- **Web modules** (`web/src/modules/<name>/`) are hex: `domain/` (zod schemas) < `ports/` <
  `adapters/` (over the owned `src/common/http.ts`), `ui/` on the ports, fakes in `test/` for tests
  only, `module.tsx` wiring them; ESLint holds the layers. Add one with `make module NAME=notes`
  (never by hand): it renders python's half and web's; `App.tsx`
  finds it.
  Suppressions name the rule and give a reason (`// eslint-disable-next-line rule -- why`); no
  `any`, no `as` where a zod schema or a type guard does. Dependencies: `make web-add ARGS=<pkg>`
  (exact version, respects the cooldown), then commit `web/pnpm-lock.yaml`. Notes:
  `docs/template/web.md`.
- Scripts are Python (stdlib where possible); shell only where clearly better.
- Session output and scratch files go in `logs/` (gitignored); local datasets in `data/`.
- The app's MCP server is in `.mcp.json` (stdio bridge to this checkout's server); `make urls`
  prints the HTTP address. Never hardcode a host port.
