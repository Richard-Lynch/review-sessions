# Review Sessions

A proposal changes after someone reviews it. Which answers still apply, and what needs another look?
Review Sessions is a project to help people and agents answer those questions together.

**What runs** — One service, with sessions stored in PostgreSQL:

- a REST API under `/api/sessions/v1`, described by its OpenAPI document at `/openapi.json` (an
  interactive page at `/docs`);
- a Model Context Protocol (MCP) server at `/mcp`, with the same operations as tools;
- the three review guides below, as MCP skills (with fallback tools for clients without the
  skills extension) and over REST under `/api/review/v1/skills`.

The optional web reviewer is a separate development server, on its own address, that passes its
API calls to the service.

The [delivery roadmap](https://github.com/Richard-Lynch/review-sessions/issues/1) tracks the work.

## Start it locally

From a git clone (not an unpacked archive), on a host with `git`, `make`, Docker (with Compose),
the devcontainer CLI (or `npx`) and `python3`, `make` runs most targets in this checkout's
devcontainer; the walkthrough lists the rest of what you need. The service starts only with
bearer tokens, so make throwaway ones for the fictional demo people first:

```sh
make demo-tokens   # fresh tokens for the demo people, in the gitignored logs/
make demo          # starts the service with them; it holds this terminal
make urls          # in a second terminal: the app's and the web reviewer's addresses
```

`make demo` reads the tokens once when it starts: to retire them, stop it, run `make demo-tokens`
and start `make demo` again.

The [review walkthrough](docs/review-walkthrough.md) goes on from there: one session, three
clients, two rounds and a backlog.

CI runs on every pull request and push to `main` (`.github/workflows/`), and Renovate keeps
dependencies current. The GitHub rulesets and repository settings in `.github/` take effect only
when the owner applies them, as [the operational-configuration record](docs/operational-config.md)
explains; `make check` is the local gate.

## Run a review today

A museum editor accepts the opening hours text but asks for clearer directions. Show the new route beside the original wording, ask about the route again and keep the decision on hours.

Use these guides directly with a private document, or let an MCP client read them from the service. Each includes prompts, a reference guide and part of a fictional museum review. The JSON files are worked examples; the API is the service's REST contract and MCP tools, walked through in [the review walkthrough](docs/review-walkthrough.md).

| ID | Guide | Worked example |
| --- | --- | --- |
| S1 | [Start a review](python/src/review_sessions/skills/review-start/SKILL.md) and identify the decisions that need an owner. | [Initial guide](python/src/review_sessions/skills/review-start/examples/round-1.json) |
| S2 | [Iterate](python/src/review_sessions/skills/review-iterate/SKILL.md) on feedback and explain the impact of a revision. | [New route and unchanged hours decision](python/src/review_sessions/skills/review-iterate/examples/round-2.json) |
| S3 | [Close the review](python/src/review_sessions/skills/review-close/SKILL.md) with explicit approval of the reviewed version. | [Read-only handoff](python/src/review_sessions/skills/review-close/examples/handoff.json) |

An answer covers one decision. Signing off on a proposal requires explicit approval of that
revision. Neither action runs the proposed changes.

## Reproduce the development scaffold

This generates the unmodified [template-core v2.1.0](https://github.com/Richard-Lynch/template-core/tree/v2.1.0)
baseline in a **fresh parent directory**. It does not install Review Sessions.
This repository itself has since been updated to v2.14.0 (see `.copier-answers.yml`); the steps below
reproduce the original baseline, not this repository's current state.
Use a host with Git, Python 3.12+, uv, Docker Compose and Node.js. The local bootstrap builds a
development container, starts PostgreSQL and creates a local Git commit. Keep `ARGS=--local`
to avoid publishing a repository or applying GitHub settings.

```sh
test ! -e review-sessions && test ! -L review-sessions &&
  uvx copier copy --defaults --vcs-ref v2.1.0 \
    -d project_name=review-sessions -d package_name=review_sessions \
    -d 'description=Reusable review sessions for people and agents over REST, MCP and web' \
    -d 'stacks=[python, db, web]' -d python_example=false -d web_example=false \
    gh:Richard-Lynch/template-core review-sessions &&
  cd review-sessions &&
  make bootstrap ARGS=--local &&
  make check
```

In that fresh baseline the generated `test_the_migrations_render_as_sql` fails, because it has no
migrations yet (https://github.com/Richard-Lynch/template-core/issues/255), so `make check`
stops before the web checks; `make web-check` runs them. This repository ships its migrations,
and its own `make check` passes.
