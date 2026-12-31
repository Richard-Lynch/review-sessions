# The python stack (template-core)

<!-- managed by template-core: updated with the template; put your own notes elsewhere in docs/. -->

The python stack (`python/`): how to work in it, the rules for agents, then the patterns its strict
config (Ruff `ALL`, Pyrefly, pytest `filterwarnings = error`) leads to, with the fix that passes the
gate. Each pattern comes from a real project's friction log.

## Working in it

The package is `python/src/review_sessions/`, its tests `python/tests/`. Its targets start with
`python-` (`make python-check` is its gate, part of `make check`), plus:

```bash
make serve      # dev server (REST /api, OpenAPI /docs, MCP /mcp); `make urls` prints its address
make module NAME=notes  # add a module: its interfaces, tests and MODULE.md, registered
make deps       # each module's declared and actual dependencies (`make deps-sync` updates them)
make smoke      # build the prod image and probe it, then your own end-to-end checks (core.md)
make python-image  # on the host: build the prod image that every push to main publishes (below)
```

**A setting or an API key for `make serve`.** `EXAMPLE_KEY=x make serve` on the host doesn't reach the
server until `project.mk` names the variable: [how](core.md#passing-a-setting-or-a-secret), and how
to take a secret from 1Password.

**A setting the app can't start without, for `make smoke`.** The prod image starts there with none of
your settings; give it a made-up one in `python/smoke.toml`: [how](#settings-for-make-smoke).

**The hooks are a convenience.** They run Ruff, Pyrefly and the other quick checks at each commit,
and nothing at a push. `make check` and CI are the gate: `make python-types` is Pyrefly alone.

**MCP.** Claude Code picks up this checkout's MCP server from `.mcp.json`: a stdio bridge to the app
in the devcontainer. No URL or port to configure, in any worktree. If the app is up when a session
opens, its tools are there at once. If not, opening the session starts nothing: the server has one
tool, `connect_app`, which starts the devcontainer and `make serve`, and then the app's own tools
appear in the same session (its prompts and resources, if it has any, after Reconnect in `/mcp`).

- **It never waits in silence.** If connecting takes over 25 seconds, the answer names the step it is at
  (Docker, 1Password, an image build, the server); that goes on, and a call a minute later finds it
  done. A start that fails says why and leaves no server running; the next call tries again.
- **What it started stays up** when the session ends, as somebody else may use it by then: `make down`
  stops it. The server gets no setting or secret from your shell; if `make serve` needs one, start that
  on the host first, and the bridge uses it.
- **When it doesn't connect,** call `connect_app` and read its answer; `make run ARGS="cat
  /tmp/serve.log"` shows the server's log. If Claude Code's `/mcp` says that the server failed, choose
  Reconnect there; `claude --debug=mcp` logs what the bridge wrote to stderr.

**An app that wants a Bearer token.** As shipped the endpoint has no authentication: do not expose it
beyond development. If yours checks a token, name it in `project.mk`, with where 1Password keeps it
([how](core.md#passing-a-setting-or-a-secret)):

```make
SECRET_DEV_MCP_TOKEN := op://<vault>/<item>/<field>
SECRETS_FOR_mcp := DEV_MCP_TOKEN
```

The bridge then sends it with each request, to this checkout's app alone. 1Password is asked at the
first `connect_app` of a session, so its prompt appears then; approve it within a minute, or call again.
If `DEV_MCP_TOKEN` is set where Claude Code was started, that is used and 1Password isn't asked. A token
that the app refuses is an error that names the variable. After you change it, or `project.mk`, choose
Reconnect in `/mcp`.

**MCP errors.** A client sees only that a tool, resource or prompt failed: the error's text is in
the server's log. To tell the client something, raise `ToolError`, `ResourceError` or `PromptError`
(`fastmcp.exceptions`) with a message written for it; it also gets what is wrong with a call's
arguments, your validators' messages included. `FastMCP(..., mask_error_details=False)` shows one
server's errors. Two limits are FastMCP's. A protocol error (`McpError`) you raise yourself can reach
the client with its text, and so can an error in a tool's return type's own serializer. And a raw
`httpx2.HTTPStatusError` from a tool is logged without its text: turn it into an error of your own
first, as `outbound.http`'s `translate` does.

## Rules for agents

- Suppressions name the rule and give a reason (`# ruff: ignore[rule-name] why`); no `Any`, no
  `cast`. Dependencies: `make python-add ARGS=<pkg>` (respects the cooldown), then commit
  `python/uv.lock`. The patterns below cover typing and pydantic.
- **Modules:** each group of related capabilities is a module under
  `python/src/review_sessions/modules/<name>/` (`domain/`, `ports/`, `application/`, `adapters/`,
  `MODULE.md`; domain < ports < application < adapters).
  Add one with `make module NAME=notes [KIND=feature] DESCRIPTION="..."` (never by hand; `make
  module` alone lists the kinds): it renders `python/scaffold/<kind>/`, registers a module that
  serves interfaces in `registry.py`, records its kind in MODULE.md, and passes `make check` as made.
- **Integrations:** talking to another system is an integration module (`make module
  KIND=integration NAME=<system>`): a port, its errors, an httpx2 adapter and a contract suite that
  the fake and every adapter run ("Integrations" below). Fakes are for tests only: the app never
  falls back to one, and a missing credential fails startup.
- **Module dependencies:** a module imports `common` freely and another module only through its
  `ports`, and only if its MODULE.md lists it in `depends_on`. **Never edit `depends_on`: run
  `make deps-sync`**, which writes it from the imports (`make deps` shows the graph). A forbidden
  import (a cycle, `common` importing a module, reaching into another module's internals, a
  framework in `domain` or `application`) fails `make lint` with the file, the line and the fix.
- The app's MCP server is in `.mcp.json` (stdio bridge to this checkout's server); `make urls`
  prints the HTTP address. Never hardcode a host port.

## Tuning the tool config

Every tool has a template-owned base and a project-owned overlay in `python/`:

| Tool          | Base (template)          | Yours                                                                                      |
| ------------- | ------------------------ | ------------------------------------------------------------------------------------------ |
| Ruff          | `ruff.base.toml`         | `ruff.toml` (`extend`): `[lint] extend-select`, `ignore`, `[lint.extend-per-file-ignores]` |
| Pyrefly       | `pyrefly.base.toml`      | `pyrefly.toml` (`extends`): `[errors]` merges key by key, `[[sub-config]]` per path        |
| pytest        | `pytest.toml`            | `tests/conftest.py` `pytest_configure`: markers and warning filters                        |
| coverage      | `.coveragerc.toml`       | none: the floor is the template's                                                          |
| deptry        | none                     | `[tool.deptry]` in `pyproject.toml`                                                        |
| typos         | `typos.base.toml` (root) | `_typos.toml` (root)                                                                       |
| import-linter | `importlinter.base.ini`  | `.importlinter`                                                                            |

Never put `select`, `per-file-ignores` or `banned-api` in `ruff.toml`: they replace the base's lists
instead of adding to them (template-core's tests keep the seeded file free of them).

## Runtime imports and `TYPE_CHECKING` (D25)

Ruff's `TC` rules are off. FastAPI, FastMCP and pydantic read annotations at runtime, and on Python
3.14 (lazy annotations) `TC` would move their imports under `if TYPE_CHECKING:` and break them. Use
`TYPE_CHECKING` only for an import that is truly annotation-only _and_ never read at runtime (a
type used only in a plain function's signature), and only to break an import cycle:

```python
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mypackage.modules.notes.domain.models import Note  # cycle: models imports this module


def title(note: "Note") -> str:
    return note.title
```

Never for a pydantic field type, a FastAPI parameter or a FastMCP tool argument.

## Mutable defaults on pydantic models (RUF012)

RUF012 flags a mutable class attribute without `ClassVar`. A _direct_ `BaseModel` subclass is exempt,
but a model that inherits through your own base class is not, and the rule fires on its list or
dict defaults. Use `Field(default_factory=...)` (or `Field(default=...)` for an immutable tuple):

```python
class Tagged(MyBase):
    tags: list[str] = Field(default_factory=list)
    roles: tuple[str, ...] = Field(default=())
```

`ClassVar` would be wrong here: it removes the field from the model.

## Generic pydantic models: keep them static

Parametrize generic models with concrete types at module level (`Page[Note]`), not inside
functions or from runtime values. Pyrefly checks the static form, pydantic caches one class per
parametrization, and the OpenAPI schema names stay stable. A dynamic `Page[type(x)]` defeats all
three.

## Pyrefly and pydantic: the known limits

- Pyrefly understands `BaseModel` fields, `Field(...)`, validators and `model_validate`.
- It cannot see fields a `model_validator(mode="before")` invents: validate the input type instead.
- `Annotated` constraints (`Field(min_length=1)`) are runtime-only: tests prove them (hypothesis).
- A false positive is suppressed with the rule name and a reason, never blanket:
  `# pyrefly: ignore[bad-argument-type] pydantic coerces str to datetime here`.

Track upstream before suppressing: `make upgrade` often fixes it. ty replaces Pyrefly when it is
stable (D8).

## Validators: `field_validator` is a classmethod, `model_validator` may not be

Ruff's `classmethod-decorators` lists only `pydantic.field_validator` (#7): a
`model_validator(mode="after")` takes `self`, so naming its first argument `cls` would be wrong.

## Hypothesis profiles

`tests/conftest.py` registers three: `standard` (the default, 100 examples), `quick` (10) and
`thorough` (1000), all without a deadline. Choose one on the command line, never from the
environment (tests can't read `os.environ`):

```bash
make python-test ARGS="--hypothesis-profile=thorough"
```

## Some tests, or one test many times

```bash
make python-test ARGS="-k <name> -x"                           # by name; stop at the first failure
make python-test ARGS="tests/<file>.py::<test> --count=50 -x"  # one test, 50 times
make python-test ARGS="-m 'not slow and not live'"             # by marker
```

With `ARGS` typed after a test target (`python-test`, `test-on`, `test`), whatever it says, the
coverage floor isn't applied, and the last line of a green run says so. Without `ARGS` it is, and in
`make check` always.

Coverage's data files last only as long as the run. For a report to browse, add
`ARGS="--cov-report=html"`: it is written to `python/htmlcov/`. To add up several runs, give each of
them `--cov-append`, the first too: they share `/tmp/.coverage`, which stays until you delete it.

A test that measures coverage in a process it starts with a trimmed environment has to pass
`COVERAGE_FILE` on, or the data ends up in that process's working directory and not in the report.
pytest run without make isn't covered either: its files stay if it is stopped early.

`--count=N` (pytest-repeat) makes N tests of each one picked, spread over the workers. Each gets
fresh function-scoped fixtures; module- and session-scoped ones are shared as usual, the db stack's
test database among them (each test's writes are rolled back). With `-x` the tests already running
on other workers still finish. Add `-n 0` to run them one after another in one process.

## When `make test` fails

pytest prints its short summary (`-ra`, short tracebacks) last, after a coverage table that lists
only the files missing lines. Under xdist with pytest-randomly, a test that depends on another's
side effect (a registry filled at import, structlog configured by an earlier test) fails only in
some orders: rerun serially with the seed it printed (`ARGS="-n0 --randomly-seed=<n>"`) and
reset the shared state in a fixture, as `fresh_structlog` does.

`ImportPathMismatchError` naming the same path twice means pytest compared a file with itself and got
a mismatch, which can happen for a moment on Docker's shared folders: run it again. If it keeps
failing, look for two test files with the same module name.

## The API check (libraries)

`make api-check` (part of `make python-check`) runs griffe on the package against the newest `v*`
tag and fails on a change that breaks callers. Two settings are yours:

- **Scope.** By default the whole package is the API. If only some modules are (a package whose
  real contract is its CLI or MCP tools, say), name them in `python/pyproject.toml`:

  ```toml
  [tool.devkit]
  api = ["my_package.cli", "my_package.mcp_server"]
  ```

  Each entry must be a module of the package, and the list must not be empty.

- **Declaring a break you mean.** griffe still lists the breaks, and the check passes when either:
  - `[project].version` has a major above the tag's, which declares every break; or
  - each broken object is named, by its dotted path, in a `breaking` or `removed` fragment
    (`make fragment TYPE=breaking TEXT="..."`). The path is the module of the file griffe names,
    then the object: `python/src/my_package/config.py:0: Defaults.__init__(backend):` is
    `my_package.config.Defaults.__init__`. Name the object itself: a parent (`my_package.config`)
    does not cover its members. While 0.x, the release PR moves the fragment into the CHANGELOG
    section's Breaking or Removed group, where the name still counts.

  A failure lists the breaks no fragment names.

## Module boundaries

Each module is `domain/` (the models), `ports/` (`inbound.py`, the async use cases;
`outbound.py`, the driven ports), `application/` (the service: it implements `inbound.py` over
`outbound.py`) and `adapters/` (the interfaces over the inbound port, and the real driven ports).
import-linter enforces domain < ports < application < adapters and a framework-free domain and
application; `make deps` enforces `depends_on` and "through ports". Adapters take the inbound
port, never the service: `module.py` wires the service to them.

A feature module has an adapter per interface the app serves: `rest.py` (routes under
`/api/<module>`), `mcp.py` (tools `<module>_<tool>`) and, with `cli`, `cli.py`: a Typer sub-app
(D18 style: `Annotated` options, keyword-only flags) whose commands the app's command line mounts
as `<app> <module> <command>`, found by `cli.py` through `registry.build_modules()` (no markers).
A command runs the async use case with `run_command` (the owned `module.py`: a new event loop,
with the job queue open in a worker app) and prints its result as JSON, alone on
stdout (module commands log to stderr, so `<app> <module> <command> | jq` works); its tests use
Typer's `CliRunner` against the module's fakes (`tests/modules/<module>/test_cli.py`).

A command-only module (admin, ops, a backfill) is its own kind, `python/scaffold/cli/` (`make
module KIND=cli NAME=ops`, apps with `cli` only): `domain/`, `ports/inbound.py`, `application/` and
`adapters/cli.py`, and no REST or MCP adapter. Its `module.py` builds a `Module` with `cli` alone
(`router` and `mcp` stay `None`, and `main.py` skips them), so `registry.py` lists it and `cli.py`
mounts it like any other: `<app> ops <command>`. A command that drives another module takes that
module's ports; `make deps-sync` then records it in `depends_on`.

## Integrations (talking to another system)

An integration is a module of its own kind, `python/scaffold/integration/` (`make module
KIND=integration NAME=weather`): the port to one other system, and no interface (no `module.py`).

- `ports/outbound.py`: the async port, its types (from `domain/models.py`) and its errors, one per
  kind of failure (not found, unavailable, rejected) over the template's taxonomy in
  `src/<package>/outbound/errors.py`. Features import only this, so `depends_on` lists it.
- `adapters/http.py`: the port over httpx2, through the template's `outbound/http.py`
  (`make_client`: a timeout on every client; `path_segment`: an id as one segment of a path, or the
  port's not-found error for one that can't be, such as an empty id or `..`; `translate`: httpx2's
  failures and unreadable answers as the port's errors, also from a task group inside it).
  `settings.py` reads its base URL and credential from `<PACKAGE>_<NAME>_*`; a base URL that can't
  be used stops the app with a message that names the field, not the value (`BaseUrl`). Write an `@`
  after its host as `%40`. Don't read settings inside a Logfire span: it records the value too.
- `translate`'s messages have the method, the host, the status or kind of failure and the invalid
  fields, never the rest of the URL or a value of the answer. httpx2's or pydantic's own error,
  which can quote both, is in the error's `__context__`; tracebacks, logs and traces leave it out.
- HTTPS is verified against the system's CA certificates, which the production image installs
  (`python/Dockerfile`, which is not built without them): no `SSL_CERT_FILE` is needed. For a
  private CA, build an image on it that, as root, copies the CA to
  `/usr/local/share/ca-certificates/<name>.crt` and runs `update-ca-certificates`, then goes back to
  `USER 10001:10001`.
- `registry.py` builds the adapter at startup and passes it to the features that use it: a missing
  credential fails startup. There is no fallback to a fake, in any environment.
- Tests: `fakes.py` (tests only), `contract.py` (what every implementation must do, a subclass of
  the template's `tests/outbound.py` `ContractSuite`), `test_contract.py` (runs it against the fake
  and each adapter, each class naming its `implementation`), `test_http.py` (httpx2's
  MockTransport: requests, error statuses, timeouts) and `test_live.py`.
- `test_live.py` is marked `live` (below) and starts with `require_env` on its credential.

`src/<package>/outbound/` and `tests/outbound.py` are the template's (owned): `make update` improves
every integration through them. An integration's own files are yours once rendered.

## Test markers: `slow`, `integration`, `live`

`pytest.toml` registers three markers. `slow` marks a test that takes seconds; `integration` one
that needs this checkout's services (the db stack's Postgres). Both run in `make check`. `live`
marks a test of a real external service with real credentials: the gate never runs it (pytest.toml
deselects it), `make test-live` runs only those. Start each with `require_env("SERVICE_TOKEN")`
from `tests/live.py`: without the variable the test is skipped, and the summary names what to set.
Fakes are for tests only. In the app a credential is a `Settings` field with no default, so a
missing one fails at startup, never by quietly using a fake. With the db stack `DATABASE_URL` is one too
(`docs/template/db.md`). For any other, `make smoke` alone gets a made-up value from `python/smoke.toml`
(below).

## Settings for `make smoke`

`make smoke` starts the prod image with no setting of yours: nothing from your shell, `project.mk` or
1Password reaches it, only this checkout's `DATABASE_URL` with the db stack. An app that can't start
with that alone, because a `Settings` field has no default, gets a made-up value from
`python/smoke.toml`. The template ships no such file: add it, and commit it, when the app needs one.

```toml
# Made up for `make smoke`: anyone who can read this repo reads these. Never a real credential.
[made-up-settings]
REVIEW_SESSIONS_API_TOKENS = '{"made-up-token": "smoke"}'
```

- **One table, `[made-up-settings]`, and nothing else.** Each entry is an environment variable of the
  smoke container, so a name has the settings' prefix, and every value is a string, as in an
  environment (`"8080"`, `"true"`). With the db stack `DATABASE_URL` stays smoke's own: that name in
  the file is refused.
- **Made up, never a secret.** The file is committed, and CI's smoke job has no secret to give. A
  1Password reference (`op://`) is refused, before the image is built.
- **Only `make smoke` reads it,** not `make serve`, the tests or production: everywhere else the app
  still refuses to start without the real setting. So don't give the field a default, and don't
  replace `python-smoke` in `project.mk`, to get this check to pass.
- **When the app doesn't get healthy,** `make smoke` says whether it exited, and with which status, and
  shows the last 50 lines of its log, with a login in a URL masked: a setting that is missing or
  misspelt is named there. It prints the names it gave, never the values.

## The production image, published from `main`

**If an update brought this to a repository that already existed,** one of three things is true:

1. **It published nothing before.** From its next push to `main` it publishes a package, as described
   below.
2. **It had a `.github/workflows/image.yml` of its own.** The update left a conflict in that file:
   both texts, between markers that the hooks and CI refuse. To take the template's workflow, keep
   its half and delete yours.
3. **It publishes from a workflow with another file name.** Nothing conflicts, so both workflows
   publish from the next push, and the template's may push the bare `prod` stage into a package that
   your own workflow already fills. Decline until your own workflow is gone, and turn the answer on
   in the pull request that deletes it.

**To decline,** answer `publish_image=false` from a clean tree (`make update` refuses any other).
The workflow and the target are then not rendered, and a workflow of your own is not touched.

- **The update is committed, or not taken yet:** `make update ARGS="-d publish_image=false"`.
- **The update is in your tree and not committed,** with a conflict or without: set it aside, then
  decline. `git stash` alone refuses a tree with a conflict; `git add -A` first lets it.

  ```sh
  git add -A && git stash   # the update, and anything you changed since, kept in the stash
  make update ARGS="-d publish_image=false"
  git stash drop            # once nothing in it is still wanted
  ```

  Before the last line, `git checkout stash@{0} -- <path>` takes a file of yours back out.

- **An automated update pull request** (Renovate's) has the answer on, so decline before it merges:
  make the update yourself from `main`, with
  `make update VERSION=<its version> ARGS="-d publish_image=false"`, in a pull request of your own,
  merge that one and close the automated one.

Every push to `main` runs `.github/workflows/image.yml`. It builds the `prod` stage of
`python/Dockerfile` with `make python-image` (the stage `make smoke` probes), pushes it to GHCR with
the job's own token, and prints one line, last in the step that publishes and in the run's summary
(the job's log goes on with the checkout's clean-up, so it is not the last line of the job):

```text
ghcr.io/<owner>/<repo>/api:sha-<commit>@<digest>
```

- **The name ends in the service.** `api` is the python stack's. Every package of this repository is
  under `ghcr.io/<owner>/<repo>/`, in lower case, named after the repository the run is in.
- **The tag is the full commit:** `sha-` and its 40 characters. There is no `latest`, no branch tag
  and no version.
- **A deploy pins the whole line,** tag and digest together. The digest (`sha256:` and 64
  characters) is the one the registry serves for the tag, read back after the push.
- **Pin a commit whose checks on `main` are green.** A commit's image exists whether or not that
  commit's checks passed: this workflow does not wait for them.
- **Every push gets its image.** Runs of two commits never replace or cancel each other.
- **Platforms.** This repository builds linux/amd64 (`image_platforms`;
  `linux/amd64` alone by default), each on a GitHub-hosted runner of that platform, never under
  emulation. For both, `make update ARGS="-d image_platforms=[linux/amd64,linux/arm64]"`. Each push
  to `main` then runs one build job per platform at the same time (the second on `ubuntu-24.04-arm`,
  whose minutes count like any other) and a short job that joins them under the one tag. The tags
  `sha-<commit>-amd64` and `sha-<commit>-arm64` stay in the package: a deploy never pins one.
- **Who can pull it.** A package pushed for the first time is private, whatever this repository's
  visibility. It is linked to this repository by the image's source label and the workflow's token,
  and inherits its access through that link: who can read the repository can read the package. A
  deploy needs a credential that may read it, and whoever deploys supplies it. Making a package
  public is a manual step in the package's settings, which this workflow never takes.
- **The first push to a new package** may be refused once by the registry. The job says so in a
  warning, waits and pushes again by itself, up to three times within two minutes. A push that is
  still denied fails and names the package's settings: the package was there before this workflow
  and is not linked to this repository ("Manage Actions access").
- **On your machine,** `make python-image` builds the same stage as `review-sessions:local`
  (`PYTHON_IMAGE=name:tag` for another name), for this machine's platform. It pushes nothing, and
  `make clean` removes the image. The name is passed to Docker as typed: neither make nor the shell
  runs anything in it. A variable `IMAGE` of your own in `project.mk` is not read and not changed.

## Error traces leave out local variables (apps)

An error's trace has each frame's file, line and function, and the message, but no local variables:
they can hold tokens and personal data. That covers what structlog logs (JSON or console, in the
app, a command or the worker), what goes to Logfire, and a command that crashes. Importing
`observability.py` does it, so the app, `cli.py` and `worker.py` import it before your modules. What
can still show a value:

- The exception's own message and notes, and what you log yourself. pydantic's message quotes the
  input, and for a missing setting everything it had read, a `SecretStr`'s text too. So give every
  settings class `hide_input_in_errors=True` in its `model_config`, as the template's have.
- A pydantic error's data, which Logfire records in a span and in `logfire.exception()`: it has the
  input whatever the class says. So read settings at startup, outside a span, as the template does.
- A value written in the source: the console and a crash quote the lines around the error.
- FastAPI's debug page (`FastAPI(debug=True)`, which the template never sets).
- structlog configured by you: your call replaces these defaults, and one made before the import
  keeps structlog's own. Use `structlog.configure()`: after the import, `configure_once()` only warns.
- Code that starts another way, such as a script that imports a service, or a migration: import
  `observability` first there.

## Traces, metrics and logs: what leaves the machine (apps)

By default the server sends its traces (your log lines are in them), metrics and logs as soon as its
environment names somewhere to send them. Any one of these is enough:

- a Logfire token (`LOGFIRE_TOKEN`), an API key (`LOGFIRE_API_KEY`), or a credentials file saved in
  `.logfire/` (`LOGFIRE_CREDENTIALS_DIR` names another directory);
- `OTEL_EXPORTER_OTLP_ENDPOINT`, or the `_TRACES_`, `_METRICS_` or `_LOGS_` one for that signal
  alone, unless `OTEL_TRACES_EXPORTER` (or `METRICS`, `LOGS`) is something other than `otlp`;
- `LOGFIRE_FLEET`, if you installed Logfire's `fleet` extra: it reports to a Fleet server.

To keep everything on the machine:

- **For the project**, in `main.py`:
  `observability.configure(service=SERVICE, level=settings.log_level, export_telemetry=False)`.
- **For one environment** (a deployment, CI, your shell): `REVIEW_SESSIONS_EXPORT_TELEMETRY=false`.
  The variable wins over the code, so a project can keep everything local and let one deployment
  send with `true`. `true`, `1`, `yes`, `y`, `on` and `t` mean yes, `false`, `0`, `no`, `n`, `off` and
  `f` mean no, in upper or lower case. Any other value stops the app at startup.

Only sending stops: the console and JSON logs, spans and error handling stay as they are.
Commands and the worker send nothing unless your code calls `observability.configure()` in them:
pass it `export_telemetry=False` there too.

**A test run never sends**, live tests included, whatever its environment has. `python/conftest.py`,
which pytest loads before anything else of yours, turns export off for the run, its workers and the
processes a test starts, and turns Logfire's pytest plugin off, so `pytest --logfire` does nothing.
There is no switch to allow it. To check telemetry in a test, use an in-memory exporter or Logfire's
`capfire` fixture. What still sends is what you tell to, in code or on the command line:

- a `logfire.configure()` or an exporter of your own that says so (the last paragraph of this
  section), or a test that sets the variables above again or starts a process without them;
- pytest told to leave `python/conftest.py` out (`--noconftest`, `--confcutdir`), given tests outside
  `python/`, or run under `opentelemetry-instrument`.

One case isn't deliberate: pytest started in the repo's root without a path finds `python/conftest.py`
only after Logfire's plugin has started, so with `--logfire`, or a `LOGFIRE_TOKEN` in CI, it sends a
trace of the run. Use `make test`, or give it a path.

The switch covers what is configured after it is read: the variable when `observability.py` is
imported, which the server, `cli.py` and `worker.py` do before your modules, and
`export_telemetry=False` when `observability.configure()` runs. Logfire set up before that (in the
package's `__init__.py`, say) keeps sending. Changing the switch in a running process isn't
supported: restart it.

A `logfire.configure()` of your own, after that, obeys the switch too. What you pass to it wins,
though: `send_to_logfire=True` sends to Logfire, and an exporter you add sends where it says. Logfire's
managed variables, if you use them, are still fetched with the API key.

Two things that you can turn on record the URL of every request to another system, so also a token
or personal data in it: standard logging at `INFO` (`httpx2` logs it whole, with a password), and
`logfire.instrument_httpx()` (without the user name and password, but with the path and query).

## Background jobs (the `worker` interface)

`worker` needs the db stack: the queue is procrastinate's, in Postgres (its tables are an Alembic
branch of their own, applied by `make db-migrate`). `src/<package>/worker.py` (template-owned) is
the procrastinate app: it adds every module's `adapters/tasks.py` `blueprint`, namespaced by the
module (`hello:archive`), and a `ping` task. The compose `worker` service runs it from dev's
venv, restarting until `make setup` has installed it and reloading on every change under `src/`.

What restarts it: the service has no Docker restart policy, which would bring it back after a Docker
restart without `dev` (D226). Its command runs `watchfiles` under `.devcontainer/supervise.sh`, which
starts it again two seconds after it exits non-zero (and ends the old worker first), and ends the
service when it exits cleanly. If only the Python worker crashes, `watchfiles` stays up and nothing
restarts the worker until you save a file under `src/`; `make worker-ping` times out meanwhile. A
stopped service comes back with `make down up`.

- A task is thin: it builds the real adapters and calls a plain function over ports, which the
  tests run with fakes. Its arguments are JSON (pass ids and ISO strings, not models).
- Pass a job the ID of a row, not the data in it: arguments stay readable in the queue's table. The
  log leaves them out, at every level and in the extra fields (`observability.py` does it), and keeps
  the job's name, ID, status, duration and error. To see a job's arguments, look up its ID:
  `SELECT args FROM procrastinate_jobs WHERE id = ...`. What a task returns is logged when it
  succeeds, and its locks are in the extra fields, so keep private values out of both. An error's own
  message is logged too, and `procrastinate defer` and `procrastinate shell` print arguments to
  whoever runs them.
- The service never sees procrastinate: it hands work to a queue port (`ports/outbound.py`),
  implemented by deferring the task (`adapters/tasks.py`).
- The app opens the procrastinate app in its lifespan, so routes can defer jobs.
- Tests never reach the real queue: `python/conftest.py` puts the worker on an in-memory
  connector for every test; the `jobs` fixture is it (what was deferred, and a worker to run it).
  The exception is the template's own `tests/test_worker.py`: two of its tests, of the queue's
  migrations and of the worker's log, use a queue in a new, empty Postgres database of their own.
- `make worker-ping` defers `ping` and waits for this checkout's worker to finish it.

## Files without an ownership header

Every other file of this stack says in its first lines whose it is ([core.md](core.md) has the words).
These can't say it themselves:

| Files | Owner | Why there is no header |
| --- | --- | --- |
| `.mcp.json` | owned | JSON has no comments |
| `python/.python-version` | owned | one version, read by several tools |
| `python/src/*/py.typed` | owned | an empty marker file |
| `python/scaffold/*/src/**`, `python/scaffold/*/tests/**` | owned | `make module` would copy it into your module; each kind's `copier.yml` has it |
| `python/src/*/modules/hello/**`, `python/tests/modules/hello/**` | example | generated from the scaffold; updated while the example is on, removed by `make example-off` |
