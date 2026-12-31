# managed by template-core: `make` lists targets; `make check` is the gate (D63).
# This file holds only the composites, the same in every repo. The core's targets are in make/core.mk,
# each stack's in <stack>/stack.mk. Each feeds the composites through the per-verb lists STACK_SETUP,
# STACK_LINT, STACK_CHECK, STACK_FIX, STACK_TEST, STACK_AUDIT and STACK_UPGRADE (not LINT etc.: make
# predefines some of those). A stack's STACK_CHECK entry is its whole gate (`<stack>-check`, the core's
# `check-core`), which its CI caller runs (.github/workflows/<stack>.yml); a check that needs the full
# history (the python library's changelog fragments) goes in STACK_CHECK_CORE, which the core's job
# runs with every commit fetched. A stack with its own prek project adds it to STACK_PREK (`python/`),
# and the core's hooks skip it. This project's own targets go in project.mk (seeded; yours), never
# here. The stacks' files and project.mk come before the bridge, so a `HOST_TARGETS += x` in them
# reaches it; each keeps its devcontainer targets inside `ifeq ($(IN_DEVCONTAINER),1)`.
include make/core.mk
include $(sort $(wildcard */stack.mk))
-include project.mk
include make/bridge.mk

ifeq ($(IN_DEVCONTAINER),1)
.PHONY: setup check check-core lint fix test audit upgrade

setup: $(STACK_SETUP) ## install every layer's dependencies and the git hooks (postCreate)
	@python3 tools/editor.py sync
	@python3 tools/editor.py check
	@python3 tools/protect_venv.py

check: $(STACK_CHECK) ## the gate: everything CI checks (the core's and each layer's); `make fix` first: a file that needs formatting fails it
	@:

check-core: lint-core $(STACK_CHECK_CORE) ## the core's gate (CI's core job, full history): its lint, the layers' history checks, then gitleaks over every commit
	gitleaks git --redact --no-banner

# This project's own end-to-end checks (`SMOKE_CHECKS += e2e` in project.mk) run in a required CI job:
# the app's smoke job (`make smoke`), after its own check, or the core's job in a repo without an app.
# make itself stops at a name without a rule, unless a file or directory has that name: that one is
# .PHONY, so that its recipe always runs, and a dry run first shows that there is one.
SMOKE_PATHS := $(wildcard $(SMOKE_CHECKS))
.PHONY: $(SMOKE_PATHS) $(SMOKE_PATHS:%=has-recipe-%)
$(if $(SMOKE_JOB),smoke,check-core): $(SMOKE_PATHS:%=has-recipe-%) $(SMOKE_CHECKS)
$(SMOKE_PATHS:%=has-recipe-%): has-recipe-%:
	@[ -n "$$($(MAKE) -sn $*)" ] || { echo "SMOKE_CHECKS names $*, a path here but no target with a recipe" >&2; exit 2; }

lint: $(STACK_LINT) ## every prek hook over every file git doesn't ignore (each layer's too), then each layer's lint
	@:

fix: $(STACK_FIX) ## format + autofix every layer
	@:

test: $(STACK_TEST) ## every layer's tests; with ARGS, use one layer's own target (python-test, web-test)
	@:

audit: $(STACK_AUDIT) ## known vulnerabilities in every layer's locked dependencies
	@:

# A recipe that runs the gate (or setup) clears ARGS: a command-line variable reaches every sub-make,
# so `make update ARGS="-d reseed=[python]"`'s copier arguments would become pytest's
# (https://github.com/Richard-Lynch/template-core/issues/189).
upgrade: $(STACK_UPGRADE) ## upgrade every layer's dependencies inside the cooldown, then run the gate
	$(MAKE) check ARGS=
endif
