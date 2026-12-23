"""The errors the sessions use cases raise, and the only ones an interface turns into a reply.

They are plain exceptions, not ``ValueError``, ``LookupError`` or ``PermissionError``, so a bug or
a storage fault that raises one of those is never mistaken for the caller's mistake: it surfaces
as a server error instead.
"""


class SessionError(Exception):
    """Base of every error a caller may be told about."""


class DeniedError(SessionError):
    """The actor may not do this: also what a non-member gets for a session that exists.

    The split is intended. Existence is not secret, since importing a package under an ID already
    in use reports the collision to anyone, so a non-member is told "denied" rather than "unknown".
    """


class UnknownError(SessionError):
    """No such session, version, item, note or other target.

    A session that exists is a ``DeniedError`` for a non-member instead.
    """


class InvalidError(SessionError):
    """The caller's input is not acceptable."""


# ConflictError and its StaleVersionError and NotesChangedError (models.py) are SessionErrors too.
