"""How a call to another system fails, the same way for every integration.

managed by template-core. An integration's port (``modules/<name>/ports/outbound.py``) subclasses
each kind once (``class WeatherNotFoundError(WeatherError, NotFoundError)``) and lists its classes
in an ``Errors``, which its adapters translate into (``outbound.http.translate``). A caller can then
catch one integration's errors (``WeatherError``) or one kind across all (``UnavailableError``).
"""

from dataclasses import dataclass
from http import HTTPStatus


class OutboundError(Exception):
    """A call to another system failed: the base of every integration's errors.

    Raised as such (its port's subclass) for an answer the adapter can't read.
    """


class NotFoundError(OutboundError):
    """The other system has no such thing."""


class UnavailableError(OutboundError):
    """The other system didn't answer in time or is down (a timeout, 429, 5xx): retry later."""


class RejectedError(OutboundError):
    """The other system refused the request (a bad credential, forbidden, invalid): don't retry."""


@dataclass(frozen=True)
class Errors:
    """One integration's error classes, one per kind: what its adapters raise."""

    base: type[OutboundError]
    """An answer the adapter can't read (a body that isn't what the port promises)."""
    not_found: type[NotFoundError]
    unavailable: type[UnavailableError]
    rejected: type[RejectedError]

    def for_status(self, status: int) -> type[OutboundError]:
        """The class to raise for an HTTP error ``status``.

        404 and 410 are not found; 408, 429 and 5xx unavailable; any other 4xx rejected; anything
        else (a redirect the adapter didn't follow) an answer it can't read.
        """
        if status in {HTTPStatus.NOT_FOUND, HTTPStatus.GONE}:
            return self.not_found
        if (
            status in {HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS}
            or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        ):
            return self.unavailable
        if status >= HTTPStatus.BAD_REQUEST:
            return self.rejected
        return self.base
