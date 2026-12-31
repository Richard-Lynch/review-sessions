# The layers of this repo (template-core)

<!-- managed by template-core: generated from its layers, updated with it. -->

This repo is template-core's core plus the layers below. Each layer's doc says what it
adds, how to work in it (its `make` targets) and the rules for agents. Read the doc of
every layer a change touches. [lifecycles.md](lifecycles.md) lists every lifecycle with
its target and skill.

| Layer | What it is |
| --- | --- |
| [core](core.md) | What every repo has - the Makefile and its composite targets, the devcontainer, CI, the template's updates and the self-describing docs. |
| [db](db.md) | The db stack - Postgres for this checkout's devcontainer, and how the app reaches it. |
| [python](python.md) | The python stack - the package, its tests, its tool config and its make targets. |
| [web](web.md) | The web stack - the React app, its tests, its tool config and its make targets. |
