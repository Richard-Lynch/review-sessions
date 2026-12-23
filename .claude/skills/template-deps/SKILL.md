---
# managed by template-core: updated with the template (lifecycle L11). Your own skills go beside it.
name: template-deps
description: Show or update which modules a Python app module depends on (MODULE.md depends_on). Use when lint reports a stale depends_on or an import through the wrong layer, or the user asks how modules depend on each other.
user-invocable: true
disable-model-invocation: false
allowed-tools:
  - Bash(make deps:*)
  - Bash(make deps-sync:*)
  - Bash(make lint:*)
---

# Module dependencies (L11)

`depends_on` in each `MODULE.md` is derived from the imports: never edit it by hand.

1. `make deps`: each module's declared and actual dependencies, and any difference.
2. `make deps-sync` (or `make deps-sync MODULE=<name>`): rewrites `depends_on` from the imports.
3. `make lint`: import-linter holds every module to its layers, and a module reaches another only
   through that module's `ports/`; a failure names the file, the line and the fix. Fix the import,
   don't loosen the contract.
