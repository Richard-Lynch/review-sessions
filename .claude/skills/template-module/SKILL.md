---
# managed by template-core: updated with the template (lifecycles L2, L9a, L9c). Your own skills go beside it.
name: template-module
description: Add a module to this Python app, remove one, or turn off the hello example, through make. Use when the user wants a new feature area, module, bounded context, REST or MCP tool group, or to delete a module or the hello example.
user-invocable: true
disable-model-invocation: false
allowed-tools:
  - Bash(make module:*)
  - Bash(make module-remove:*)
  - Bash(make module-remove-keep-code:*)
  - Bash(make example-off:*)
  - Bash(make check:*)
  - Bash(make deps:*)
  - Bash(make deps-sync:*)
---

# Modules (L2, L9a, L9c)

An app is modules under `python/src/<package>/modules/`, each hex-layered
`domain < ports < application < adapters` with its `MODULE.md`; `common/` is shared by all.

## Add one (L2)

1. `make module NAME=<snake_name> [DESCRIPTION="One line."]`: renders the module template with
   its layers, the app's interfaces (REST, MCP, CLI), tests and MODULE.md, registers it and
   refreshes REPO.md's index. With the cli interface its commands are `<app> <module> <command>`
   (`adapters/cli.py`; `cli.py` mounts every registered module's, no markers). For commands only
   (admin, ops, backfills) use `KIND=cli`: no REST or MCP adapters.
2. Write the domain models, the use cases in `ports/inbound.py`, the service in
   `application/service.py`, and the adapters; keep its tests passing.
3. `make deps-sync MODULE=<name>` once it imports another module, then `make check`.

## Remove one (L9a)

`make module-remove NAME=<name>` deletes its code, tests, registry lines and index entry
(`make module-remove-keep-code NAME=<name>` unregisters it only), then `make check`.

## Turn the example off (L9c)

`make example-off` on a clean tree removes hello for good (it never comes back on update) and runs
the gate. With the web stack it removes web's hello too (`make web-example-off` removes only that
one). Move anything you want out of `modules/hello/` first.
