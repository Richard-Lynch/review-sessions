"""Outbound HTTP for every integration's adapter: the client, and its failures as the port's errors.

managed by template-core. Every client is built by ``make_client``, so each has a timeout and this
app's User-Agent (D17; ast-grep checks the timeout); ``translate`` turns whatever httpx2 or the
answer's parsing raises into the integration's own errors (``outbound.errors``); ``path_segment``
puts an id in a request's path; ``BaseUrl`` is the type of a setting for ``make_client``.
"""

import re
from collections.abc import AsyncGenerator, Iterator, Mapping
from contextlib import asynccontextmanager, suppress
from typing import Annotated
from urllib.parse import quote

import httpx2
from pydantic import AfterValidator, BaseModel, ValidationError

from review_sessions import __version__
from review_sessions.outbound.errors import Errors, OutboundError

DEFAULT_TIMEOUT = httpx2.Timeout(10.0, connect=5.0)
USER_AGENT = f"review-sessions/{__version__}"
# An @ after the host: the host may be part of a credential with a / in it that isn't
# percent-encoded. ``https://user:12/34@host`` is port 12, ``https://tok/en@host`` is host ``tok``.
_LATE_AT = re.compile(r"//[^/?#]*[/?#].*@")


class BaseUrlError(httpx2.InvalidURL, ValueError):
    """A base URL that no client can use. Its message never quotes it: it can hold a password."""


def _usable(base_url: str) -> str:
    with suppress(httpx2.InvalidURL):
        url = httpx2.URL(base_url)
        if url.scheme in {"http", "https"} and url.host and not _LATE_AT.search(base_url):
            return base_url
    msg = (  # without a word that Logfire scrubs: it would replace the whole advice
        "a base URL is https://host/path; percent-encode what comes before the host, "
        "and write an @ after the host as %40"
    )
    raise BaseUrlError(msg)


BaseUrl = Annotated[str, AfterValidator(_usable)]
"""A setting's type: a base URL that no client can use stops the app where its settings are read.

Set ``hide_input_in_errors=True`` in the settings' ``model_config``, or pydantic prints the value.
The error's ``errors()`` and ``json()`` still have it, and Logfire records it for an error in
a span.
"""


def make_client(
    base_url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: httpx2.Timeout = DEFAULT_TIMEOUT,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """Return an async client for ``base_url`` with an explicit timeout and this app's User-Agent.

    Args:
        base_url: Prefix for every request path; empty for a client that is given whole URLs.
        headers: Sent with every request (a credential, say), besides the User-Agent.
        timeout: Connect/read/write/pool timeouts; never unbounded.
        transport: Override the transport, e.g. ``httpx2.MockTransport`` in tests.

    Returns:
        A client; use it as an async context manager so connections are closed.

    Raises BaseUrlError for a ``base_url`` that can't be used: a mistake in the configuration.
    """
    return httpx2.AsyncClient(
        base_url=_usable(base_url) if base_url else "",
        timeout=timeout,
        transport=transport,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
    )


def path_segment(value: str, errors: Errors) -> str:
    """Escape ``value`` (an id, say) to be exactly one segment of a request's path.

    Args:
        value: The unescaped text; ``/``, ``%``, ``?`` and the like are escaped.
        errors: The integration's classes (its port's ``ERRORS``).

    Raises:
        NotFoundError: The port's subclass, for an empty value, ``.`` and ``..``. No escape makes
            them a segment: they name the collection or another path, so nothing has such an id.
            Also for one that can't be sent: half a surrogate pair, or longer than any URL.
    """
    if value in {"", ".", ".."}:
        msg = f"no request made: {value!r} can't be a segment of a path"
        raise errors.not_found(msg)
    try:
        segment = quote(value, safe="")
        httpx2.URL(f"/{segment}")
    except (UnicodeEncodeError, httpx2.InvalidURL) as error:
        msg = f"no request made: the id can't be a segment of a path ({type(error).__name__})"
        raise errors.not_found(msg) from None
    return segment


@asynccontextmanager
async def translate(errors: Errors) -> AsyncGenerator[None]:
    """Raise one of ``errors`` for any failure inside.

    Call ``response.raise_for_status()`` inside, so an error status is translated too: by
    ``Errors.for_status``. A timeout or a connection failure is unavailable; ``errors.base`` is a
    body that can't be decoded, parsed or validated (``ValueError``: JSON and pydantic's errors are
    ones), too many redirects, and a URL that can't be requested.

    A task group's failures become one error: of their kind if they share one, else
    ``errors.base``, with each message in it. If a task failed with anything else (a bug), the group
    is raised with that error as it was, beside the port's.

    The message has the method, the host and what failed, but no text of the original, which can
    quote the URL, a header or the answer. The original is the error's ``__context__``, for a
    debugger or a caller; ``from None`` keeps it out of tracebacks, logs and traces.

    Args:
        errors: The integration's classes (its port's ``ERRORS``).

    Yields:
        Nothing: wrap the adapter's requests and its parsing of the answers.

    Raises:
        OutboundError: The port's subclass for the failure.
    """
    try:
        yield
    except OutboundError:
        raise
    except BaseExceptionGroup as group:
        failures = [known for leaf in _leaves(group) if (known := _known(leaf, errors))]
        if not failures:
            raise
        failure = _together(failures, errors)
        _, others = group.split(lambda leaf: _known(leaf, errors) is not None)
        if others is None:
            raise failure from failure.__cause__  # one that a task raised itself keeps its cause
        raise BaseExceptionGroup(group.message, [failure, *others.exceptions]) from None
    except Exception as error:
        failure = _known(error, errors)
        if failure is None:
            raise
        raise failure from None


def _known(error: BaseException, errors: Errors) -> OutboundError | None:
    """``error`` as one of ``errors``, or None if it isn't a failure of a call (a bug, say).

    Of httpx2's own classes that leaves out ``StreamError`` and ``CookieConflict``: the adapter
    misused a response.
    """
    match error:
        case OutboundError():
            known = error
        case httpx2.HTTPStatusError():
            status = error.response.status_code
            known = errors.for_status(status)(f"{_request(error)}: HTTP {status}")
        case httpx2.TransportError():  # timeouts, connection and protocol failures
            known = errors.unavailable(f"{_request(error)}: {type(error).__name__}")
        case httpx2.RequestError():  # an answer it can't decode, too many redirects
            known = errors.base(f"{_request(error)}: {type(error).__name__}")
        case httpx2.InvalidURL():
            known = errors.base(f"no request made: {type(error).__name__}")
        case ValidationError():
            known = errors.base(f"unreadable answer: {error.title}: {_wrong_fields(error)}")
        case ValueError():
            known = errors.base(f"unreadable answer: {type(error).__name__}")
        case _:
            known = None
    return known


def _leaves(group: BaseExceptionGroup) -> Iterator[BaseException]:
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            yield from _leaves(error)
        else:
            yield error


def _together(failures: list[OutboundError], errors: Errors) -> OutboundError:
    """One error for all: "retry later" or "not found" is only true if it is of each of them."""
    if len(failures) == 1:
        return failures[0]
    kinds = (errors.not_found, errors.unavailable, errors.rejected)
    shared = (kind for kind in kinds if all(isinstance(error, kind) for error in failures))
    return next(shared, errors.base)("; ".join(dict.fromkeys(map(str, failures))))


def _request(error: httpx2.HTTPError) -> str:
    """The request's method and host; not its path, which can hold a token or personal data."""
    try:
        request = error.request
    except RuntimeError:  # raised outside a client, so without a request
        return "request"
    return f"{request.method} {request.url.netloc.decode()}"


def _wrong_fields(error: ValidationError) -> str:
    """Each invalid field and pydantic's name for the problem, e.g. ``items.*.id (missing)``.

    A location can also hold keys of the answer. So only names that the app's own models give
    their fields are shown; anything else is ``*``.
    """
    names: set[object] = set()
    models: list[type[BaseModel]] = [BaseModel]
    while models:
        model = models.pop()
        models += model.__subclasses__()
        for name, field in model.model_fields.items():
            names |= {name, str(field.validation_alias)}
    problems = error.errors(include_url=False, include_context=False, include_input=False)
    fields = [
        f"{'.'.join(str(part) if part in names else '*' for part in problem['loc']) or '*'}"
        f" ({problem['type']})"
        for problem in problems
    ]
    return ", ".join(dict.fromkeys(fields))
