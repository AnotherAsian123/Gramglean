"""Fetch full post metadata — every carousel item, never just the visible 3.

Instagram's web player virtualizes carousels: the DOM only ever contains ~3
<li> slides, so anything that scrapes rendered HTML misses most of a large
carousel. But the complete media data is always available server-side:

* Logged out: the post page embeds a Relay payload in a
  <script type="application/json"> tag whose media object carries the full
  `carousel_media` array (verified live: a 16-image post exposes all 16 with
  full-res CDN URLs). The GraphQL API itself rejects logged-out calls, so the
  embedded payload is the anonymous source of truth.
* Logged in (cookies.txt uploaded): `/api/v1/media/{pk}/info/` — the same
  private API the official web client uses — returns the identical structure
  with per-rendition width/height. The pk is derived offline from the
  shortcode (base64url), so no HTML round-trip is needed.

Stories (cookies required) come from `/api/v1/feed/reels_media/` — a user's
active story reel (username resolved to its numeric id via
`web_profile_info`) or a highlight reel. Each story item becomes its own
PostInfo keyed `story_<pk>`, so archived items are skipped by pk no matter
which link (all stories / one item / highlight) found them.

All paths normalise into PostInfo/PostItem. Renditions are picked by
width*height when dimensions are present, else the first candidate (Instagram
orders candidates largest-first).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from ..core import config
from . import userids
from .urls import StoryTarget, pk_from_shortcode, story_target


class FetchError(Exception):
    """Base: unexpected failure talking to Instagram.

    `response` (when set) is the offending reply; write_failure_detail logs
    its URL and body so the UI message can stay short.
    """

    def __init__(self, message: str, response: Optional[httpx.Response] = None):
        super().__init__(message)
        self.response = response


class RateLimited(FetchError):
    """Instagram asked us to slow down (HTTP 429 / 'please wait')."""


class LoginRequired(FetchError):
    """Post needs an authenticated session (private/age-gated), or the
    cookie session is dead."""


class PostUnavailable(FetchError):
    """Post deleted, id wrong, or region-blocked."""


class NoActiveStories(PostUnavailable):
    """The story reel is empty: stories expired (24h), the item id is gone,
    or the account is private and not followed by the cookie's account."""


@dataclass
class PostItem:
    index: int
    media_type: str  # image|video
    url: str
    width: Optional[int] = None
    height: Optional[int] = None


@dataclass
class PostInfo:
    shortcode: str
    username: Optional[str]
    caption: Optional[str]
    taken_at: Optional[datetime]
    items: list[PostItem] = field(default_factory=list)
    source_url: Optional[str] = None  # defaults to the /p/<shortcode>/ page


# Full browser-parity navigation headers: Instagram only server-renders the
# media payload into a page when the request looks like a real navigation
# (verified: without Sec-Fetch-*/sec-ch-ua the response is an empty app shell
# with no carousel data).
_NAV_HEADERS = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}
# Headers a browser only attaches to background API calls; stripped from the
# occasional page load a cookie client makes.
_XHR_ONLY = (
    "X-IG-App-ID", "X-ASBD-ID", "X-IG-WWW-Claim", "X-Requested-With", "X-CSRFToken",
)


def build_http_client(cookies: Optional[dict[str, str]] = None) -> httpx.Client:
    headers = {
        "User-Agent": config.USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    }
    if cookies:
        # A cookie client only ever calls the private API, so it sends what
        # Instagram's own web app sends on those background (XHR) requests —
        # never page-navigation headers, which no browser attaches to them.
        headers.update({
            "Accept": "*/*",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "X-IG-App-ID": config.IG_APP_ID,
            "X-ASBD-ID": "129477",
            "X-IG-WWW-Claim": "0",
            "X-Requested-With": "XMLHttpRequest",
        })
        if "csrftoken" in cookies:
            headers["X-CSRFToken"] = cookies["csrftoken"]
    else:
        headers.update(_NAV_HEADERS)
    client = httpx.Client(
        headers=headers,
        cookies=cookies or {},
        timeout=config.REQUEST_TIMEOUT,
        follow_redirects=True,
    )
    if cookies:
        # Like the web app: echo back the session claim Instagram hands out
        # (x-ig-set-www-claim) on every later API call.
        def _track_claim(resp: httpx.Response) -> None:
            claim = resp.headers.get("x-ig-set-www-claim")
            if claim:
                client.headers["X-IG-WWW-Claim"] = claim

        client.event_hooks["response"] = [_track_claim]
    return client


def _get_page(client: httpx.Client, url: str) -> httpx.Response:
    """GET an HTML page as a browser navigation, even on a cookie client."""
    request = client.build_request("GET", url, headers=_NAV_HEADERS)
    for name in _XHR_ONLY:
        request.headers.pop(name, None)
    return client.send(request, follow_redirects=True)


def fetch(client: httpx.Client, key: str, authenticated: bool) -> list[PostInfo]:
    """Resolve a queue key (see urls.key_from_url) to one or more posts.

    A post key yields exactly one PostInfo; a story/highlight key yields one
    PostInfo per story item.
    """
    target = story_target(key)
    if target is not None:
        if not authenticated:
            raise LoginRequired(
                "Stories can only be fetched with a login cookie (none available)"
            )
        return _fetch_stories(client, target)
    if authenticated:
        return [_fetch_via_api(client, key)]
    return [_fetch_via_embed(client, key)]


# Per-request headers for API calls (the cookie client already carries the
# XHR-style defaults; see build_http_client).
def _xhr_headers(referer: str) -> dict[str, str]:
    return {"Referer": referer}


# --- authenticated: private web API ---------------------------------------

def _fetch_via_api(client: httpx.Client, shortcode: str) -> PostInfo:
    pk = pk_from_shortcode(shortcode)
    url = f"https://www.instagram.com/api/v1/media/{pk}/info/"
    resp = client.get(url, headers=_xhr_headers(f"https://www.instagram.com/p/{shortcode}/"))
    _raise_for_status(resp)
    try:
        payload = resp.json()
        item = payload["items"][0]
    except (ValueError, KeyError, IndexError) as exc:
        raise PostUnavailable(f"Media info API returned no item for {shortcode}") from exc
    return _normalise(item, shortcode)


# --- authenticated: stories and highlights --------------------------------

def _fetch_stories(client: httpx.Client, target: StoryTarget) -> list[PostInfo]:
    if target.kind == "user":
        referer = f"https://www.instagram.com/stories/{target.ident}/"
        reel_id = _user_id(client, target.ident)
        label = f"@{target.ident}"
    else:
        referer = f"https://www.instagram.com/stories/highlights/{target.ident}/"
        reel_id = f"highlight:{target.ident}"
        label = f"highlight {target.ident}"

    resp = client.get(
        "https://www.instagram.com/api/v1/feed/reels_media/",
        params={"reel_ids": reel_id},
        headers=_xhr_headers(referer),
    )
    _raise_for_status(resp)
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FetchError(f"Story API returned non-JSON for {label}") from exc

    reel = (payload.get("reels") or {}).get(reel_id)
    if reel is None and payload.get("reels_media"):
        reel = payload["reels_media"][0]
    items = (reel or {}).get("items") or []
    if target.item_pk is not None:
        items = [i for i in items if str(i.get("pk")) == target.item_pk]
    if not items:
        what = f"story item {target.item_pk} of {label}" if target.item_pk else label
        raise NoActiveStories(f"No active stories found for {what}")

    # The reel names its owner; a stories/<user>/ link names it too.
    reel_user = _username_of(reel or {}) or (target.ident if target.kind == "user" else None)
    return [_normalise_story(item, reel_user, referer) for item in items]


def _user_id(client: httpx.Client, username: str) -> str:
    """Resolve a username to its numeric id: cache, then search, then the
    profile page — the order gallery-dl uses. `web_profile_info` is avoided:
    it is the most heavily rate-limited lookup."""
    cached = userids.get(username)
    if cached:
        return cached
    refusals: list[FetchError] = []
    for strategy in (_user_id_via_search, _user_id_via_profile_page):
        try:
            user_id = strategy(client, username)
        except (RateLimited, LoginRequired) as exc:
            refusals.append(exc)  # try the next lookup before giving up
            continue
        if user_id:
            userids.put(username, user_id)
            return user_id
    # Surface a refusal (so the runner can back off / rotate cookies) over a
    # plain miss; rate limits first, since they are the actionable ones.
    for kind in (RateLimited, LoginRequired):
        for exc in refusals:
            if isinstance(exc, kind):
                raise exc
    raise PostUnavailable(f"Instagram user @{username} not found (search and profile page)")


def _user_id_via_search(client: httpx.Client, username: str) -> Optional[str]:
    resp = client.get(
        "https://www.instagram.com/web/search/topsearch/",
        params={"query": username},
        headers=_xhr_headers("https://www.instagram.com/"),
    )
    _raise_for_status(resp)
    try:
        users = resp.json().get("users") or []
    except ValueError:
        return None
    for entry in users:
        user = entry.get("user") or {}
        if str(user.get("username", "")).lower() == username.lower():
            user_id = user.get("pk") or user.get("pk_id") or user.get("id")
            return str(user_id) if user_id else None
    return None


_PROFILE_ID_RE = re.compile(r'"profile_id":"(\d+)"|"page_id":"profilePage_(\d+)"')


def _user_id_via_profile_page(client: httpx.Client, username: str) -> Optional[str]:
    resp = _get_page(client, f"https://www.instagram.com/{username}/")
    _raise_for_status(resp)
    if "/accounts/login" in str(resp.url):
        raise LoginRequired(f"Profile page for @{username} redirected to login", resp)
    match = _PROFILE_ID_RE.search(resp.text)
    return (match.group(1) or match.group(2)) if match else None


def _normalise_story(item: dict, reel_user: Optional[str], referer: str) -> PostInfo:
    pk = str(item.get("pk") or str(item.get("id", "")).split("_")[0])
    if not pk:
        raise PostUnavailable("Story item has no id")
    taken_at = item.get("taken_at")
    username = _username_of(item) or reel_user
    return PostInfo(
        shortcode=f"story_{pk}",
        username=username,
        caption=None,
        taken_at=(
            datetime.fromtimestamp(taken_at, tz=timezone.utc).replace(tzinfo=None)
            if isinstance(taken_at, (int, float)) else None
        ),
        items=[_normalise_child(item, 0)],
        source_url=(
            f"https://www.instagram.com/stories/{username}/{pk}/" if username else referer
        ),
    )


# --- browser companion: story items captured in the user's browser ---------

# Media may only be downloaded from Instagram's own CDNs: the companion
# endpoint must never make the server fetch an arbitrary URL.
_CDN_SUFFIXES = (".cdninstagram.com", ".fbcdn.net")


def infos_from_raw_items(items: list, fallback_username: Optional[str] = None) -> list[PostInfo]:
    """Normalise raw story items (as Instagram's web app received them)."""
    if not isinstance(items, list) or not items:
        raise PostUnavailable("No story items were sent")
    infos = []
    for raw in items:
        if not isinstance(raw, dict):
            raise FetchError("Story item is not an object")
        info = _normalise_story(raw, fallback_username, "https://www.instagram.com/")
        for item in info.items:
            host = (httpx.URL(item.url).host or "").lower()
            if httpx.URL(item.url).scheme != "https" or not host.endswith(_CDN_SUFFIXES):
                raise FetchError(f"Refusing non-Instagram media URL host {host!r}")
        infos.append(info)
    return infos


# --- cookie check ------------------------------------------------------------

def session_username(client: httpx.Client, user_id: str) -> str:
    """One lightweight authenticated call: which account is this session?
    Raises LoginRequired/RateLimited/FetchError like any other call."""
    resp = client.get(
        f"https://www.instagram.com/api/v1/users/{user_id}/info/",
        headers=_xhr_headers("https://www.instagram.com/"),
    )
    _raise_for_status(resp)
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FetchError("Account check returned non-JSON", resp) from exc
    if payload.get("require_login"):
        raise LoginRequired("Instagram answered require_login for this session", resp)
    username = (payload.get("user") or {}).get("username")
    if not username:
        raise FetchError("Account check returned no username", resp)
    return username


# --- anonymous: embedded JSON in the post page ----------------------------

_SCRIPT_RE = re.compile(
    r'<script type="application/json"[^>]*>(.*?)</script>', re.DOTALL
)
_MEDIA_KEYS = ("carousel_media", "image_versions2", "video_versions")


def _fetch_via_embed(client: httpx.Client, shortcode: str) -> PostInfo:
    url = f"https://www.instagram.com/p/{shortcode}/"
    # Streamed so the page (often 1-2 MB) is only ever held in `page`. An httpx
    # response refers to itself, so with client.get() each page would stay in
    # memory until the garbage collector ran, and they pile up during a job.
    with client.stream("GET", url) as resp:
        if resp.is_error:
            resp.read()  # the error detail log quotes the body
        _raise_for_status(resp)
        if "/accounts/login" in str(resp.url):
            raise LoginRequired(f"Instagram requires login to view {shortcode}")
        page = "".join(resp.iter_text())

    for match in _SCRIPT_RE.finditer(page):
        blob = match.group(1)
        if not any(key in blob for key in _MEDIA_KEYS):
            continue
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        node = _find_media_node(data, shortcode)
        if node is not None:
            return _normalise(node, shortcode)
    raise LoginRequired(
        f"No media data embedded in the page for {shortcode} "
        "(private or login-gated post?)"
    )


def _find_media_node(data: Any, shortcode: str) -> Optional[dict]:
    """Depth-first walk for the media object matching our shortcode."""
    stack = [data]
    fallback = None
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if "code" in node and any(k in node for k in _MEDIA_KEYS):
                if node.get("code") == shortcode:
                    return node
                if fallback is None:
                    fallback = node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return fallback


# --- normalisation --------------------------------------------------------

def _username_of(node: dict) -> Optional[str]:
    """Instagram names the account `user` in its API, `owner` in page data,
    and also on the caption's author; take whichever is present."""
    for key in ("user", "owner"):
        name = (node.get(key) or {}).get("username")
        if name:
            return str(name)
    caption = node.get("caption")
    if isinstance(caption, dict):
        name = (caption.get("user") or caption.get("owner") or {}).get("username")
        if name:
            return str(name)
    return None


def _normalise(item: dict, shortcode: str) -> PostInfo:
    caption = item.get("caption")
    if isinstance(caption, dict):
        caption = caption.get("text")
    taken_at = item.get("taken_at")
    if isinstance(taken_at, (int, float)):
        taken_at = datetime.fromtimestamp(taken_at, tz=timezone.utc).replace(tzinfo=None)
    else:
        taken_at = None
    username = _username_of(item)

    children = item.get("carousel_media") or [item]
    items = [_normalise_child(child, idx) for idx, child in enumerate(children)]
    if not items:
        raise PostUnavailable(f"Post {shortcode} contains no downloadable media")
    return PostInfo(
        shortcode=shortcode,
        username=username,
        caption=caption,
        taken_at=taken_at,
        items=items,
    )


def _normalise_child(node: dict, index: int) -> PostItem:
    videos = node.get("video_versions") or []
    if node.get("media_type") == 2 or videos:
        best = _best(videos)
        if best is None:
            raise PostUnavailable(f"Video item {index} has no playable rendition")
        return PostItem(index, "video", best["url"], best.get("width"), best.get("height"))

    candidates = (node.get("image_versions2") or {}).get("candidates") or []
    best = _best(candidates)
    if best is None:
        raise PostUnavailable(f"Image item {index} has no rendition candidates")
    return PostItem(
        index,
        "image",
        best["url"],
        best.get("width") or node.get("original_width"),
        best.get("height") or node.get("original_height"),
    )


def _best(candidates: list[dict]) -> Optional[dict]:
    with_urls = [c for c in candidates if c.get("url")]
    if not with_urls:
        return None
    if any(c.get("width") for c in with_urls):
        return max(with_urls, key=lambda c: (c.get("width") or 0) * (c.get("height") or 0))
    # Logged-out embeds omit dimensions; Instagram lists largest first.
    return with_urls[0]


def _raise_for_status(resp: httpx.Response) -> None:
    # Name the endpoint in every message (no secrets: cookies travel in
    # headers); the full response body is logged from exc.response.
    where = resp.request.url.path
    if resp.status_code == 429:
        raise RateLimited(f"Instagram returned HTTP 429 (rate limited) on {where}", resp)
    if resp.status_code in (401, 403):
        raise LoginRequired(f"Instagram returned HTTP {resp.status_code} on {where}", resp)
    if resp.status_code == 404:
        raise PostUnavailable(f"Instagram returned HTTP 404 on {where} (removed?)", resp)
    if resp.status_code == 400:
        body = resp.text[:200].lower()
        if "login_required" in body or "checkpoint" in body or "challenge" in body:
            raise LoginRequired(
                f"Instagram session rejected (login required/challenge) on {where}", resp
            )
        raise FetchError(f"Instagram returned HTTP 400 on {where}: {resp.text[:200]}", resp)
    if resp.status_code >= 500:
        raise FetchError(f"Instagram server error HTTP {resp.status_code} on {where}", resp)
    resp.raise_for_status()
