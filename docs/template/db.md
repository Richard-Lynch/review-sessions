# Postgres (template-core)

<!-- managed by template-core: updated with the template; put your own notes elsewhere in docs/. -->

The db stack runs Postgres 18 as the `db` service of this checkout's compose project
(`db/services.yaml`). The devcontainer waits for it and reads its address from `DATABASE_URL`
(`compose.yaml`; `db/.env.example` for anywhere else). The data is this checkout's own volume:
`make down` keeps it, `make clean` removes it.

## With a python app

| Piece                                 | Where                                              | Owner    |
| ------------------------------------- | -------------------------------------------------- | -------- |
| `Base`, `sessions()`, `transaction()` | `modules/common/adapters/db.py`                    | yours    |
| Alembic's environment and template    | `src/<package>/migrations/{env.py,script.py.mako}` | template |
| Revisions                             | `src/<package>/migrations/versions/`               | yours    |
| Test databases and sessions           | `python/conftest.py` (`db_sessions`)               | template |
| The migrations' round trip            | `python/tests/test_migrations.py`                  | template |

- **A module's repository** is a driven port in its `ports/outbound.py` (an async `Protocol`), its
  SQLAlchemy implementation in `adapters/db.py` (rows subclass `Base`; map them to the domain models
  with `Model.model_validate(row, from_attributes=True)`), and an in-memory fake in its tests.
  `module.py` wires the real one with `sessions()`. `make module NAME=x DB=1` makes this shape;
  the hello example's `EchoLog` is one.
- **Rows:** `Base` is `MappedAsDataclass`, so every row has a typed constructor: mark the primary
  key and server-side defaults `init=False`. Timestamps are `timestamptz`. Name tables
  `<module>_<rows>`.
- **Revisions:** change the rows, then `make db-revision MSG="add notes"`: it migrates this
  checkout's database, autogenerates the revision on the project's branch (named after the
  package), and formats it. Read it before committing. `make db-migrate` (also in `make setup`)
  applies every head; `make db-downgrade REV=...` goes down to a revision (`<package>@base`:
  before the project's first); `make db-reset` empties this checkout's database and migrates it
  again.
- **The gate:** `tests/test_migrations.py` migrates a fresh database up, runs `alembic check` (a row
  changed without a revision fails it), down to base and up again.
- **Tests that need Postgres** are marked `integration` and take `db_sessions`: each xdist worker
  has its own database, migrated once, and each test's writes are rolled back (a commit becomes a
  savepoint).
- **The example** is hello's `EchoLog` and its own Alembic branch (`hello`). `make example-off`
  migrates its table away before removing it; remove it before your revisions depend on its table.
- **Removing the stack:** `make remove-stack STACK=db` takes out everything the template wrote,
  the seeds in `common` too while they are as rendered; an edited one stays, and the command names
  it. Delete your repositories and revisions before `make check`.
