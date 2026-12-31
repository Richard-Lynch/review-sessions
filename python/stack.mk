# managed by template-core: the python stack's targets. The root Makefile includes every */stack.mk;
# this one feeds the composites (`make setup`, `lint`, `check`, `fix`, `test`, `audit`, `upgrade`).
# Stack-internal targets are `python-*`; lifecycle and CI verbs keep their plain names.
HOST_TARGETS += python-image
HOST_VARS += PYTHON_IMAGE

# The stage `make smoke` probes, built for this machine's platform under the name the caller gives:
# .github/workflows/image.yml builds what it publishes with this target (docs/template/python.md).
# The name is PYTHON_IMAGE, the stack's own: a variable `IMAGE` of the project's stays the project's.
# It is read from the environment (HOST_VARS), so nothing in it is run. `make clean` finds a local
# build by the checkout label, and removes it by its id: the label with the image's own name keeps
# that id from being the smoke test's image, or this target's under another name, which Docker
# refuses to remove by an id that two names share. In a GitHub job the image also names the
# repository and the commit it was built from, and GitHub links the package to the repository by
# that source label: both come from the job's environment, since an address rendered from the
# answers would go stale when the repository moves.
python-image: ## host: build the app's production image (python/Dockerfile, the stage `make smoke` probes) for this machine's platform: [PYTHON_IMAGE=name:tag]
	docker build --target prod --tag "$${PYTHON_IMAGE:-review-sessions:local}" \
		--label "template-core.checkout=$$(pwd -P)" \
		--label "template-core.image=$${PYTHON_IMAGE:-review-sessions:local}" \
		$${GITHUB_REPOSITORY:+--label "org.opencontainers.image.source=$${GITHUB_SERVER_URL:-https://github.com}/$$GITHUB_REPOSITORY" --label "org.opencontainers.image.revision=$$GITHUB_SHA"} \
		python

ifeq ($(IN_DEVCONTAINER),1)
UV := uv --directory python
STACK_SETUP += python-setup
STACK_PREK += python/
STACK_LINT += python-lint
STACK_CHECK += python-check
STACK_FIX += python-fix
STACK_TEST += python-test
STACK_AUDIT += python-audit
STACK_UPGRADE += python-upgrade
STACK_SETUP += db-migrate

.PHONY: python-setup python-check python-lint python-types python-test python-fix python-audit
.PHONY: python-upgrade
.PHONY: python-add test-on test-live

# Compiled as they are installed: Python writes no bytecode in the devcontainer (the image's
# PYTHONDONTWRITEBYTECODE keeps it out of the checkout), so otherwise every run would compile the
# dependencies again. A flag here, not UV_COMPILE_BYTECODE: with that, each `uv run` checks every
# installed file (https://github.com/Richard-Lynch/template-core/issues/313).
python-setup: ## python: install dependencies (creates/refreshes python/uv.lock; CI's UV_LOCKED=1 fails a stale one)
	$(UV) sync --all-groups --compile-bytecode

python-check: python-lint python-types python-test ## python: the stack's gate (CI's python job)

python-lint: ## python: its prek hooks (ruff, import rules, ...) over python/, ast-grep rule tests, deptry
	python3 make/prek_lint.py python/
	$(UV) run ast-grep test --skip-snapshot-tests
	$(UV) run deptry src

python-types: ## python: pyrefly
	$(UV) run pyrefly check

# With ARGS, coverage is measured but not held to the floor (FLOOR_OFF: make/core.mk).
PYTEST = pytest $(if $(FLOOR_OFF),--cov-fail-under=0) $(ARGS)
# Each run's coverage data goes in a new directory, removed at the end: a run stopped early (`-x`)
# leaves data files behind, and pytest-cov deletes those beside its own, a running run's too. Not with
# `--cov-append`, which adds to the last run's data. `|| true`: the tests' exit status stands.
OWN_COVERAGE = $(if $(findstring --cov-append,$(ARGS)),,data=$$(mktemp -d /tmp/coverage.XXXXXX); trap 'rm -rf "$$data" || true' EXIT; COVERAGE_FILE="$$data/.coverage")
python-test: ## python: pytest + coverage; with pytest's arguments, no coverage floor: ARGS="-k <name> -x"; one test 50 times: ARGS="<test id> --count=50"
	$(OWN_COVERAGE) $(UV) run $(PYTEST)
	$(FLOOR_NOTE)

test-live: ## python: only the live tests (real services, credentials from the environment): [ARGS=...]
	$(UV) run pytest -m live --no-cov $(ARGS) || test $$? -eq 5 # 5: no live tests (yet)

python-fix: ## python: format + autofix
	$(UV) run ruff format
	$(UV) run ruff check --fix

python-audit: ## python: known vulnerabilities in the locked dependencies
	$(UV) audit

python-upgrade: ## python: upgrade every dependency inside the cooldown
	$(UV) lock --upgrade

python-add: ## python: add dependencies inside the cooldown: ARGS="httpx2" or ARGS="--dev x"
	$(if $(ARGS),,$(error ARGS is required, e.g. make python-add ARGS=httpx2))
	$(UV) add $(ARGS)

test-on: ## python: tests on another interpreter in its own venv: PYTHON=3.13 [ARGS=...]
	$(if $(PYTHON),,$(error PYTHON is required, e.g. make test-on PYTHON=3.13))
	$(OWN_COVERAGE) UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/tmp/venv-$(PYTHON) $(UV) run --locked --all-groups --python $(PYTHON) $(PYTEST)
	$(FLOOR_NOTE)

.PHONY: serve smoke python-smoke module module-remove module-remove-keep-code deps deps-sync example-off
serve: ## python: dev server with reload (REST /api, OpenAPI /docs, MCP /mcp); `make urls` for its address
	$(UV) run uvicorn review_sessions.main:app --reload --reload-dir src --host 0.0.0.0 --port 8000

# CI's smoke job (python.yml, `smoke: true`) runs `smoke`. It has no recipe here, so a recipe for it in
# project.mk runs after python-smoke and doesn't replace it. SMOKE_JOB tells the root Makefile that
# this repo has the job, for the project's SMOKE_CHECKS.
SMOKE_JOB := yes
smoke: python-smoke ## python: build the prod image (python/Dockerfile), start it, probe it, remove it; then this project's SMOKE_CHECKS
python-smoke:
	dk python smoke

module: ## python: add a module of a kind (`make module` alone lists them): NAME=notes [KIND=feature] [STACK=python] [DESCRIPTION="Search notes."] [DB=1: with a repository]
	$(if $(value NAME),,@dk module kinds; echo 'NAME is required, e.g. make module NAME=notes [KIND=integration]' >&2; exit 2)
	dk module new "$$MODULE_NAME" --kind $(or $(KIND),feature) $(if $(STACK),--stack $(STACK)) $(if $(value DESCRIPTION),--description "$$MODULE_DESCRIPTION") $(if $(DB),--db) $(if $(WORKER),--worker)
	dk docs index
# Through the environment, verbatim: $(value) keeps make from expanding a $ in them, and the shell
# expands them inside double quotes once, as data.
module: export MODULE_NAME := $(value NAME)
module: export MODULE_DESCRIPTION := $(value DESCRIPTION)

module-remove: ## python: remove a module, its tests, registry lines and index entry: NAME=notes
module-remove-keep-code: ## python: remove a module but keep its code: NAME=notes
module-remove module-remove-keep-code:
	$(if $(value NAME),,$(error NAME is required, e.g. make module-remove NAME=notes))
	dk module remove "$$MODULE_NAME" $(if $(filter module-remove-keep-code,$@),--keep-code) $(ARGS)
module-remove module-remove-keep-code: export MODULE_NAME := $(value NAME)

# A database that ran the example's migration loses its table at its next upgrade
# (migrations/env.py). The file comes back if one of the project's revisions builds on it: Alembic
# loads them all before (or this stops with its error, nothing changed), not without the file, and
# again with it.
EXAMPLE_REVISION := python/src/review_sessions/migrations/versions/hello_0001_echoes.py
example-off: ## python: remove the hello example for good, web's half too if there is one (clean tree only; same template version), then the gate
	$(UV) run alembic heads > /dev/null
	copier update --defaults --vcs-ref :current: --data python_example=false $(if $(wildcard web/stack.mk),--data web_example=false)
	dk module remove hello
	@$(UV) run alembic heads > /dev/null 2>&1 || { git checkout HEAD -- $(EXAMPLE_REVISION) && \
		$(UV) run alembic heads > /dev/null && \
		echo "example-off: kept $(EXAMPLE_REVISION), which a revision of yours builds on. It is yours now, and so is its table, hello_echoes."; }
	$(MAKE) db-migrate
	$(MAKE) check ARGS=

deps: ## python: each module's declared (MODULE.md depends_on) and actual imports, and any differences
	dk deps show

deps-sync: ## python: rewrite depends_on from the imports (the only writer of it), then REPO.md's index: [MODULE=notes]
	dk deps sync $(if $(MODULE),--module $(MODULE))
	dk docs index

.PHONY: db-migrate db-revision db-downgrade db-reset
# Alembic (python/pyproject.toml [tool.alembic]) on this checkout's database (DATABASE_URL).
# The project's revisions are one branch, named after the package; the hello example's is its own.
DB_BRANCH := review_sessions
DB_VERSIONS := src/review_sessions/migrations/versions

db-migrate: ## db: migrate this checkout's database to every head (`make setup` runs it)
	$(UV) run alembic upgrade heads

db-revision: ## db: write a revision for the rows' changes (autogenerated; migrated first): MSG="add notes"
	$(if $(value MSG),,$(error MSG is required, e.g. make db-revision MSG="add notes"))
	$(UV) run alembic upgrade heads
	$(UV) run alembic revision --autogenerate -m "$$REVISION_MESSAGE" --version-path $(DB_VERSIONS) \
		$$($(UV) run alembic heads | grep -q '($(DB_BRANCH))' \
		&& echo --head $(DB_BRANCH)@head || echo --head base --branch-label $(DB_BRANCH))
db-revision: export REVISION_MESSAGE := $(value MSG)

db-downgrade: ## db: migrate this checkout's database down to REV: REV=<revision> (or review_sessions@base)
	$(if $(REV),,$(error REV is required, e.g. make db-downgrade REV=$(DB_BRANCH)@base))
	$(UV) run alembic downgrade $(REV)

db-reset: ## db: empty this checkout's database (its public schema), then migrate it to every head
	$(UV) run python -m review_sessions.migrations.reset
endif
