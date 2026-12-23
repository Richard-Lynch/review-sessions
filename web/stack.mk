# managed by template-core: the web stack's targets. The root Makefile includes every */stack.mk;
# this one feeds the aggregates (`make setup`, `lint`, `check`, `fix`, `test`, `audit`, `upgrade`).
# Stack-internal targets are `web-*`; each is one of workflows-web's jobs too (`web-lint`, ...).
# The dev server is compose's `web` service (web/services.yaml): `make urls` for its address.
ifeq ($(IN_DEVCONTAINER),1)
PNPM := pnpm --dir web
STACK_SETUP += web-setup
STACK_PREK += web/
STACK_LINT += web-lint
STACK_CHECK += web-check
STACK_FIX += web-fix
STACK_TEST += web-test
STACK_AUDIT += web-audit
STACK_UPGRADE += web-upgrade

.PHONY: web-setup web-check web-lint web-types web-test web-build web-fix web-audit web-upgrade web-add
.PHONY: web-example-off

web-setup: ## web: install dependencies (creates/refreshes web/pnpm-lock.yaml; CI fails a stale one)
	$(PNPM) install

web-check: web-lint web-types web-test web-build ## web: the stack's gate (CI's web jobs, one each)

web-lint: ## web: its prek hooks (Prettier, ESLint with the module layers, the lockfile) over web/
	prek run --all-files web/

web-types: ## web: tsc
	$(PNPM) exec tsc

web-test: ## web: Vitest + coverage; extra Vitest args: ARGS="src/App.test.tsx"
	$(PNPM) exec vitest run --coverage $(ARGS)

web-build: ## web: the production bundle into web/dist/
	$(PNPM) exec vite build

web-fix: ## web: format + autofix
	$(PNPM) exec prettier --write .
	$(PNPM) exec eslint --fix .

web-audit: ## web: known vulnerabilities in every locked dependency (accepted ones: pnpm-workspace.yaml)
	$(PNPM) audit

web-upgrade: ## web: upgrade every dependency inside its range and the cooldown
	$(PNPM) update

web-add: ## web: add dependencies inside the cooldown (exact versions): ARGS="zod" or ARGS="-D x"
	$(if $(ARGS),,$(error ARGS is required, e.g. make web-add ARGS=zod))
	$(PNPM) add $(ARGS)

web-example-off: ## web: remove the hello example for good (clean tree only; same template version), then the gate
	copier update --defaults --vcs-ref :current: --data web_example=false
	$(MAKE) check

# Without a python app (its `make module` renders both halves of a feature), web's own.
ifeq ($(wildcard python/src/*/registry.py),)
.PHONY: module module-remove
module: ## web: add a module (domain, ports, adapters, ui, tests; App.tsx finds it): NAME=notes [DESCRIPTION="Notes."]
	$(if $(value NAME),,@dk module kinds; echo 'NAME is required, e.g. make module NAME=notes' >&2; exit 2)
	dk module new "$$MODULE_NAME" --kind feature --stack web $(if $(value DESCRIPTION),--description "$$MODULE_DESCRIPTION")
module: export MODULE_NAME := $(value NAME)
module: export MODULE_DESCRIPTION := $(value DESCRIPTION)

module-remove: ## web: remove a module (its directory): NAME=notes
	$(if $(value NAME),,$(error NAME is required, e.g. make module-remove NAME=notes))
	dk module remove "$$MODULE_NAME"
module-remove: export MODULE_NAME := $(value NAME)
endif
endif
