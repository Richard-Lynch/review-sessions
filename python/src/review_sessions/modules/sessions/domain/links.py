"""What counts as a followable outside link: one rule for sign-off and for quality evidence.

Checked locally, by parsing (no network call): an ``https`` URL with a host, a valid port if one
is given, and no whitespace or control characters. Anything else stays in the draft as written
and is reported, so it can be corrected or excepted before sign-off.
"""

import re
from urllib.parse import urlsplit

_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f]")


def followable_url(text: str) -> bool:
    """Whether ``text`` is an https URL a reader can follow (structure only)."""
    if _UNSAFE.search(text):
        return False
    try:
        parts = urlsplit(text)
        _ = parts.port  # raises for a port that is not a number in range
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)
