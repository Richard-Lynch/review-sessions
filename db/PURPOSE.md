---
# managed by template-core
name: db
purpose: The db stack - Postgres for this checkout's devcontainer, and how the app reaches it.
owner: template
committed: true
contents: [services.yaml, .env.example]
---

# db

The db layer of template-core: Postgres 18 in this checkout's compose project, a service the
devcontainer waits for. Everything here is the template's (owned, updated by `make update`):

- `services.yaml`: the `db` service (`compose.yaml` includes it; `dev` gets `depends_on` and
  `DATABASE_URL`). Its data is this checkout's `pgdata` volume: worktrees never share a database,
  `make down` keeps it and `make clean` removes it.
- `.env.example`: what the app reads (`DATABASE_URL`), for wherever it runs outside the
  devcontainer.

With a python app, the db layer also adds SQLAlchemy + Alembic in `python/`: the engine and
session plumbing in the `common` module, migrations in `src/<package>/migrations/`, a repository
port in the scaffold (`make module NAME=x DB=1` makes one), and `make db-migrate`, `db-revision`,
`db-downgrade` and `db-reset`. `docs/template/db.md` says how to use them.
