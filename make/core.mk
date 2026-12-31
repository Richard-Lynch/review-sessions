# managed by template-core: the core's targets. The root Makefile includes this file first, then
# every */stack.mk; like each of them, it feeds the composites (`make setup`, `lint`, `check`)
# through the STACK_* lists. Its leaf targets end in `-core`; the repo-wide verbs keep plain names.

# The environments VS Code uses on the host, each a venv of the checkout's own as locked. Outside the
# `ifeq`, and in HOST_TARGETS: the devcontainer has its own at the same paths (compose.yaml), which
# `make setup` makes. A stack adds a step of its own as a prerequisite (ansible/stack.mk).
HOST_TARGETS += editor editor-sync
.PHONY: editor editor-sync
editor: editor-sync ## host: make the environments VS Code uses outside the devcontainer (<project>/.venv, as locked) and check them (needs uv)
	@python3 tools/editor.py check
editor-sync:
	@python3 tools/editor.py sync

ifeq ($(IN_DEVCONTAINER),1)
STACK_SETUP += setup-core
STACK_LINT += lint-core
STACK_CHECK += check-core

.PHONY: editor-check setup-core lint-core docs-index drift update regenerate template-why add-stack remove-stack

# With ARGS typed after a test target, and only test targets as goals, the coverage floor is not
# applied. Everything else keeps it: no ARGS, `make check`, a make run by another make, and ARGS from
# the environment or project.mk (but the host's bridge passes those on as if typed). TYPED_GOALS, the
# bridge's, can only add goals, and MAKELEVEL a number that is no target: neither turns the floor off.
FLOOR_OFF = $(and $(filter command,$(origin ARGS)),$(strip $(ARGS)),$(if $(filter-out test test-on $(STACK_TEST),$(MAKECMDGOALS) $(TYPED_GOALS) $(filter-out 0,$(MAKELEVEL))),,yes))
FLOOR_NOTE = $(if $(FLOOR_OFF),@echo "ARGS was given: the coverage floor was not applied; \`make check\` applies it")

setup-core:
	git config core.hooksPath .githooks

editor-check: ## say which Python, Ansible and lint versions and ansible.cfg VS Code has in here; fail if one isn't as locked (`make editor` on the host)
	@python3 tools/editor.py check

# The core's prek hooks over every file git doesn't ignore, new ones included (each layer's prek
# project runs in its own lint).
lint-core:
	python3 make/prek_lint.py $(addprefix --skip ,$(STACK_PREK))
	dk docs check

docs-index: ## rewrite REPO.md's index and required-checks table from every PURPOSE.md, MODULE.md and ruleset (`make lint` fails if stale)
	dk docs index

drift: ## fail if a newer template-core version exists (`make update` takes it)
	@copier check-update --quiet || { status=$$?; copier check-update; \
		echo "take it with \`make update\` (Renovate also opens it as a PR)"; exit $$status; }

# Each sub-make clears ARGS, or copier's arguments would reach pytest
# (https://github.com/Richard-Lynch/template-core/issues/189).
update: ## take a template-core version, refresh REPO.md's index, then the gate: [VERSION=v2.0.0] [ARGS="-d reseed=[python]"]
	copier update --defaults $(if $(VERSION),--vcs-ref $(VERSION)) $(ARGS)
	$(MAKE) setup ARGS=
	dk docs index
	$(MAKE) check ARGS=

regenerate: ## re-apply the template with the stored answers: owned files are the template's again, seeds and your code stay (clean tree only): [VERSION=v2.0.0]
	@git diff --quiet HEAD || { echo "regenerate: commit or stash your changes first" >&2; exit 1; }
	copier recopy --defaults --overwrite $(if $(VERSION),--vcs-ref $(VERSION))
	$(MAKE) setup ARGS=
	dk docs index
	$(MAKE) check ARGS=

template-why: ## is this path the template's? its owner (owned, seeded, example, project), layer, template version, local edits: FILE=Makefile
	$(if $(FILE),,$(error FILE is required, e.g. make template-why FILE=Makefile))
	dk template-why $(FILE)

add-stack: ## add a stack and its seeds (clean tree only); the next host `make` rebuilds: STACK=python
	dk stack add $(STACK)

remove-stack: ## remove a stack's directory and wiring (clean tree only): STACK=python
	dk stack remove $(STACK)
endif
