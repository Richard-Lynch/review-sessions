"""Ids reach Postgres only as plain path segments: a NUL is a 422, not a driver error."""

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.main import create_app
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.module import build_module
from tests.conftest import FixedClock, app_settings
from tests.modules.sessions.conftest import OWNER, PEOPLE, bearer

pytestmark = [pytest.mark.anyio, pytest.mark.integration]


@pytest.mark.parametrize("route", ["", "/readiness", "/records/Q1", "/items"])
async def test_a_nul_id_never_reaches_postgres(
    db_sessions: async_sessionmaker[AsyncSession], route: str
) -> None:
    service = Service(repo=SqlSessions(db_sessions), clock=FixedClock(), people=PEOPLE)
    app = create_app(
        app_settings(), modules=(build_module(app_settings().token_actors(), service),)
    )
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://review.test", timeout=httpx2.Timeout(10)
    ) as client:
        reply = await client.get(f"/api/sessions/v1/a%00b{route}", headers=bearer(OWNER))
    assert reply.status_code == 422, reply.text
    assert "psycopg" not in reply.text
