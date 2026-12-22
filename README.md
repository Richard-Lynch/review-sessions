# Review Sessions

A proposal changes after someone reviews it. Which answers still apply, and what needs another look?
Review Sessions is a project to help people and agents answer those questions together.

**Available now** — Three written guides for running a review by hand. The
[delivery roadmap](https://github.com/Richard-Lynch/review-sessions/issues/1) tracks the planned
REST API, Model Context Protocol (MCP) server, persistent storage and optional web interface.
There is no running service or installable MCP server in this branch.

## Run a review today

A museum editor accepts the opening hours text but asks for clearer directions. Show the new route beside the original wording, ask about the route again and keep the decision on hours.

Use these guides directly with a private document. Each includes prompts, a reference guide and part of a fictional museum review. The JSON files demonstrate the process. They do not define an API. Automated delivery through MCP and the review service are planned.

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

With the examples disabled, the baseline has no database migrations. The generated
`test_the_migrations_render_as_sql` check currently fails because it expects a version table.
Run `make web-check` separately to exercise the web checks.
