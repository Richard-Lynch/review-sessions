---
# managed by template-core
name: tools
purpose: The host bootstrap (dev.py) and the editor's environments (editor.py), copied into every repo.
owner: template
committed: true
contents: [dev.py, editor.py, protect_venv.py]
---

# tools

Stdlib Python the template owns; `make` runs it (never call it directly). `dev.py` bridges the host
to this checkout's devcontainer and runs `dk` on the host at the dev image's pin. `editor.py` makes
and checks the environments that VS Code uses, on the host and in the devcontainer.
`protect_venv.py` makes shared package files read-only after setup. Every other behaviour is
devkit-core's `dk`, installed in the dev image.
