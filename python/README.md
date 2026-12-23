<!-- Seeded by template-core: this file is yours. -->
# review-sessions (python)

Reusable review sessions for people and agents over REST, MCP and web

The Python app: the package in `src/review_sessions/`, its tests in `tests/`. Run everything
through `make` from the repo root (`make` lists the targets; the python ones start with `python-`).

The root `README.md` still describes the repository before this service landed; it is left
unchanged on purpose until https://github.com/Richard-Lynch/review-sessions/issues/17
(`docs/operational-config.md` says why). This file and `REPO.md` describe the service as it is.

## Actor tokens

The app starts only with `REVIEW_SESSIONS_ACTOR_TOKENS` set: a JSON list of the actors the server
trusts, each `{"token": ..., "id": ..., "kind": "human" | "agent"}`. A caller is the actor its
`Authorization: Bearer <token>` names. No body, argument or other header can name an actor. Tokens
are at least 16 characters, unique, and never logged or echoed. Ids are plain path segments (no
spaces, `/`, `?`, `#`, `%` or `\`). Keep real tokens in a secrets manager, never in a committed file.
A fictional example:

```json
[
  {"token": "<a long random secret>", "id": "ada.owner", "kind": "human"},
  {"token": "<another long random secret>", "id": "drafting-agent", "kind": "agent"}
]
```

The `kind` matters. Only a human reviewer decides with the owner and signs. An agent that opens a
session may grant roles only to configured humans.

## Running it locally

The app needs `REVIEW_SESSIONS_ACTOR_TOKENS`, a JSON list of bearer tokens and the actor each one
speaks for, and it refuses to start without it. Host `make` passes no app settings into the
devcontainer, so plain `make serve` stops at startup. For local use there are two dev-only targets
(`project.mk`):

- `make demo-tokens` writes fresh random tokens for the walkthrough's fictional people to
  `logs/demo-tokens.json`. The file is gitignored and readable only by you, and no token is
  printed.
- `make demo` runs `make serve` with those tokens. `make urls` gives its address.

`docs/review-walkthrough.md` walks through two review rounds against it, over REST, MCP and the
web reviewer.

**What the checked-in MCP entry (`.mcp.json`) can reach.** The stdio bridge (`tools/dev.py mcp`)
starts the server with `make serve` when nothing answers. That fails without the token list, so
run `make demo` first. The bridge sends no `Authorization` header, so it reaches only the
unauthenticated review skill tools (`review_*`). Every `sessions_*` tool answers 401 through it. To
use the session tools from an MCP client, connect straight to `/mcp` at the address `make urls`
gives, with `Authorization: Bearer <token>`.
