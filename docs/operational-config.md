# Withheld operational configuration

The template renders operational configuration that this repository does not carry. None of it
lands, and no target or skill that brings it back is used, until the owner approves each item
separately, each on its own issue. No operational, access or configuration approval has been
given. Two exceptions are recorded, both accepted by the owner for this release on 2026-12-23:
the telemetry risk
(https://github.com/Richard-Lynch/review-sessions/issues/16#issuecomment-8001352051), to be
revisited before any shared runtime or deployment or when
https://github.com/Richard-Lynch/template-core/issues/284 is fixed (see Telemetry below); and
the five retained template skills with their command-matching limitation
(https://github.com/Richard-Lynch/review-sessions/issues/20), to be revisited when
https://github.com/Richard-Lynch/template-core/issues/307 is fixed or before any retained grant
changes, whichever comes first (see Retained template skills below).

https://github.com/Richard-Lynch/review-sessions/issues/13 is one such issue, pending owner
approval: it proposes a single project-owned, read-only pull request validation workflow that runs
`make check`. It does not cover the template's stock CI callers (they permit package writes), the
rulesets, the drift scans, schedules, bots, branch protection or deployment; each of those would
need an issue of its own.

## What is withheld

The public tree leaves out exactly these paths:

| ID | Category | Paths |
| --- | --- | --- |
| W1 | CI workflows | `.github/workflows/core.yml`, `drift.yml`, `python.yml`, `web.yml` |
| W2 | Rulesets (required checks, branch rules) | `.github/rulesets/ci-python.json`, `ci-web.json`, `main.json`, `tags.json` |
| W3 | Repository settings | `.github/repo-settings.json` |
| W4 | Code owners | `.github/CODEOWNERS` |
| W5 | Dependency automation | `renovate.json5` |
| W6 | Workflow lint configuration | `zizmor.yml` |
| W7 | Agent permission settings | `.claude/settings.json` |
| W8 | Template lifecycle document | `docs/template/lifecycles.md` |
| W9 | Template skills pre-granted a target not to run (T3 to T8) | `.claude/skills/template-update/SKILL.md`, `.claude/skills/template-stack/SKILL.md`, `.claude/skills/template-module/SKILL.md`, `.claude/skills/template-web/SKILL.md` |

W8 names a tool collection that readers of this repository cannot resolve (reported upstream as
https://github.com/Richard-Lynch/template-core/issues/283); every make target it lists is still
listed by `make`. W9's four skills can be invoked by an agent and are pre-granted, in their
`allowed-tools`, a target below that re-renders template files: `template-update` T3 and T4,
`template-stack` T5 and T6, `template-module` T7, `template-web` T8. Adding and removing modules
needs neither of the last two: AGENTS.md gives the `make module` and `make module-remove`
instructions inline. The template's five other skills under `.claude/skills/` are retained
unchanged by the owner's decision, with a limitation recorded under
[Retained template skills](#retained-template-skills).

Template-owned files (the `Makefile`, the `PURPOSE.md` files, `docs/template/`, `tools/dev.py`,
some skills and module headers) still mention the withheld CI, Renovate, `make update` and the
lifecycle material in comments, annotations and hooks that match no path here. This is expected:
nothing executes them.

These are safe defaults pending the owner's sign-off, not approvals.

## The gate without them

The gate is `make check` on a clean checkout. It passes on the public tree, where none of W1 to W9
exists: hooks (formatting, lint, types, layering, docs, secrets and typos), the secret scan of the
history, the Python tests against Postgres with the coverage floor, and the web lint, types, tests
and build.

`python/scaffold/` and `web/scaffold/` are kept deliberately: they are the inputs `make module`
renders a new module from. The echo route, tool, page and tests in them exist only as templates;
nothing imports, registers, serves or builds them into the app.

`REPO.md`'s generated checks block is rendered from W2. With the rulesets withheld it says no
ruleset requires a status check; its closing line still names PR checks and a `repo-gate` skill
that this tree does not have. Read it as "the gate is `make check` on a clean checkout".

The root `README.md` is deliberately unchanged by this change: it describes the repository as it
was before the service landed (so it still says there is no running service or MCP server). Its
update is tracked on https://github.com/Richard-Lynch/review-sessions/issues/17. What the service
is and how to run it is in `REPO.md`, `AGENTS.md` and `python/README.md`.

## Telemetry (Logfire)

The integration exists: the template-owned `python/src/review_sessions/observability.py`
configures Logfire with `send_to_logfire="if-token-present"`, and this repository retains that
template default. No project setting can force local-only logging
(https://github.com/Richard-Lynch/template-core/issues/284).

Export can be activated by any of these sources (logfire 6.2.0, as pinned), including ones
inherited from the environment, even without a token in the current shell:

- L1 the `LOGFIRE_TOKEN` environment variable;
- L2 the `LOGFIRE_API_KEY` environment variable (logfire uses it as the write token when it finds
  nothing else);
- L3 the saved credentials file `logfire_credentials.json` in logfire's data directory:
  `LOGFIRE_CREDENTIALS_DIR`, else `[tool.logfire] data_dir` in the `pyproject.toml` of
  `LOGFIRE_CONFIG_DIR` (or the working directory), else `.logfire`;
- L4 the OpenTelemetry endpoint variables `OTEL_EXPORTER_OTLP_ENDPOINT`,
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT` and
  `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT`: logfire exports to any of them by itself, whatever
  `send_to_logfire` says.

None of L1 to L4 may be set, in any environment, until the owner approves telemetry. Nothing in
the service refuses to start while one of them is present.

**Accepted residual risk (2026-12-23).** The owner has accepted this residual risk for this
release: https://github.com/Richard-Lynch/review-sessions/issues/16#issuecomment-8001352051. No
credential, exporter, deployment or other operational setting is changed or authorised by it. It
is to be revisited before any shared runtime or deployment, or when
https://github.com/Richard-Lynch/template-core/issues/284 is fixed, whichever comes first. A
project-owned startup guard that would refuse to start while any of L1 to L4 is present was
proposed on https://github.com/Richard-Lynch/review-sessions/issues/16 and not adopted.

## Logs

uvicorn's access log records each request's client address, method, path (which includes session
and record IDs), HTTP version and status. A project-owned filter
(`python/src/review_sessions/access_log.py`) shows a query only as `?[query omitted]`: the log
never holds a query name or value, a header or a body. Operators who treat IDs as sensitive should
restrict access to that log.

## Database address

A deployment must set `DATABASE_URL` explicitly; the template's default in
`python/src/review_sessions/modules/common/adapters/db.py` is for the dev container only. The
file is the template's: `make template-why` reports it owned (rendered by the template, with no
seeded marker, matching template v2.1.0), so it is not changed here. The template's own
`docs/template/db.md` lists it as "yours"; that contradiction is the template's to fix
(https://github.com/Richard-Lynch/template-core/issues/281).

## Known limits

Accepted for this release, each tracked on its own issue:

1. The root `README.md` still describes the repository before the service landed:
   https://github.com/Richard-Lynch/review-sessions/issues/17.
2. A workspace package carries the whole content of every earlier version that changed, so a
   session stops exporting after roughly 32,000,000 bytes divided by its content's size in
   content-changing writes, about two dozen for large content; discussion writes grow the
   content too, so a one-small-item session reaches it at about 700 writes (extrapolated from
   the measurements in the sessions module's MODULE.md, not measured):
   https://github.com/Richard-Lynch/review-sessions/issues/18.
3. A create's session ID is derived from its actor and retry key, so whoever knows both can
   import a package under that ID first; the creator then gets a "session ID already taken"
   conflict and creates again under a new retry key:
   https://github.com/Richard-Lynch/review-sessions/issues/19.
4. The template-owned `web/pnpm-workspace.yaml` ignores four advisories (three in cross-spawn,
   one in minimatch) past their revisit date of 2026-12-08. The locked versions are fixed
   (cross-spawn 7.1.2, minimatch 11.0.13), but if a vulnerable version came back, `make
   web-audit` would not report those advisories:
   https://github.com/Richard-Lynch/template-core/issues/228.
5. The database address defaults, in the template-owned
   `python/src/review_sessions/modules/common/adapters/db.py`, to the dev container's database
   with its password, so a deployment without `DATABASE_URL` does not fail at startup (see
   Database address): https://github.com/Richard-Lynch/template-core/issues/281.
6. The five retained template skills pre-grant make prefixes that match any further goal, make
   option or variable (see Retained template skills):
   https://github.com/Richard-Lynch/review-sessions/issues/20; to be fixed upstream, tracked on
   https://github.com/Richard-Lynch/template-core/issues/307.
7. When the token is rejected mid-review, the web reviewer does not yet keep typed text and
   reconnect in place; tracked on https://github.com/Richard-Lynch/review-sessions/issues/21.
8. The sign-off refusal's pointer to readiness, the per-read work of anchoring comments and the
   feedback values carried twice at the port are to be tidied; tracked on
   https://github.com/Richard-Lynch/review-sessions/issues/22.

## Targets not to run

Each of these re-renders template files or changes the GitHub repository; which withheld files a
re-render would bring back is in the second table.

| ID | Target | What it does |
| --- | --- | --- |
| T1 | `make bootstrap` (without `ARGS=--local`) | creates or updates the GitHub repository and applies its settings and rulesets |
| T2 | `make repo-apply` | applies W2, W3, environments and Pages to the GitHub repository, and may delete rulesets |
| T3 | `make update` | takes a template version: copier re-renders the template's files |
| T4 | `make regenerate` | copier re-applies the template: every template-owned file comes back |
| T5 | `make add-stack` | copier adds a stack with its wiring (CI caller, ruleset, code owners line) |
| T6 | `make remove-stack` | removes a stack and its wiring; its documented next step is `make repo-apply` |
| T7 | `make example-off` | copier update with the Python example off: re-renders template files |
| T8 | `make web-example-off` | copier update with the web example off: re-renders template files |

What each would do in this repository as published (W1 to W9 withheld, so no `.github/`), read
from its recipe (`Makefile`, `make/bridge.mk`, `tools/dev.py`, the stacks' `stack.mk`, the
pinned devkit-core and the pinned copier 9.19.1). This is a static finding: none of them was run, and none may be run to
demonstrate it. The GitHub-side targets fail before changing a setting, but T1 pushes first:

| ID | In this tree |
| --- | --- |
| T1 | `origin` exists, so it skips creating a repository and **pushes the current branch**; then `dk repo apply`, which fails as T2 does, and bootstrap stops there |
| T2 | reads the repository's rulesets, deletes none (no `.github/rulesets/` declares any), then fails reading the missing `.github/repo-settings.json` before writing a setting; with W1 to W3 restored it applies them and deletes every ruleset they do not declare |
| T3 | `copier update` re-renders the template's files but keeps deleted every path this repository removed from the render it came from (W1 to W9 among them; none is in the template's `_skip_if_exists`), so only a path new to the newer render would arrive; then `make setup`, the docs index and the gate: the working tree only |
| T4 | `copier recopy` renders the template afresh, overwriting: every template-owned file comes back, W1 to W9 included: the working tree only |
| T5, T6 | `copier update` with the `stacks` answer changed: removed paths stay removed, but a new stack's own files, its CI caller and ruleset among them, are new to the render and would arrive (T6 instead deletes the stack's directory): the working tree only |
| T7 | `copier update` with the Python example off (removed paths stay removed), then `dk module remove hello`, which finds no such module and changes nothing, then the gate |
| T8 | `copier update` with the web example off (removed paths stay removed), then the gate |

Safe meanwhile: `make drift` and `make repo-check` only read (template version, GitHub settings),
and `make friction` reports to template-core, not to this repository. Every other target works on
this checkout alone.

If one of T1 to T8 runs, or anything else re-adds a withheld file, drop the re-added files before
committing: none of W1 to W9 lands without the owner's approval on its own issue.

## Retained template skills

The owner accepted on 2026-12-23, for this release, keeping the five template maintenance
skills below unchanged, with this warning
(https://github.com/Richard-Lynch/review-sessions/issues/20). The decision grants no new
permission and authorises no operational change: no wider grant, no other skill, and no running
of a target not to run. The permission fix is to be made upstream, tracked on
https://github.com/Richard-Lynch/template-core/issues/307.

Each skill pre-grants, in its `allowed-tools`, exactly these commands (a test holds this list
equal to the files):

| ID | Skill | Retained grants |
| --- | --- | --- |
| S1 | `template-clean` | `Bash(make clean:*)`, `Bash(make down:*)`, `Bash(make up:*)` |
| S2 | `template-db-migrations` | `Bash(make db-revision:*)`, `Bash(make db-migrate:*)`, `Bash(make db-downgrade:*)`, `Bash(make db-reset:*)`, `Bash(make module:*)`, `Bash(make check:*)`, `Bash(git status:*)`, `Bash(git diff:*)` |
| S3 | `template-deps` | `Bash(make deps:*)`, `Bash(make deps-sync:*)`, `Bash(make lint:*)` |
| S4 | `template-docs` | `Bash(make docs-index:*)`, `Bash(make lint:*)` |
| S5 | `template-friction` | `Bash(make template-why:*)` |

**The limitation.** None of these names a target not to run, but each is a prefix grant, and a
prefix matches any text after the granted words: further goals, make options and variable
assignments alike. A second goal runs that target too (`make lint update`, `make check
repo-apply`; the bridge runs host goals on the host and forwards the rest to the devcontainer);
an option can run another makefile's recipes without naming any goal (`make lint -f <file>`,
`-C <dir>`, `--eval=...`); a variable can change what a recipe runs (`make check ARGS=...`,
`SHELL=...`). What each of T1 to T8 would do in this tree is in the table under
[Targets not to run](#targets-not-to-run): the worst case among them is T1, which would push the
current branch before it attempts any setting. Run a granted command with no goal, option or
variable beyond those its skill documents.

**Revisit** when template-core issue 307 is fixed, or before any retained grant changes,
whichever comes first. **Rollback:** withhold the five skills from the release as a unit, update
this record, and re-run the gate; no stored data or external setting needs restoring.

## Skills not to follow

These template-owned skills (never edited here) can be invoked by an agent and grant or describe
the targets above:

| ID | Skill | What not to follow |
| --- | --- | --- |
| K1 | `template-update` (W9; absent from the public tree) | all of it: `make update`, `make regenerate`, Renovate copier PRs |
| K2 | `template-stack` (W9; absent from the public tree) | all of it: `make add-stack`, `make remove-stack` |
| K3 | `template-module` (W9; absent from the public tree) | its `make example-off` step; use AGENTS.md's `make module` instructions instead |
| K4 | `template-web` (W9; absent from the public tree) | its `make web-example-off` step; use AGENTS.md's web module instructions instead |
| K5 | `template-friction` (kept) | its advice to take a released fix with `make update` (T3): report the fix and wait |
