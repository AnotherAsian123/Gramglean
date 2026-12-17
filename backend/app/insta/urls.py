"""Instagram URL handling.

Every accepted link is reduced to a *key* — the string stored on QueueItem /
Link.shortcode and used for de-duplication in the queue.

Posts: the key is the shortcode (`/p/<shortcode>/`, also under /reel/,
/reels/ or /tv/, optionally prefixed with a username). The shortcode is a
base64url encoding of the numeric media pk, which lets an authenticated
client hit the stable `/api/v1/media/{pk}/info/` endpoint directly without
ever loading the HTML page.

Stories (always need a login cookie):
  /stories/<username>/            -> "story:<username>"            (all active stories)
  /stories/<username>/<pk>/       -> "story:<username>:<pk>"       (one story item)
  /stories/highlights/<id>/       -> "highlight:<id>"              (a whole highlight)
  /s/<base64>                     -> "highlight:<id>[:<pk>]"       (share link; the
      base64 decodes to "highlight:<id>", and ?story_media_id=<pk>_<uid>
      narrows it to one item)
"""
from __future__ import annotations

import base64
import binascii
import re
import string
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qs, urlparse

_SHORTCODE_RE = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]{5,39})(?:[/?]|$)")
_HIGHLIGHT_RE = re.compile(r"^/stories/highlights/(\d+)/?")
_STORY_RE = re.compile(r"^/stories/([A-Za-z0-9._]{1,30})/?(?:(\d+)/?)?$")
_SHARE_RE = re.compile(r"^/s/([A-Za-z0-9_=-]+)/?$")
_HOSTS = ("instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am")
_ALPHABET = string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_"


class InvalidLink(ValueError):
    pass


@dataclass(frozen=True)
class StoryTarget:
    """A parsed story key: either a user's active stories or a highlight,
    optionally narrowed to a single item pk."""
    kind: str  # "user" | "highlight"
    ident: str  # username for "user", numeric highlight id for "highlight"
    item_pk: Optional[str] = None


def key_from_url(url: str) -> str:
    """Reduce any supported Instagram post/reel/story link to its queue key."""
    raw = url.strip()
    if not raw:
        raise InvalidLink("Empty link.")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host not in _HOSTS:
        raise InvalidLink(f"Not an Instagram link: {url.strip()!r}")

    path = parsed.path
    match = _HIGHLIGHT_RE.match(path)
    if match:
        return f"highlight:{match.group(1)}"
    match = _STORY_RE.match(path)
    if match:
        username = match.group(1).lower()
        if username == "highlights":
            raise InvalidLink(f"Highlight link is missing its id: {url.strip()!r}")
        return f"story:{username}:{match.group(2)}" if match.group(2) else f"story:{username}"
    match = _SHARE_RE.match(path)
    if match:
        return _key_from_share(match.group(1), parsed.query, url)

    match = _SHORTCODE_RE.search(path)
    if not match:
        raise InvalidLink(f"No post or story found in link: {url.strip()!r}")
    return match.group(1)


def _key_from_share(token: str, query: str, url: str) -> str:
    try:
        decoded = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise InvalidLink(f"Unrecognised Instagram share link: {url.strip()!r}") from None
    kind, _, ident = decoded.partition(":")
    if kind != "highlight" or not ident.isdigit():
        raise InvalidLink(f"Unrecognised Instagram share link: {url.strip()!r}")
    media_id = (parse_qs(query).get("story_media_id") or [""])[0]
    item_pk = media_id.split("_")[0]
    return f"highlight:{ident}:{item_pk}" if item_pk.isdigit() else f"highlight:{ident}"


def story_target(key: str) -> Optional[StoryTarget]:
    """Parse a story/highlight key back into its parts; None for post keys."""
    kind, sep, rest = key.partition(":")
    if not sep or kind not in ("story", "highlight"):
        return None
    ident, _, item_pk = rest.partition(":")
    return StoryTarget(
        kind="user" if kind == "story" else "highlight",
        ident=ident,
        item_pk=item_pk or None,
    )


_USERNAME_RE = re.compile(r"[A-Za-z0-9._]{1,30}")
_RESERVED = {"p", "reel", "reels", "tv", "stories", "highlights", "explore", "s", "accounts"}


def valid_username(name: Optional[str]) -> Optional[str]:
    """`name` if it looks like an Instagram username (safe as a folder name)."""
    if name and _USERNAME_RE.fullmatch(name) and name.strip(".") and name.lower() not in _RESERVED:
        return name
    return None


def username_from_url(url: str) -> Optional[str]:
    """The account named in a link, when it has one:
    instagram.com/<user>/p/<code>/ or instagram.com/stories/<user>/..."""
    raw = url.strip()
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] == "stories":
        return valid_username(parts[1])
    if len(parts) >= 3 and parts[1] in ("p", "reel", "reels", "tv"):
        return valid_username(parts[0])
    return None


def pk_from_shortcode(shortcode: str) -> int:
    """Decode a shortcode to its numeric media pk (base64url, big-endian).

    Only the first 11 characters encode the pk; longer "share" codes append
    junk that must be ignored.
    """
    pk = 0
    for ch in shortcode[:11]:
        pk = pk * 64 + _ALPHABET.index(ch)
    return pk
