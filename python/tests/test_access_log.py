"""What the server's access log holds for a request, and what it never holds.

Logged: the client address, the method, the path (with its session and record IDs), the HTTP
version and the status; a query string shows only as the marker "?[query omitted]". Never
logged: any query name or value (every query parameter, ``text``, ``label``, ``milestone``,
``status`` and ``item_id`` included), any header (``Authorization`` included) and any body.

uvicorn writes it (the template-owned Dockerfile and ``make serve`` start it with its defaults).
These tests check uvicorn's own call and formatter, and the project's filter on its logger
(review_sessions.access_log), installed by create_app on every start path. See
docs/operational-config.md, Logs.
"""

import inspect
import logging
from pathlib import Path

import pytest
import uvicorn
from uvicorn.logging import AccessFormatter
from uvicorn.protocols.http import h11_impl

from review_sessions import access_log, main
from review_sessions.access_log import ACCESS_LOGGER, OMITTED, WITHHELD, OmitQuery
from review_sessions.main import create_app
from tests.conftest import app_settings
from tests.modules.sessions.conftest import OWNER, TOKEN

# What uvicorn passes to its access logger, verbatim: nothing else reaches the line.
CALL = """'%s - "%s %s HTTP/%s" %d',
                    get_client_addr(self.scope),
                    self.scope["method"],
                    get_path_with_query_string(self.scope),
                    self.scope["http_version"],
                    status,"""


def test_the_access_log_line_never_holds_the_authorization_header() -> None:
    assert CALL in inspect.getsource(h11_impl)  # the server's HTTP protocol, unchanged
    args = ("192.0.2.1:4000", "GET", "/api/sessions/v1/audio-guide?revision=2", "1.1", 200)
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None
    )
    line = AccessFormatter(
        fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
        use_colors=False,
    ).format(record)
    assert "GET /api/sessions/v1/audio-guide?revision=2 HTTP/1.1" in line
    assert TOKEN[OWNER.id] not in line
    assert "Bearer" not in line


PYTHON = Path(__file__).parents[1]
FORMAT = '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
SEARCH = "/api/sessions/v1/audio-guide/items?text=private-marker&kind=task"


def access_line(path: str) -> str:
    """One access line, as uvicorn would write it, through the logger's filters."""
    args = ("192.0.2.1:4000", "GET", path, "1.1", 200)
    record = logging.LogRecord(
        ACCESS_LOGGER, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None
    )
    assert logging.getLogger(ACCESS_LOGGER).filter(record)
    return AccessFormatter(fmt=FORMAT, use_colors=False).format(record)


@pytest.fixture
def filtered() -> None:
    create_app(app_settings())  # what every start path runs


@pytest.mark.usefixtures("filtered")
def test_a_search_logs_its_path_and_no_query_value() -> None:
    line = access_line(SEARCH)
    assert f"GET /api/sessions/v1/audio-guide/items{OMITTED} HTTP/1.1" in line
    assert "private-marker" not in line
    assert "text" not in line
    assert "kind" not in line


@pytest.mark.usefixtures("filtered")
def test_a_request_without_a_query_is_logged_unchanged() -> None:
    assert "GET /api/sessions/v1/audio-guide HTTP/1.1" in access_line(
        "/api/sessions/v1/audio-guide"
    )


@pytest.mark.parametrize(
    ("msg", "args"),
    [
        ("%s %s %s", ("GET", SEARCH, f"Bearer {TOKEN[OWNER.id]}")),
        ('%s - "%s %s HTTP/%s" %d', ("192.0.2.1:4000", "GET", 7, "1.1", 200)),
        # Five fields with a text third, in another format: the path could be anywhere.
        ('%s %s %s "%s" %s', ("GET", "1.1", "x", SEARCH, f"Bearer {TOKEN[OWNER.id]}")),
    ],
    ids=["three-fields", "path-not-text", "other-format"],
)
def test_a_line_of_an_unknown_shape_is_withheld_whole(msg: str, args: tuple[object, ...]) -> None:
    """Withheld whole, and still written: the server's own formatter renders it.

    The tripwire for an upgrade: the withheld line uses the five fields uvicorn's access
    formatter unpacks, so a formatter that changes that shape fails here.
    """
    record = logging.LogRecord(ACCESS_LOGGER, logging.INFO, "", 0, msg, args, None)
    assert OmitQuery().filter(record)
    line = AccessFormatter(fmt=FORMAT, use_colors=False).format(record)
    assert WITHHELD in line
    for part in ("/api", "audio-guide", "private-marker", "kind", TOKEN[OWNER.id], "Bearer"):
        assert part not in line


def test_building_the_app_twice_installs_the_filter_once() -> None:
    access_log.install()
    create_app(app_settings())
    found = [f for f in logging.getLogger(ACCESS_LOGGER).filters if isinstance(f, OmitQuery)]
    assert len(found) == 1


@pytest.mark.parametrize(
    ("source", "command"),
    [
        ("stack.mk", "uvicorn review_sessions.main:app --reload"),  # make serve
        ("Dockerfile", '"uvicorn", "review_sessions.main:app"'),  # the image
    ],
)
def test_each_start_path_builds_the_app_after_uvicorn_configures_logging(
    monkeypatch: pytest.MonkeyPatch, source: str, command: str
) -> None:
    """Both start commands serve review_sessions.main:app; loading it as uvicorn does, after
    uvicorn's own logging configuration, leaves the filter on the access logger."""
    assert command in (PYTHON / source).read_text()
    logger = logging.getLogger(ACCESS_LOGGER)
    monkeypatch.setattr(logger, "filters", [])
    monkeypatch.setattr(main, "Settings", app_settings)
    config = uvicorn.Config("review_sessions.main:app", reload=source == "stack.mk")
    config.load()  # what uvicorn's server (or its reload child) runs before serving
    assert any(isinstance(f, OmitQuery) for f in logger.filters)
