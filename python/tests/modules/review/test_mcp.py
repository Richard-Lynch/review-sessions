"""MCP: an extension-aware client and a tools-only client reach identical bytes.

Both clients are real FastMCP clients over the app's composed server (the module mounted under
``review``), the way a deployed client sees it.
"""

import base64
import hashlib
import posixpath
import re
from collections.abc import AsyncIterator
from typing import NoReturn

import httpx2
import pytest
from fastapi import FastAPI
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.skills import SkillsClientExtension
from mcp.types import BlobResourceContents, TextResourceContents
from structlog.testing import capture_logs

from review_sessions.main import build_mcp_server, create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.mcp import guarded as chain_guard
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT, PackagedSkills
from tests.conftest import TOKENS, app_settings, authorization, generic_failure

SKILLS = {"review-start", "review-iterate", "review-close"}


@pytest.fixture
def server(module: Module) -> FastMCP:
    return build_mcp_server((module,))


@pytest.fixture
async def native(server: FastMCP) -> AsyncIterator[Client]:
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        yield client


def served_client(app: FastAPI, *, native: bool) -> Client[StreamableHttpTransport]:
    """A client of the deployed shape: the whole app's ``/mcp`` endpoint over HTTP."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        *,
        follow_redirects: bool = True,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://review.test",
            headers=headers,
            timeout=timeout,
            auth=auth,
            follow_redirects=follow_redirects,
        )

    headers = {"Authorization": authorization(next(iter(TOKENS)))}
    transport = StreamableHttpTransport(
        "http://review.test/mcp", headers=headers, httpx_client_factory=factory
    )
    return Client(transport, extensions=[SkillsClientExtension()] if native else None)


@pytest.fixture
async def served() -> AsyncIterator[FastAPI]:
    """The app as deployed, every module mounted, its lifespan running."""
    app = create_app(app_settings())
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def tools_only(server: FastMCP) -> AsyncIterator[Client]:
    async with Client(server) as client:
        yield client


async def fallback_files(client: Client) -> dict[tuple[str, str], bytes]:
    listed = await client.call_tool("review_list_skills", {})
    assert isinstance(listed.structured_content, dict)
    files: dict[tuple[str, str], bytes] = {}
    for skill in listed.structured_content["skills"]:
        for info in skill["files"]:
            read = await client.call_tool(
                "review_read_skill", {"name": skill["name"], "path": info["path"]}
            )
            assert isinstance(read.structured_content, dict)
            data = str(read.structured_content["text"]).encode()
            assert f"sha256:{hashlib.sha256(data).hexdigest()}" == info["digest"]
            files[skill["name"], info["path"]] = data
    return files


@pytest.mark.anyio
async def test_extension_client_lists_and_reads_every_skill(native: Client) -> None:
    entries = await native.list_skills()
    assert {entry.frontmatter.root["name"] for entry in entries} == SKILLS
    for entry in entries:
        skill = await native.read_skill(entry.uri)
        assert "SKILL.md" in skill.files
        assert any(path.startswith(("references/", "examples/")) for path in skill.files)


@pytest.mark.anyio
async def test_tools_only_client_reaches_identical_bytes(
    native: Client, tools_only: Client
) -> None:
    native_files: dict[tuple[str, str], bytes] = {}
    for entry in await native.list_skills():
        skill = await native.read_skill(entry.uri)
        for path, data in skill.files.items():
            native_files[skill.name, path] = data
    assert await fallback_files(tools_only) == native_files
    for added in (
        ("review-start", "templates/session.json"),
        ("review-start", "references/tools.md"),
        ("review-iterate", "examples/backlog-round-2.json"),
        ("review-close", "examples/backlog-signoff.json"),
    ):
        assert added in native_files


@pytest.mark.anyio
async def test_tools_are_read_only_and_named_as_the_spec(tools_only: Client) -> None:
    tools = {tool.name: tool for tool in await tools_only.list_tools()}
    assert set(tools) == {"review_list_skills", "review_read_skill"}
    for tool in tools.values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
    schema = tools["review_read_skill"].input_schema
    assert set(schema["required"]) == {"name", "path"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("name", "path"),
    [("review-start", "../review-close/SKILL.md"), ("review-start", "/etc/hosts"), ("nope", "x")],
)
async def test_unknown_or_traversal_is_a_tool_error(
    tools_only: Client, name: str, path: str
) -> None:
    with pytest.raises(ToolError, match=r"Unknown skill file\. Next: call review_list_skills"):
        await tools_only.call_tool("review_read_skill", {"name": name, "path": path})


@pytest.mark.anyio
async def test_traversal_uri_is_refused_natively(native: Client) -> None:
    (entry,) = [
        e for e in await native.list_skills() if e.frontmatter.root["name"] == "review-start"
    ]
    good = entry.uri
    assert good.endswith("/SKILL.md")
    assert await native.read_resource(good)  # the mounted form itself reads
    base = good.removesuffix("SKILL.md")
    root = base.removesuffix("review-start/")
    catalogued = {
        f"{root}{entry.frontmatter.root['name']}/SKILL.md" for entry in await native.list_skills()
    }
    # ``..`` (plain or percent-encoded) is normalised as a URI path, so a hostile URI is either
    # refused or names a file that the catalogue already lists: never anything outside it.
    for hostile in (
        base + "../review-close/SKILL.md",
        base + "%2e%2e/review-close/SKILL.md",
        base + "%2E%2E%2Freview-close%2FSKILL.md",
        base + "/etc/hosts",
        base + "..%5creview-close%5cSKILL.md",
        root + "../../pyproject.toml",
        root + "%2e%2e/%2e%2e/pyproject.toml",
    ):
        try:
            served = await native.read_resource(hostile)
        except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] the provider's own refusal type varies
            refusal = str(error)
        else:
            refusal = ""
            assert {part.uri for part in served} <= catalogued, hostile
        assert str(SKILLS_ROOT) not in refusal


@pytest.mark.anyio
async def test_the_fallback_catalog_names_no_unmounted_uri(tools_only: Client) -> None:
    listed = await tools_only.call_tool("review_list_skills", {})
    assert isinstance(listed.structured_content, dict)
    for skill in listed.structured_content["skills"]:
        assert "uri" not in skill


PRIVATE_PATH = "/srv/private/skills/review-start"


async def store_down() -> NoReturn:
    raise PermissionError(PRIVATE_PATH)


@pytest.mark.anyio
async def test_a_storage_failure_never_reaches_review_mcp_clients(
    tools_only: Client, store: PackagedSkills, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "bundles", store_down)
    with capture_logs() as logged, pytest.raises(ToolError) as failed:
        await tools_only.call_tool("review_list_skills", {})
    error_id = generic_failure(str(failed.value))
    assert PRIVATE_PATH not in str(failed.value)
    (entry,) = [e for e in logged if e.get("error_id") == error_id]
    assert entry["error_type"] == "builtins.PermissionError"
    assert PRIVATE_PATH not in str(logged)


async def _fails() -> NoReturn:
    marker = "frame-only-value"
    raise KeyError(marker)


@pytest.mark.anyio
async def test_a_tool_failure_carries_no_exception_chain() -> None:
    """The ToolError has no cause or context, so no renderer can reach the original frames."""
    with capture_logs(), pytest.raises(ToolError) as failed:
        await chain_guard(_fails())
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None
    assert "frame-only-value" not in str(failed.value)


@pytest.mark.anyio
async def test_arguments_outside_the_schema_get_the_rest_problem_text(tools_only: Client) -> None:
    """Refused before the tool runs: the field, why and the next step; never the value sent."""
    sent = "Not-A-Skill-Name-" + "q" * 80
    with pytest.raises(ToolError) as refused:
        await tools_only.call_tool("review_read_skill", {"name": sent, "path": "SKILL.md"})
    text = str(refused.value)
    assert text.startswith("Invalid request: name: ")
    assert "Next: Fix the request as the detail says, then send it again." in text
    assert sent not in text
    assert "input_value" not in text


@pytest.mark.anyio
async def test_native_discovery_over_the_served_endpoint_reads_the_fallback_bytes(
    served: FastAPI, tools_only: Client
) -> None:
    """Stateless streamable HTTP with JSON responses, the way a deployed client connects."""
    async with served_client(served, native=True) as native:
        entries = await native.list_skills()
        assert {entry.frontmatter.root["name"] for entry in entries} == SKILLS
        files: dict[tuple[str, str], bytes] = {}
        for entry in entries:
            skill = await native.read_skill(entry.uri)
            for path, data in skill.files.items():
                files[skill.name, path] = data
    async with served_client(served, native=False) as fallback:
        assert await fallback_files(fallback) == files
    assert await fallback_files(tools_only) == files


def content_bytes(part: TextResourceContents | BlobResourceContents) -> bytes:
    if isinstance(part, TextResourceContents):
        return part.text.encode()
    return base64.b64decode(part.blob)


LINK = re.compile(r"\]\(([^)\s]+)\)")


def relative_links(text: str) -> list[str]:
    """Every link target that is a path, not a URL or an anchor."""
    found = [target.split("#", 1)[0] for target in LINK.findall(text)]
    return [t for t in found if t and ":" not in t]


@pytest.mark.anyio
async def test_every_relative_link_in_a_skill_resolves_to_an_entry_on_both_paths(
    native: Client, tools_only: Client
) -> None:
    """Joined to the linking file's folder, each link names a file of the same skill, and the
    native and fallback paths read the same bytes for it."""
    checked = 0
    for entry in await native.list_skills():
        skill = await native.read_skill(entry.uri)
        base = entry.uri.removesuffix("SKILL.md")
        for path, data in skill.files.items():
            if not path.endswith(".md"):
                continue
            for link in relative_links(data.decode()):
                joined = posixpath.join(posixpath.dirname(path), link)
                target = posixpath.normpath(joined)
                assert target in skill.files, (skill.name, path, link)
                read = await tools_only.call_tool(
                    "review_read_skill", {"name": skill.name, "path": joined}
                )
                assert isinstance(read.structured_content, dict)
                fallback = str(read.structured_content["text"]).encode()
                served = await native.read_resource(base + joined)
                assert [content_bytes(part) for part in served] == [fallback]
                assert fallback == skill.files[target]
                checked += 1
    assert checked >= 5  # the cross-folder links the skills carry today
