---
# Validated frontmatter (a flat YAML subset). Never edit `depends_on` by hand: `make deps-sync`
# writes it from the code's imports, so a new dependency shows up as a reviewed diff here.
name: review
summary: "Bundled review skills, served by native MCP discovery and fallback tools"
owner: project
status: active
depends_on: []
interfaces: [rest, mcp]
scaffold: python/feature@v2.1.0
---

# Review

Serves the bundled review skills (`review-start`, `review-iterate`, `review-close`), read-only, in
three forms: native MCP skill discovery, two fallback MCP tools, and REST. All three serve the same
packaged bytes; nothing here reads or changes sessions.

## Interfaces

| ID | Surface | Name | What it returns |
| --- | --- | --- | --- |
| I1 | REST | `GET /api/review/v1/skills` | The catalog: each skill's name, description and files (path, digest, size). |
| I2 | REST | `GET /api/review/v1/skills/{name}/{path}` | One file, exactly as packaged. Unknown or traversal: 404 `{detail, recovery}`; a bad name: 422. |
| I3 | MCP tool | `review_list_skills` | The same catalog as I1 (read-only). |
| I4 | MCP tool | `review_read_skill` (`name`, `path`) | The same file as I2; unknown or traversal is a tool error. |
| I5 | MCP resources | Skills extension, mounted | `skill://review/<skill>/SKILL.md` and its files, discovered natively. |

## Native or fallback

| ID | Client | Use |
| --- | --- | --- |
| N1 | Has the Skills extension | Native discovery (I5). Take URIs from discovery: they carry the `review` mount, so they are never built by hand. |
| N2 | Tools only | I3 then I4. The catalog names no URI, because the unmounted form would not resolve. |
| N3 | No MCP | I1 then I2. |

URIs are normalised as paths: `..`, encoded or not, can only name another bundled skill file, and
nothing outside the bundle is served (tests in `tests/modules/review/test_mcp.py`).

## Shape

- `domain/`: `models.py`, pydantic schemas, the single source of truth for every boundary.
  Framework-free: plain Python and pydantic.
- `ports/`: `inbound.py`, the async use-case port the interfaces call; `outbound.py`, the driven
  ports this module needs from outside (implemented in `adapters/`).
- `application/`: `service.py`, the use cases: implements `ports/inbound.py` over the driven
  ports. Framework-free.
- `adapters/`: one file per interface over the use-case port (never the service), plus the real
  driven adapters.
- `module.py`: wires the service to its adapters; `registry.py` lists it.

## Rules

`make lint` enforces them: domain < ports < application < adapters inside the module; no framework
in `domain` or `application`; other modules only through their `ports` and only as declared in
`depends_on`; `common` freely.
