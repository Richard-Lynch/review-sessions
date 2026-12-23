"""Implements the use cases (``ports/inbound.py``). Framework-free: its collaborators are ports."""

import mimetypes
import posixpath

from review_sessions.modules.review.domain.models import (
    SkillCatalog,
    SkillFileContent,
    UnknownSkillError,
)
from review_sessions.modules.review.ports.inbound import (
    ReviewUseCases,
)
from review_sessions.modules.review.ports.outbound import (
    SkillStore,
)

UNKNOWN = "Unknown skill file."  # each interface names its own way to list what exists

_MEDIA_TYPES = {".md": "text/markdown", ".json": "application/json"}


def in_skill(path: str) -> str | None:
    """``path`` as an entry name of the skill it is read in, or None if it leaves the skill.

    A relative link such as ``references/../examples/a.json`` names ``examples/a.json``, as the
    native path normalises it; an absolute path, a backslash or a path that climbs out names
    nothing. Only the manifest says whether the entry exists.
    """
    if not path or path.startswith("/") or "\\" in path:
        return None
    normal = posixpath.normpath(path)
    if normal in {".", ".."} or normal.startswith("../"):
        return None
    return normal


def media_type(path: str) -> str:
    """The file's media type, from its extension (text/plain when unknown)."""
    suffix = path[path.rfind(".") :] if "." in path else ""
    return _MEDIA_TYPES.get(suffix) or mimetypes.guess_type(path)[0] or "text/plain"


class ReviewService(ReviewUseCases):
    """Serves the bundled skills. Only known manifest entries are readable: nothing else is."""

    def __init__(self, store: SkillStore) -> None:
        self._store = store

    async def list_skills(self) -> SkillCatalog:
        """Every bundled skill, ordered by name."""
        bundles = await self._store.bundles()
        return SkillCatalog(skills=[bundles[name].summary for name in sorted(bundles)])

    async def read_skill(self, name: str, path: str) -> SkillFileContent:
        """One known file. A lookup in the manifest, never a filesystem path.

        A relative path within the skill is normalised first, as the native path does.

        Raises:
            UnknownSkillError: the skill or the file is not in the manifest (traversal attempts and
                absolute paths are simply not entries, so they fail the same way).
        """
        bundle = (await self._store.bundles()).get(name)
        entry = in_skill(path)
        info = (
            next((file for file in bundle.summary.files if file.path == entry), None)
            if bundle and entry
            else None
        )
        if bundle is None or info is None:
            raise UnknownSkillError(UNKNOWN)
        data = bundle.contents[info.path]
        return SkillFileContent(
            name=name,
            path=info.path,
            digest=info.digest,
            size=info.size,
            media_type=media_type(info.path),
            text=data.decode("utf-8"),
        )
