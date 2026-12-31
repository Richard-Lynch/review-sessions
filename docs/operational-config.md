# Operational configuration

This repository takes everything the template brings, at template-core v2.14.0: its CI workflows,
GitHub settings files, Renovate configuration, code owners, agent permission settings, lifecycle
document and template skills. The owner decided this on 2026-12-31
(https://github.com/Richard-Lynch/review-sessions/issues/13 and
https://github.com/Richard-Lynch/review-sessions/issues/27). That ends the earlier withholding of
these files and the ban on template commands (`make update`, `make add-stack`, `make
remove-stack`, `make example-off`, `make web-example-off`).

Not covered by that decision, and still the owner's to run after the merge, if at all:
`make bootstrap` (without `ARGS=--local`), `make repo-apply`, `make regenerate`, and any change
to a setting on GitHub. No agent runs them.

## What is active now, and what is not

Merging the pull request that brought v2.14.0 puts these files on `main`. Whether each does
anything is decided by GitHub, not by the file:

| ID | Files | What happens on merge | Still needed |
| --- | --- | --- | --- |
| A1 | `.github/workflows/core.yml`, `python.yml`, `web.yml`, `runner-guards.yml` | Run on every pull request and every push to `main`: the gate, in the devcontainer. On a push to `main` only the `devcontainer image (cache)` job of `core.yml` writes (the devcontainer image, to GHCR); `python.yml` and `web.yml` set `image: false`, so every job they run is read-only | Nothing: workflows run by being on the default branch |
| A2 | `.github/workflows/image.yml` | Every push to `main` builds the app's production image and pushes it to GHCR as `ghcr.io/richard-lynch/review-sessions/api:sha-<commit>` | Nothing; the answer `publish_image` is on (see Publishing) |
| A3 | `.github/workflows/template-drift.yml` | Weekly (Mondays 06:17 UTC) and on demand: reports whether the repository is behind the template and whether GitHub's rulesets match `.github/rulesets/`; read-only. The rulesets job fails until `make repo-apply` has run | `make repo-apply` for the rulesets job to pass |
| A4 | `renovate.json5` | The Renovate app, already installed, reads it from `main`. Renovate's onboarding pull request https://github.com/Richard-Lynch/review-sessions/pull/26 is answered by it, and Renovate then opens dependency pull requests (7 day minimum release age) | Nothing; Renovate decides when |
| A5 | `.claude/settings.json`, `.claude/skills/template-*` | Agent permissions in a Claude Code session: `Bash(make:*)` is allowed, and the nine template skills pre-grant the targets listed under Skills | Nothing |
| A6 | `zizmor.yml`, `docs/template/lifecycles.md` | The workflow lint (`make lint`) and the lifecycle reference | Nothing |

Present as files, but not applied to GitHub until the owner runs `make repo-apply`:

| ID | Files | What `make repo-apply` would change on GitHub |
| --- | --- | --- |
| R1 | `.github/rulesets/ci-python.json`, `ci-web.json`, `main.json`, `tags.json` | Create the four rulesets (`ci-python`, `ci-web`, `main`, `version-tags`): required checks on the default branch, pull requests only with squash and resolved threads, linear history, no deletion or force push, and tags `v*` that can't be moved or deleted |
| R2 | `.github/repo-settings.json` | Auto-merge on; merge commits and rebase merging off; delete branch on merge on; projects and wiki off; squash commit title and message taken from the pull request |
| R3 | `.github/CODEOWNERS` | Nothing to apply: GitHub reads it from the default branch, one line per directory for the one owner |

`make repo-check` (read-only) reports the 12 differences R1 and R2 stand for. Until they are
applied, CI runs and reports, and nothing requires it to pass before a merge.

## The gate

`make check` on a clean checkout is the local gate, and CI's three callers run the same targets in
the devcontainer: `core / make check-core`, `python / make python-check`, `python / make
python-audit`, `python / make smoke`, `web / make web-lint`, `web-types`, `web-test`,
`web-build` and `web-audit` (REPO.md lists them, rendered from the rulesets).

`python/scaffold/` and `web/scaffold/` are kept deliberately: they are the inputs `make module`
renders a new module from. The echo route, tool, page and tests in them exist only as templates;
nothing imports, registers, serves or builds them into the app.

## Publishing

The `image` workflow publishes the production image of the app to GHCR on every push to `main`,
and the `devcontainer image (cache)` job of `core.yml` pushes the devcontainer image to
`ghcr.io/richard-lynch/review-sessions/devcontainer`. Packages that a workflow of a public repository pushes with its own token are public: expect
`review-sessions/api` and `review-sessions/devcontainer` to be public from the first push to
`main`, like the code they are built from (the owner's other packages from public repositories
are). The template's own text says a first-pushed package is private
(`docs/template/python.md`); that does not hold for these. The job's own token is the only credential; no stored secret is used.

To stop publishing the image, answer `publish_image=false` with `make update` (it turns off the first of the two); that is a decision
for the owner, not a default.

## Telemetry (Logfire)

The template-owned `python/src/review_sessions/observability.py` configures Logfire with
`send_to_logfire="if-token-present"`. Since the template's v2.8.0 there is also a switch, which
this repository does not use: `observability.configure(..., export_telemetry=False)` in
`main.py`, or `REVIEW_SESSIONS_EXPORT_TELEMETRY=false` in an environment (the variable wins). A
test run never sends (`python/conftest.py`). The switch fixes the gap the earlier acceptance
rested on (https://github.com/Richard-Lynch/template-core/issues/284), so that acceptance
(https://github.com/Richard-Lynch/review-sessions/issues/16#issuecomment-8001352051) is to be
revisited: whether `main.py` should keep export local is the owner's decision, and this update
does not change it.

Export is activated by any of: `LOGFIRE_TOKEN`, `LOGFIRE_API_KEY`, a saved credentials file in
logfire's data directory, or the OpenTelemetry endpoint variables
(`OTEL_EXPORTER_OTLP_ENDPOINT` and its traces, metrics and logs forms). None may be set, in any
environment, until the owner approves telemetry. Nothing in the service refuses to start while one
of them is present.

## Logs

uvicorn's access log records each request's client address, method, path (which includes session
and record IDs), HTTP version and status. A project-owned filter
(`python/src/review_sessions/access_log.py`) shows a query only as `?[query omitted]`: the log
never holds a query name or value, a header or a body. Operators who treat IDs as sensitive should
restrict access to that log.

## Database address

`DATABASE_URL` is required: the template's `modules/common/adapters/db.py` has no default, and the
server stops at startup, in `lifespan` (`sessions().bind_engine()` in `main.py`), when it is
missing or unusable. The devcontainer, the tests, CI and `make smoke` get it from `compose.yaml`;
a deployment sets its own, or gives it as the secret file `/run/secrets/DATABASE_URL`. The
production image started by hand has none and refuses to start.

## Known limits

Accepted, each tracked on its own issue:

1. A workspace package carries the whole content of every earlier version that changed, so a
   session stops exporting after roughly 32,000,000 bytes divided by its content's size in
   content-changing writes, about two dozen for large content; discussion writes grow the
   content too, so a one-small-item session reaches it at about 700 writes (extrapolated from
   the measurements in the sessions module's MODULE.md, not measured):
   https://github.com/Richard-Lynch/review-sessions/issues/18.
2. The template's skills pre-grant make prefixes that match any further goal, make option or
   variable (see Skills): https://github.com/Richard-Lynch/review-sessions/issues/20, to be fixed
   upstream (https://github.com/Richard-Lynch/template-core/issues/307).
3. The sign-off refusal's pointer to readiness, the per-read work of anchoring comments and the
   feedback values carried twice at the port are to be tidied:
   https://github.com/Richard-Lynch/review-sessions/issues/22.

Resolved: the root `README.md` describes the service
(https://github.com/Richard-Lynch/review-sessions/issues/17); a create's session ID is random and
a retry finds its session through a stored receipt
(https://github.com/Richard-Lynch/review-sessions/issues/19); the web reviewer asks for a token in
place when it is rejected mid-review (https://github.com/Richard-Lynch/review-sessions/issues/21);
the template no longer ignores advisories in `web/pnpm-workspace.yaml`, and the database address
has no default.

## Skills

The nine template skills under `.claude/skills/` are in the tree, with the `allowed-tools` the
template gives them (a test holds this list equal to the files). The limitation recorded on
https://github.com/Richard-Lynch/review-sessions/issues/20 applies to all nine: a prefix grant
matches any text after the granted words, so `make lint update` or `make check repo-apply` runs
the second goal too, an option such as `-f` or `-C` can run another makefile's recipes, and a
variable can change what a recipe runs. `.claude/settings.json` also allows `Bash(make:*)`, which
has the same reach.

Targets that change GitHub or re-render template files: `make bootstrap` (pushes the current
branch, then applies settings and rulesets), `make repo-apply` (applies R1 and R2 and may delete
rulesets that no file declares), `make update`, `make regenerate`, `make add-stack`, `make
remove-stack`, `make example-off`, `make web-example-off`. Of these, only the owner runs
`bootstrap` (outside `ARGS=--local`), `repo-apply` and `regenerate`.

| ID | Skill | Grants |
| --- | --- | --- |
| S1 | `template-clean` | `Bash(make clean:*)`, `Bash(make down:*)`, `Bash(make up:*)` |
| S2 | `template-db-migrations` | `Bash(make db-revision:*)`, `Bash(make db-migrate:*)`, `Bash(make db-downgrade:*)`, `Bash(make db-reset:*)`, `Bash(make module:*)`, `Bash(make check:*)`, `Bash(git status:*)`, `Bash(git diff:*)` |
| S3 | `template-deps` | `Bash(make deps:*)`, `Bash(make deps-sync:*)`, `Bash(make lint:*)` |
| S4 | `template-docs` | `Bash(make docs-index:*)`, `Bash(make lint:*)` |
| S5 | `template-friction` | `Bash(make template-why:*)` |
| S6 | `template-update` | `Bash(make drift:*)`, `Bash(make update:*)`, `Bash(make regenerate:*)`, `Bash(make check:*)`, `Bash(git status:*)`, `Bash(git diff:*)` |
| S7 | `template-stack` | `Bash(make add-stack:*)`, `Bash(make remove-stack:*)`, `Bash(make check:*)`, `Bash(git status:*)` |
| S8 | `template-module` | `Bash(make module:*)`, `Bash(make module-remove:*)`, `Bash(make module-remove-keep-code:*)`, `Bash(make example-off:*)`, `Bash(make check:*)`, `Bash(make deps:*)`, `Bash(make deps-sync:*)` |
| S9 | `template-web` | `Bash(make web-add:*)`, `Bash(make web-test:*)`, `Bash(make web-types:*)`, `Bash(make web-lint:*)`, `Bash(make web-fix:*)`, `Bash(make web-example-off:*)`, `Bash(make web-check:*)`, `Bash(make module:*)`, `Bash(make module-remove:*)`, `Bash(make check:*)`, `Bash(make urls:*)`, `Bash(git status:*)`, `Bash(git diff:*)` |

Rollback of this decision: revert the pull request. Merging changes nothing outside the repository
except what A1 to A4 do on their own, and that stops with the files.
