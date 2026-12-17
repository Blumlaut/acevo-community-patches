"""Small startup check for newer app releases on GitHub.

This only reports a newer release; it never downloads or installs anything.
Every network and response error is treated as "no update" so a broken
connection or an unexpected GitHub response never bothers the user.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from typing import Callable

from . import net

LATEST_RELEASE_API = (
    "https://api.github.com/repos/Blumlaut/acevo-community-patches/releases/latest"
)
RELEASES_URL = "https://github.com/Blumlaut/acevo-community-patches/releases"
_TIMEOUT_SECONDS = 4.0
_MAX_RESPONSE_BYTES = 64 * 1024
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)$")


@dataclass(frozen=True)
class UpdateInfo:
    current: str
    latest: str
    releases_url: str = RELEASES_URL


def parse_version(text: str) -> tuple[int, ...]:
    """Parse a simple numeric version such as ``v0.7.2`` or ``0.7.2``."""
    if not isinstance(text, str):
        raise ValueError("version is not text")
    match = _VERSION_RE.fullmatch(text.strip())
    if match is None:
        raise ValueError(f"not a simple version: {text!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def _normalized(version: tuple[int, ...]) -> tuple[int, ...]:
    parts = list(version)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(current: str, latest: str) -> bool:
    """True only when latest is a valid version strictly newer than current."""
    return _normalized(parse_version(latest)) > _normalized(parse_version(current))


def latest_release_tag(payload: bytes | str) -> str:
    """Extract ``tag_name`` from a GitHub latest-release JSON response."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("release response is not an object")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        raise ValueError("release response has no tag_name")
    return tag.strip()


def fetch_latest_tag(
    url: str = LATEST_RELEASE_API,
    timeout: float = _TIMEOUT_SECONDS,
    opener: Callable | None = None,
) -> str:
    """Ask GitHub for the latest release tag."""
    open_url = opener or net.open_url
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ACEVO-Community-Patches",
        },
    )
    with open_url(request, timeout=timeout) as response:
        raw = response.read(_MAX_RESPONSE_BYTES)
    return latest_release_tag(raw)


def check_for_update(
    current: str,
    fetch: Callable[[], str] | None = None,
) -> UpdateInfo | None:
    """Return the newer release, or ``None`` if up to date or anything fails."""
    try:
        tag = (fetch or fetch_latest_tag)()
        latest = tag.strip()
        if latest[:1] in ("v", "V"):
            latest = latest[1:]
        if not is_newer(current, latest):
            return None
        return UpdateInfo(current=current, latest=latest)
    except Exception:
        return None
