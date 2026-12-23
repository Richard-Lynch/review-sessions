"""Outbound HTTP for every integration's adapter: the client, and its failures as the port's errors.

managed by template-core. Every client is built by ``make_client``, so each has a timeout and this
app's User-Agent (D17; ast-grep checks the timeout); ``translate`` turns whatever httpx2 or the
answer's parsing raises into the integration's own errors (``outbound.errors``).
"""

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager

import httpx2

from review_sessions import __version__
from review_sessions.outbound.errors import Errors

DEFAULT_TIMEOUT = httpx2.Timeout(10.0, connect=5.0)
USER_AGENT = f"review-sessions/{__version__}"


def make_client(
    base_url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: httpx2.Timeout = DEFAULT_TIMEOUT,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """Return an async client for ``base_url`` with an explicit timeout and this app's User-Agent.

    Args:
        base_url: Prefix for every request path.
        headers: Sent with every request (a credential, say), besides the User-Agent.
        timeout: Connect/read/write/pool timeouts; never unbounded.
        transport: Override the transport, e.g. ``httpx2.MockTransport`` in tests.

    Returns:
        A client; use it as an async context manager so connections are closed.
    """
    return httpx2.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        transport=transport,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
    )


@asynccontextmanager
async def translate(errors: Errors) -> AsyncGenerator[None]:
    """Raise one of ``errors`` for any failure inside, chained to the original.

    Call ``response.raise_for_status()`` inside, so an error status is translated too: by
    ``Errors.for_status``. A timeout or a connection failure is unavailable; a body that doesn't
    parse or validate (``ValueError``: JSON and pydantic's errors are ones) is ``errors.base``.

    Args:
        errors: The integration's classes (its port's ``ERRORS``).

    Yields:
        Nothing: wrap the adapter's requests and its parsing of the answers.

    Raises:
        OutboundError: The port's subclass for the failure, from the httpx2 or parsing error.
    """
    try:
        yield
    except httpx2.HTTPStatusError as error:
        status = error.response.status_code
        msg = f"{error.request.url}: HTTP {status}"
        raise errors.for_status(status)(msg) from error
    except httpx2.TransportError as error:  # timeouts, connection and protocol failures
        msg = f"{type(error).__name__}: {error}"
        raise errors.unavailable(msg) from error
    except ValueError as error:
        msg = f"unreadable answer: {error}"
        raise errors.base(msg) from error
