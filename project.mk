# This project's own make targets (seeded by template-core; yours to change). Document each with
# `## ` so `make help` lists it. Keep recipes to single tool or script invocations (logic goes in
# tools/ or a stack's code). The root Makefile includes this file on the host and in the
# devcontainer, before the bridge:
# - most targets go inside the `ifeq` below: on the host, the bridge re-runs them in the devcontainer;
# - a target that must run on the host (it needs your git or gh credentials, or Docker as you) goes
#   outside it, listed in HOST_TARGETS.
#
# HOST_TARGETS += release
# .PHONY: release
# release: ## host: tag and push a release: VERSION=v1.2.3
# 	python3 tools/dev.py dk release tag $(VERSION)

ifeq ($(IN_DEVCONTAINER),1)
# The walkthrough's demo (docs/review-walkthrough.md): throwaway tokens for fictional people in the
# gitignored logs/, then the dev server with them. The app still fails to start without a mapping.
# The .mcp.json bridge sends no Authorization header, so its sessions tools answer 401
# (https://github.com/Richard-Lynch/template-core/issues/280): to act as a demo person over MCP,
# point a streamable-HTTP MCP client at the app's /mcp with that person's Bearer token (walkthrough,
# "Reaching the MCP tools with a demo token").
DEMO_TOKENS := $(CURDIR)/logs/demo-tokens.json

.PHONY: demo-tokens demo
demo-tokens: ## walkthrough: write fresh demo bearer tokens (fictional people) to logs/demo-tokens.json
	uv --directory python run python -m review_sessions.demo_tokens "$(DEMO_TOKENS)"

demo: ## walkthrough: `make serve` with the demo tokens (`make demo-tokens` first); `make urls` for its address
	REVIEW_SESSIONS_ACTOR_TOKENS="$$(cat "$(DEMO_TOKENS)")" $(MAKE) serve

# .PHONY: seed
# seed: ## load example data
# 	uv --directory python run python -m mypackage.seed
endif
