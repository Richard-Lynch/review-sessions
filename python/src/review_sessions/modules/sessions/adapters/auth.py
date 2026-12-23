"""Trusted actor identity: a bearer token, looked up in the server's own token mapping.

Nothing a client sends besides the token can name the actor: bodies and arguments have no actor
field (their models forbid extra fields), and no other header is read.
"""

import hmac
from collections.abc import Mapping
from typing import Literal

from review_sessions.modules.sessions.domain.models import Actor

SCHEME = "bearer"
# What went wrong; the next step (send a token this server issued) is the 401's recovery.
UNAUTHENTICATED = "No valid bearer token was sent, so the request has no actor."


class UnauthenticatedError(Exception):
    """No usable bearer token: the request has no actor."""

    def __init__(self) -> None:
        super().__init__(UNAUTHENTICATED)


class TokenActors:
    """Maps bearer tokens to actors, comparing every candidate in constant time."""

    def __init__(self, tokens: Mapping[str, Actor]) -> None:
        if not tokens:
            msg = "at least one actor token is required"
            raise ValueError(msg)
        self._tokens = tuple((token.encode(), actor) for token, actor in tokens.items())
        kinds: dict[str, set[str]] = {}
        for actor in tokens.values():
            kinds.setdefault(actor.id, set()).add(actor.kind)
        self._kinds = kinds

    def kind(self, actor_id: str) -> Literal["human", "agent"] | None:
        """``Directory``: a configured actor's kind; ``None`` if unknown or configured both ways."""
        found = self._kinds.get(actor_id, set())
        if found == {"human"}:
            return "human"
        if found == {"agent"}:
            return "agent"
        return None

    def actor(self, authorization: str | None) -> Actor:
        """The actor for an ``Authorization`` header value.

        Raises:
            UnauthenticatedError: the header is missing, not a bearer token, or not a known token.
        """
        scheme, _, token = (authorization or "").strip().partition(" ")
        if scheme.lower() != SCHEME or not token.strip():
            raise UnauthenticatedError
        candidate = token.strip().encode()
        found: Actor | None = None
        for known, actor in self._tokens:
            if hmac.compare_digest(known, candidate):
                found = actor
        if found is None:
            raise UnauthenticatedError
        return found
