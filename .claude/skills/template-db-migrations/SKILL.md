---
# managed by template-core: updated with the template (lifecycle L13). Your own skills go beside it.
name: template-db-migrations
description: Change this app's database schema through make - write, apply, undo or reset Alembic migrations on this checkout's Postgres. Use when the user adds or changes a table, a row model or a column, asks for a migration, or the gate fails on `alembic check`.
user-invocable: true
disable-model-invocation: false
allowed-tools:
  - Bash(make db-revision:*)
  - Bash(make db-migrate:*)
  - Bash(make db-downgrade:*)
  - Bash(make db-reset:*)
  - Bash(make module:*)
  - Bash(make check:*)
  - Bash(git status:*)
  - Bash(git diff:*)
---

# Database migrations (L13)

Rows are SQLAlchemy models (subclasses of `Base` from `modules/common/adapters/db.py`) in a module's
`adapters/db.py`, behind the repository port in its `ports/outbound.py`. Alembic's revisions are in
`python/src/<package>/migrations/versions/`, on the branch named after the package.
`docs/template/db.md` has the details.

1. A new module with a repository: `make module NAME=<name> DB=1`.
2. Change the rows, then `make db-revision MSG="what changed"`: it migrates this checkout's
   database, then autogenerates the revision on the project's branch. Read it (autogenerate misses
   renames and data moves) and commit it with the rows.
3. `make db-migrate` applies every head (`make setup` runs it too). `make db-downgrade
   REV=<package>@base` (or a revision) goes back; `make db-reset` empties this checkout's database and
   migrates it again.
4. `make check`: `tests/test_migrations.py` runs the migrations up, `alembic check` (a row changed
   without a revision fails it), down and up again on a fresh database.

Never edit a revision that has been applied elsewhere: write a new one.
