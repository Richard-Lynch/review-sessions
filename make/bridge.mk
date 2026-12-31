# managed by template-core: the one entrypoint's plumbing (D63). Every repo includes this file
# unchanged. `make <target>` is the only command people, Claude Code, CI, hooks and docs use:
# - host-only targets (HOST_TARGETS) run here: they act on this checkout's containers or on GitHub
#   as you; a layer adds its own with `HOST_TARGETS += ...` in its stack.mk;
# - every other target, run on the host, re-runs itself in this checkout's devcontainer
#   (tools/dev.py starts it if needed, and rebuilds it first if its config changed); inside the
#   devcontainer (IN_DEVCONTAINER=1) it runs directly. With IS_HEADLESS_HOOK=1 in the environment (a
#   caller that can't wait) it fails at once unless the devcontainer is up and current.
# Every goal is .PHONY, so a file named like a target can never shadow it (TRAP-0017); recipes are
# single tool or script invocations, the logic in devkit-core's `dk` (pinned in the dev image).
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
MAKEFLAGS += --no-builtin-rules --no-print-directory
.DEFAULT_GOAL := help
HOST_TARGETS += bootstrap-local bootstrap-public friction-dry-run bootstrap up down clean urls repo-check repo-apply friction mcp-options
# What a host recipe takes from the command line. It reads them from the environment, never as $(ARGS):
# nothing in a value is run, by make ($(value)) or by the recipe's shell. A layer adds its own.
HOST_VARS += ARGS FILE

# tools/dev.py says itself that python3 is too old, but not that there is none. make looks along PATH
# without starting anything; a directory with a space in its name is left to the shell.
ifneq ($(IN_DEVCONTAINER),1)
ifeq ($(wildcard $(addsuffix /python3,$(subst :, ,$(PATH)))),)
$(if $(shell command -v python3 2>/dev/null),,$(error no python3 on PATH: the host needs Python $(shell sed -n 's/^NEEDS_PYTHON = (\(.*\), \(.*\))/\1.\2/p' tools/dev.py) or later))
endif
$(foreach v,$(HOST_VARS),$(eval override $(v) := $$(value $(v))))
export $(HOST_VARS)
endif

.PHONY: $(HOST_TARGETS)
bootstrap: ## host: a fresh copy to a GitHub repo with green CI (resumable)
bootstrap-local: ## host: bootstrap locally without GitHub
bootstrap-public: ## host: bootstrap a public GitHub repo
bootstrap bootstrap-local bootstrap-public:
	@python3 tools/dev.py --with-args bootstrap $(if $(filter bootstrap-local,$@),--local) $(if $(filter bootstrap-public,$@),--public)
up: ## host: build/start this checkout's devcontainer
	@python3 tools/dev.py run true
down: ## host: stop this checkout's containers (volumes are kept)
	@python3 tools/dev.py down
clean: ## host: remove all this checkout made in Docker (containers, volumes, images)
	@python3 tools/dev.py clean
urls: ## host: where the dev servers' Docker-assigned ports are (starts nothing: `make up` first)
	@python3 tools/dev.py urls
repo-check: ## host: compare GitHub settings with .github/ (needs admin gh, or an admin token in GH_TOKEN)
	@python3 tools/dev.py dk repo check
repo-apply: ## host: apply .github/ rulesets, settings, environments, Pages; it stops at a ruleset no file declares (ARGS="--delete-ruleset <name>" deletes it) (needs admin gh, or an admin token in GH_TOKEN)
	@python3 tools/dev.py --with-args dk repo apply
friction: ## host: report a template problem on template-core from a draft (deduped): FILE=logs/friction-x.md
friction-dry-run: ## host: preview a template problem report: FILE=logs/friction-x.md
friction friction-dry-run:
	$(if $(FILE),,$(error FILE is required: a draft, e.g. make friction FILE=logs/friction-x.md))
	@python3 tools/dev.py --with-args dk friction "$$FILE" $(if $(filter friction-dry-run,$@),--dry-run)

# For `make run`, on the host and inside: make expands the `$` in a variable that it exports, and one
# given on its command line is exported by default.
ifneq ($(filter run,$(MAKECMDGOALS)),)
unexport ARGS
endif

# What a project's targets get from the host, as environment variables, declared in project.mk
# (docs/template/core.md, "Passing a setting or a secret"):
#   FORWARD_ENV += E2E_PORT                       a setting, passed on when it is set
#   SECRET_API_KEY := op://<vault>/<item>/<field>  where 1Password keeps a secret: never its value
#   SECRETS_FOR_sync := API_KEY                   the secrets that `make sync` gets, and it alone
SECRET_TARGETS := $(patsubst SECRETS_FOR_%,%,$(filter SECRETS_FOR_%,$(.VARIABLES)))
SECRET_NAMES := $(sort $(foreach t,$(SECRET_TARGETS),$(SECRETS_FOR_$(t))))
$(foreach n,$(SECRET_NAMES),$(if $(filter op://%,$(firstword $(SECRET_$(n)))),,$(error SECRET_$(n) has to be where 1Password keeps it (op://<vault>/<item>/<field>), never its value)))
$(if $(filter $(HOST_TARGETS),$(SECRET_TARGETS)),$(error a host target gets no secrets (SECRETS_FOR_$(firstword $(filter $(HOST_TARGETS),$(SECRET_TARGETS)))): it can call `op` itself))

ifneq ($(IN_DEVCONTAINER),1)
# On the host: anything else (and `make` alone) runs in the devcontainer. The variables of the
# template's targets (FORWARD_VARS) are passed along for its make's command line, verbatim: unexpanded
# ($(value)), single-quoted for the shell, any ' inside it escaped. A project's settings and secrets
# go by name; tools/dev.py puts them in the environment there.
FORWARD := $(or $(filter-out $(HOST_TARGETS),$(MAKECMDGOALS)),help)
FORWARD_VARS := ARGS PYTHON VERSION ALIAS NAME DESCRIPTION MODULE STACK MSG REV DB KIND WORKER FILE TYPE TEXT TYPED_GOALS
# Each goal runs in a make of its own, which has to know if it was not the only one typed, or was run
# by another make (the level, a number): make/core.mk's FLOOR_OFF.
TYPED_GOALS := $(MAKECMDGOALS) $(filter-out 0,$(MAKELEVEL))
TYPED_GOALS := $(if $(word 2,$(TYPED_GOALS)),$(TYPED_GOALS))
Q := '
quoted = $(Q)$(subst $(Q),$(Q)\$(Q)$(Q),$(1))$(Q)
shell-quote = $(call quoted,$(value $(1)))
$(if $(filter $(FORWARD_VARS) $(FORWARD_ENV),$(SECRET_NAMES)),$(error $(firstword $(filter $(FORWARD_VARS) $(FORWARD_ENV),$(SECRET_NAMES))) is a secret: it can't also be in FORWARD_ENV or be a variable of the template's targets, which others can see))
secret-options = $(foreach n,$(SECRETS_FOR_$(1)),$(call quoted,--secret=$(n)=$(SECRET_$(n))))
# A stack may pass an optional short-lived credential to a named target through the same pipe.
private-options = $(foreach n,$(sort $(PRIVATE_ENV_FOR_$(1))),$(call quoted,--private-env=$(n)))
FROM_HOST = $(foreach n,$(FORWARD_ENV),$(call quoted,--env=$(n))) $(call secret-options,$@) $(call private-options,$@)
# Not for you: what `tools/dev.py mcp` (.mcp.json) asks, as SECRETS_FOR_mcp names the app's token.
mcp-options:
	@printf '%s\n' $(call secret-options,mcp)
.PHONY: $(FORWARD)
$(FORWARD):
	@python3 tools/dev.py run $(FROM_HOST) make $@ $(foreach v,$(FORWARD_VARS),$(if $(value $(v)),$(v)=$(call shell-quote,$(v))))
else
.PHONY: help
help: ## list targets (`make` alone)
	@dk help $(MAKEFILE_LIST)

# Nothing here asks 1Password: the host's make has, or CI has set the variable. A target that needs a
# secret it wasn't given stops, also when another target runs it. The check is in the target's SHELL,
# which make expands before each recipe of the target and of what it needs, so before any of them
# runs. Unlike a prerequisite, it doesn't make a target out of a misspelt name. `override`: a SHELL on
# make's command line is used, but doesn't skip the check.
need-secrets = $(foreach n,$(SECRETS_FOR_$(1)),$(if $(value $(n)),,$(error `make $(1)` needs the secret $(n): run it on the host, which asks 1Password (a target that runs it needs a SECRETS_FOR_ line too); in CI, set $(n) from a secret of the job)))
$(foreach t,$(SECRET_TARGETS),$(eval $(t): override SHELL = $$(call need-secrets,$(t))$(SHELL)))

# ARGS is a command line for this recipe's shell, as typed: with $(value) make expands no `$` in it.
# It isn't passed on, and neither are make's flags: a make that the command starts would obey both.
# A project's own `run` wins without a warning: the recipe is a pattern's, which make takes only for a
# target that has none. It skips patterns for a .PHONY target, so FORCE does that job here.
run: ## run a command line in the devcontainer, from the repo's root: ARGS="python logs/x.py"
ifneq ($(filter run,$(MAKECMDGOALS)),)
.PHONY: FORCE
r%n: FORCE
	$(if $(value ARGS),,$(error ARGS is required, e.g. make run ARGS="python logs/x.py"))
	@unset MAKEFLAGS MFLAGS; $(value ARGS)
endif
endif
