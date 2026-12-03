"""Story/highlight support: URL parsing and an end-to-end job against a
mocked Instagram (no network). Run from backend/: python -m pytest tests"""
from __future__ import annotations

import base64
import functools
import io
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="gramglean-test-"))
os.environ["CONFIG_DIR"] = str(_TMP / "config")
os.environ["DOWNLOAD_DIR"] = str(_TMP / "downloads")
os.environ.pop("COOKIE_ENCRYPTION_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import piexif  # noqa: E402
import piexif.helper  # noqa: E402
import pytest  # noqa: E402
from sqlmodel import select  # noqa: E402

from app.core import config  # noqa: E402
from app.core.settings_service import EffectiveSettings  # noqa: E402
from app.db.database import init_db, session_scope  # noqa: E402
from app.db.models import CookieFile, Job, Link, Media  # noqa: E402
from app.insta.urls import InvalidLink, key_from_url, story_target  # noqa: E402
from app.jobs.runner import JobRunner  # noqa: E402

# Smallest valid baseline JPEG (1x1 px), so EXIF embedding is exercised for real.
_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////"
    "////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBAB"
    "AAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
)


# ---- URL parsing ----------------------------------------------------------

def _share(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


@pytest.mark.parametrize("url,key", [
    ("https://www.instagram.com/p/DcZ7gGEkiM8/", "DcZ7gGEkiM8"),
    ("instagram.com/reel/DcZ7gGEkiM8?igsh=abc", "DcZ7gGEkiM8"),
    ("https://www.instagram.com/stories/Some.User_1/", "story:some.user_1"),
    ("https://instagram.com/stories/someuser", "story:someuser"),
    ("https://www.instagram.com/stories/someuser/3512345678901234567/", "story:someuser:3512345678901234567"),
    ("https://www.instagram.com/stories/someuser/3512345678901234567?utm_source=ig_story_item_share&igsh=x",
     "story:someuser:3512345678901234567"),
    ("https://www.instagram.com/stories/highlights/17991234567890123/", "highlight:17991234567890123"),
    (f"https://www.instagram.com/s/{_share('highlight:17991234567890123')}?igsh=x", "highlight:17991234567890123"),
    (f"https://www.instagram.com/s/{_share('highlight:17991234567890123')}"
     "?story_media_id=3512345678901234567_42&igsh=x", "highlight:17991234567890123:3512345678901234567"),
])
def test_key_from_url(url, key):
    assert key_from_url(url) == key


@pytest.mark.parametrize("url", [
    "https://www.instagram.com/stories/highlights/",
    "https://www.instagram.com/s/not-base64-highlight",
    f"https://www.instagram.com/s/{_share('user:123')}",
    "https://www.instagram.com/someuser/",
    "https://example.com/stories/someuser/",
])
def test_rejected_links(url):
    with pytest.raises(InvalidLink):
        key_from_url(url)


def test_story_target_roundtrip():
    assert story_target("DcZ7gGEkiM8") is None
    t = story_target("highlight:555:9003")
    assert (t.kind, t.ident, t.item_pk) == ("highlight", "555", "9003")
    t = story_target("story:alice")
    assert (t.kind, t.ident, t.item_pk) == ("user", "alice", None)


# ---- end-to-end against a mocked Instagram --------------------------------

def _story_item(pk: int, video: bool = False) -> dict:
    item = {
        "pk": pk, "id": f"{pk}_111", "taken_at": 1764720000 + pk,
        "media_type": 2 if video else 1,
        "image_versions2": {"candidates": [
            {"url": f"https://cdn.test/{pk}_small.jpg", "width": 320, "height": 568},
            {"url": f"https://cdn.test/{pk}.jpg", "width": 1080, "height": 1920},
        ]},
    }
    if video:
        item["video_versions"] = [{"url": f"https://cdn.test/{pk}.mp4", "width": 720, "height": 1280}]
    return item


_API_REQUESTS: list[httpx.Request] = []


def _instagram(request: httpx.Request) -> httpx.Response:
    url = request.url
    if url.path.startswith("/api/"):
        _API_REQUESTS.append(request)
    if url.host == "cdn.test":
        return httpx.Response(200, content=_JPEG if url.path.endswith(".jpg") else b"\x00mp4")
    if url.path == "/api/v1/users/web_profile_info/":
        if "sessionid" not in request.headers.get("cookie", ""):
            return httpx.Response(401)
        name = url.params["username"]
        if name == "ghost":
            return httpx.Response(404)
        if name == "busy":
            return httpx.Response(429, json={
                "message": "Please wait a few minutes before you try again.",
                "require_login": True, "status": "fail",
            })
        return httpx.Response(200, json={"data": {"user": {"id": {"alice": "111", "quiet": "222"}[name]}}})
    if url.path == "/api/v1/feed/reels_media/":
        reel_id = url.params["reel_ids"]
        if reel_id == "111":
            return httpx.Response(200, json={"reels": {"111": {
                "user": {"username": "alice"},
                "items": [_story_item(9001), _story_item(9002, video=True)],
            }}})
        if reel_id == "highlight:555":
            # Older response shape: list under reels_media.
            return httpx.Response(200, json={"reels_media": [{
                "user": {"username": "alice"}, "items": [_story_item(9003)],
            }]})
        return httpx.Response(200, json={"reels": {}})  # private / nothing active
    return httpx.Response(404)


@pytest.fixture(scope="module", autouse=True)
def _mock_instagram():
    init_db()
    mp = pytest.MonkeyPatch()
    mp.setattr(httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(_instagram)))
    yield
    mp.undo()


def _add_cookie() -> int:
    path = config.COOKIES_DIR / "cookies_test.txt"
    path.write_text(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc\n"
                    ".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\tdef\n")
    with session_scope() as s:
        row = CookieFile(filename=path.name, original_name="test.txt")
        s.add(row)
        s.flush()
        return row.id


def _run(keys: list[str]) -> int:
    with session_scope() as s:
        job = Job(link_count=len(keys))
        s.add(job)
        s.flush()
        for key in keys:
            s.add(Link(job_id=job.id, url=f"test://{key}", shortcode=key))
        job_id = job.id
    settings = EffectiveSettings(rate_limit_min=0.0, rate_limit_max=0.0, download_threads=2)
    JobRunner(job_id, settings, threading.Event()).run()
    return job_id


def _links(job_id: int) -> dict[str, Link]:
    with session_scope() as s:
        rows = s.exec(select(Link).where(Link.job_id == job_id)).all()
        for r in rows:
            s.expunge(r)
        return {r.shortcode: r for r in rows}


def test_stories_end_to_end():
    # 1) No cookie: story links fail with the login message; nothing downloaded.
    job_id = _run(["story:alice"])
    link = _links(job_id)["story:alice"]
    assert link.status == "failed" and "valid login" in link.error

    cookie_id = _add_cookie()

    # 2) All active stories (username only), a single item already covered by
    #    it, a highlight via the list-shaped response, and an empty reel.
    job_id = _run(["story:alice", "story:alice:9001", "highlight:555", "story:quiet"])
    links = _links(job_id)
    assert links["story:alice"].status == "done"
    assert links["story:alice"].media_count == 2
    assert links["story:alice:9001"].status == "skipped"  # archived moments ago
    assert links["highlight:555"].status == "done"
    assert links["story:quiet"].status == "failed"
    assert "No active stories" in links["story:quiet"].error

    with session_scope() as s:
        job = s.get(Job, job_id)
        assert (job.downloaded, job.skipped, job.failed) == (3, 1, 1)
        media = {m.shortcode: m for m in s.exec(select(Media)).all()}
        for m in media.values():
            s.expunge(m)
        # An empty reel is not a dead session: the cookie must stay usable.
        assert s.get(CookieFile, cookie_id).status == "ok"

    assert set(media) == {"story_9001", "story_9002", "story_9003"}
    assert media["story_9002"].media_type == "video"
    image = Path(media["story_9001"].file_path)
    assert image.parent == config.DOWNLOAD_DIR / "alice"
    assert image.name.endswith("_story_9001.jpg")

    # Full-res rendition picked, metadata embedded with the story URL.
    exif = piexif.load(str(image))
    payload = json.loads(piexif.helper.UserComment.load(exif["Exif"][piexif.ExifIFD.UserComment]))
    assert payload["source_url"] == "https://www.instagram.com/stories/alice/9001/"
    assert payload["width"] == 1080
    sidecar = json.loads(Path(media["story_9002"].file_path + ".json").read_text())
    assert sidecar["media_type"] == "video"

    # 3) Re-running the same link is a no-op.
    job_id = _run(["story:alice"])
    assert _links(job_id)["story:alice"].status == "skipped"


def test_unknown_user_fails_cleanly():
    job_id = _run(["story:ghost"])
    link = _links(job_id)["story:ghost"]
    assert link.status == "failed" and "unavailable" in link.error


def test_rate_limited_story_reports_the_real_cause():
    job_id = _run(["story:busy"])
    link = _links(job_id)["story:busy"]
    # Not "needs a valid login": the cookie was rate-limited, say so.
    assert link.status == "failed" and "rate-limited" in link.error

    detail = (config.LOGS_DIR / "failed_downloads.log").read_text()
    assert "cookie 'test.txt' rate_limited while fetching story:busy; rotating" in detail
    assert "url: https://www.instagram.com/api/v1/users/web_profile_info/?username=busy" in detail
    assert "http_status: 429" in detail
    assert "Please wait a few minutes" in detail  # Instagram's own explanation


def test_api_calls_send_xhr_headers_not_navigation_headers():
    api = [r for r in _API_REQUESTS if r.headers.get("cookie")]
    assert api, "expected authenticated API calls in earlier tests"
    for request in api:
        assert request.headers["X-Requested-With"] == "XMLHttpRequest"
        assert request.headers["X-IG-App-ID"] == "936619743392459"
        assert request.headers["Sec-Fetch-Mode"] == "cors"
        assert "Upgrade-Insecure-Requests" not in request.headers
        assert "Sec-Fetch-User" not in request.headers
