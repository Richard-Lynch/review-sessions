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

- **`DATABASE_URL`:** required. It has no default, so without it the server, the worker and the
  migrations stop when they start, with an error that names it, and connect to nothing. They also
  stop at an address that SQLAlchemy or libpq can't read (`postgres://`, which must be
  `postgresql://`, or `h1:1,h2:2`, which must be `?host=h1,h2&port=1,2`), or in which they
  read different passwords (a `/` that isn't percent-encoded). These errors don't show the address,
  since it holds the password. A mistyped address that both read alike may still show part of the
  password in a connection error, so percent-encode its special characters. And
  `PYDANTIC_SETTINGS_DEBUG=1`, with the `pydantic_settings` logger at DEBUG, logs the whole address,
  from the variable or the file: never set it in a deployment. The devcontainer, the tests, CI and
  `make smoke` get `DATABASE_URL` from `compose.yaml`; a deployment sets its own.
  - A deployment can give it as a file instead, `/run/secrets/DATABASE_URL`, which keeps the
    password out of `docker inspect`: see "From a secret file" below.
  - The server's check is a line in your `main.py`. If you added this stack to an existing app, add
    `sessions().bind_engine()` (from `common/adapters/db.py`) as the first line of `lifespan`;
    `tests/test_migrations.py` fails without it as soon as the app has a revision.
  - `sessions()` reads it when the first session opens, so `<app> --help` and `<app> version` work
    without it. A command that opens a session needs it; with the `worker` interface every module's
    command does, since `run_command` opens the job queue.
  - Your own code that needs the address, for a connection of its own or the host's name, calls
    `app_database_url()` (in `common/adapters/db.py`), wherever the address came from. It gives
    SQLAlchemy's `URL`, for `create_engine(...)`, `make_engine(...)` or `.host`; printed, it shows
    `***` for the password, unless that is in the query (`?password=`). Call it when the code runs,
    never at import, or `--help` needs a database.
- **The rule for agents:** a module reaches Postgres only through a repository port
  (`ports/outbound.py`) implemented in `adapters/db.py`; `make module NAME=x DB=1` makes one. After
  changing rows, `make db-revision MSG="..."` writes the migration (never by hand from scratch,
  never edit an applied one); tests that need Postgres are marked `integration` and use
  `db_sessions`.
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
  savepoint). For an empty database of its own, a test uses `scratch_database("label")` from
  `conftest`. Every database's name is new, so test runs in one checkout don't share any
  (`test_<16 hex digits>_<label>`). The next run drops what a killed one left:
  a database of the same role whose maker's session has ended and that nobody is in. So give the
  tests a direct connection, without a pooler or an idle timeout.
- **Values in errors:** the engines are made with `hide_parameters=True`, so SQLAlchemy leaves a
  statement's values out of its error text and its SQL log; give any engine you make the same.
  Some places can still show a value:
  - Postgres's own message, which SQLAlchemy's error includes: a unique violation's
    `DETAIL: Key (email)=(...) already exists`, a failed check's or `NOT NULL`'s whole row, or
    `invalid input syntax for type integer: "..."`.
  - A value written into the SQL text instead of bound to it.
  - The exception's `params` attribute, and the rows logged by `echo="debug"`.

  So don't send a database error's text to a caller: catch it and raise your own. An MCP tool that
  doesn't catch it sends the text to its client. The worker's log leaves a job's arguments out, but
  not the text of the error that failed it.
- **From a secret file:** without the variable, the app, the worker, the migrations and the
  commands read the file `DATABASE_URL` in `/run/secrets`, where Docker mounts a service's secrets.
  In a deployment's compose file:

  ```yaml
  services:
    app:
      image: registry.example/app
      secrets: [DATABASE_URL] # and no DATABASE_URL under `environment`
  secrets:
    DATABASE_URL:
      file: ./secrets/DATABASE_URL # one line, the address; never committed
  ```

  - The file's name is exact: `database_url` is not read. No other file there is read.
  - The variable wins, and then the file isn't read. An empty variable counts as given: it is an
    error, as an empty file is. Space and newlines around the file's address are dropped.
  - The app's user (uid 10001 in the template's image) must be able to read the file. If it can't,
    the app stops with `Permission denied: 'DATABASE_URL'`.
  - For another directory, change `SECRETS_DIR` in `common/adapters/db.py`. An older `db.py` that has
    none reads only the variable: template-core's changelog gives the edit.

- **The example** is hello's `EchoLog` and its own Alembic branch (`hello`). `make example-off`
  deletes the revision. A database that ran it, here or deployed, loses `hello_echoes` and its rows
  at its next `alembic upgrade` (`make db-migrate`): `migrations/env.py` does it, so there is no
  command to run before you pull and no file to keep. It says what it removed. The table stays if
  you changed its columns or something depends on it (a foreign key, a view). `alembic downgrade`
  and `alembic stamp` do the same; `alembic current` and `alembic check` change nothing, and fail
  with `Can't locate revision` until the database is upgraded. SQL made with `alembic upgrade --sql`
  leaves this out. Remove the example before your revisions build on it: if one does, `make example-off`
  keeps the example's revision, as yours, and its table stays. The gate then asks for a row class
  for the table, or for the revision that drops it (`make db-revision`).
- **Removing the stack:** `make remove-stack STACK=db` takes out everything the template wrote,
  the seeds in `common` too while they are as rendered; an edited one stays, and the command names
  it. Delete your repositories and revisions before `make check`.
