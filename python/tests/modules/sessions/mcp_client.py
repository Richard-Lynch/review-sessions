"""An MCP client over the app's real HTTP stack, authenticated as one fictional actor."""

import httpx2
from fastapi import FastAPI
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from review_sessions.modules.sessions.domain.models import Actor
from tests.conftest import authorization
from tests.modules.sessions.conftest import TOKEN


def mcp_client(app: FastAPI, actor: Actor | None) -> Client[StreamableHttpTransport]:
    # fastmcp's StreamableHttpTransport calls the factory with follow_redirects=True as well,
    # as its docstring says, though the factory type it declares omits it: accept it explicitly.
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
            timeout=timeout or httpx2.Timeout(10),
            auth=auth,
            follow_redirects=follow_redirects,
        )

    headers = {"Authorization": authorization(TOKEN[actor.id])} if actor else {}
    transport = StreamableHttpTransport(
        "http://review.test/mcp", headers=headers, httpx_client_factory=factory
    )
    return Client(transport)
