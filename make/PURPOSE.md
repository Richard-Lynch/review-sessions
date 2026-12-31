---
# managed by template-core
name: make
purpose: The make bridge every repo includes, so `make <target>` works the same on the host and in the devcontainer.
owner: template
committed: true
contents: [bridge.mk, core.mk, prek_lint.py]
---

# make

`bridge.mk` runs host-only targets on the host and every other target in this checkout's
devcontainer. `core.mk` holds the core's targets; each stack's are in its `<stack>/stack.mk`,
the composites (`setup`, `check`, ...) in the root `Makefile`, and the project's own in
`project.mk`. `prek_lint.py` runs the hooks for each layer's lint, over new files as well as tracked
ones.
