"""The server's access log keeps each request's method, path and status, never its query.

uvicorn writes the access log (the template-owned Dockerfile and ``make serve`` both start it
with its defaults). A path holds session and record IDs, which the operational record accepts;
a query holds what the caller searched for, which is request content. The whole query string is
dropped, names included, because a caller chooses the names too (``?private-marker=1``). The
line keeps a marker that a query was sent.

``install`` adds the filter to uvicorn's access logger; ``create_app`` calls it, so every start
path that builds the app installs it. A line this filter does not recognise (its format is
not uvicorn's access line, or its arguments are not that line's five fields with the path as
text) is withheld whole, rather than written unfiltered. The withheld line is written in
uvicorn's own five fields, because uvicorn's access formatter unpacks exactly five: it is pinned
to that formatter, and test_access_log's withheld-line test is the tripwire for an upgrade that
changes it.
"""

import logging

ACCESS_LOGGER = "uvicorn.access"
OMITTED = "?[query omitted]"
WITHHELD = "access log line withheld: unrecognised format"
# uvicorn's call: (client address, method, path with query, HTTP version, status).
_FIELDS = 5
_PATH = 2
_LINE = '%s - "%s %s HTTP/%s" %d'
# The withheld line in uvicorn's shape: no address, method or version, and no status (0).
_WITHHELD_ARGS = ("-", "-", WITHHELD, "-", 0)


class OmitQuery(logging.Filter):
    """Rewrite an access log record so its path carries no query string."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        target = args[_PATH] if isinstance(args, tuple) and len(args) == _FIELDS else None
        if record.msg != _LINE or not isinstance(args, tuple) or not isinstance(target, str):
            record.msg, record.args = _LINE, _WITHHELD_ARGS
            return True
        path, sep, _ = target.partition("?")
        if sep:
            record.args = (*args[:_PATH], f"{path}{OMITTED}", *args[_PATH + 1 :])
        return True


def install() -> None:
    """Filter uvicorn's access logger (once, however many apps a process builds)."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(existing, OmitQuery) for existing in logger.filters):
        logger.addFilter(OmitQuery())
