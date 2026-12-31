---
# Seeded by template-core: yours.
# Validated frontmatter (a flat YAML subset). `depends_on` is written by `make deps-sync` only.
name: common
summary: Generic ports and adapters every module may use (the clock).
owner: project
status: active
depends_on: []
interfaces: []
---

# common

Shared code every module may import without declaring it. It stays generic: `common` imports no
other module (`make deps` checks it), so anything specific to one module belongs in that module.

- `ports/outbound.py`: `Clock`, the driven port for the current time (tests pass a fixed clock).
- `adapters/clock.py`: `SystemClock`, the real clock (UTC).
- `adapters/db.py`: Postgres through SQLAlchemy: `Base` for every module's rows, `sessions()` (the
  app's session factory, from `DATABASE_URL`, which has no default), `transaction()` and
  `app_database_url()` (the address itself). A module's repository takes a session factory; tests
  pass `db_sessions` (python/conftest.py), rolled back after each test.

Talking to another system is an integration module (`make module KIND=integration`), over the
template's own `outbound` package (the HTTP client, its timeouts and the error taxonomy).
