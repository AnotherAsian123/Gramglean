"""Story/highlight support: URL parsing and an end-to-end job against a
mocked Instagram (no network). Run from backend/: python -m pytest tests"""
from __future__ import annotations

import base64
import functools
import gc
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import tracemalloc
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
from fastapi.testclient import TestClient  # noqa: E402  (before httpx is mocked)
from sqlmodel import select  # noqa: E402

from app.core import config  # noqa: E402
from app.core.settings_service import EffectiveSettings  # noqa: E402
from app.db.database import init_db, session_scope  # noqa: E402
from app.db.models import CookieFile, Job, Link, Media  # noqa: E402
from app.insta import client as ig  # noqa: E402
from app.insta.urls import InvalidLink, key_from_url, story_target  # noqa: E402
from app.jobs import runner as runner_module  # noqa: E402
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


_REQUESTS: list[httpx.Request] = []  # everything sent to Instagram
_IDS = {"alice": "111", "quiet": "222", "noname": "444"}
_SLOW_DOWN = {
    "message": "Please wait a few minutes before you try again.",
    "require_login": True, "status": "fail",
}


def _requests(path_part: str) -> list[httpx.Request]:
    return [r for r in _REQUESTS if path_part in str(r.url)]


def _instagram(request: httpx.Request) -> httpx.Response:
    url = request.url
    if url.host == "cdn.test" or url.host.endswith(".cdninstagram.com"):
        return httpx.Response(200, content=_JPEG if url.path.endswith(".jpg") else b"\x00mp4")
    _REQUESTS.append(request)
    logged_in = "sessionid" in request.headers.get("cookie", "")
    if url.path == "/web/search/topsearch/":
        if not logged_in:
            return httpx.Response(401)
        name = url.params["query"]
        if name == "busy":
            return httpx.Response(429, json=_SLOW_DOWN)
        users = [{"user": {"pk": _IDS[name], "username": name}}] if name in _IDS else []
        users.append({"user": {"pk": "999", "username": name + "_fan"}})  # near miss
        return httpx.Response(200, json={"users": users},
                              headers={"x-ig-set-www-claim": "hmac.TEST"})
    if url.path == "/busy/":
        return httpx.Response(429, json=_SLOW_DOWN)
    if url.path == "/nosearch/":
        return httpx.Response(200, text='<html><script>{"profile_id":"333"}</script></html>')
    if url.path.startswith("/api/v1/media/") and url.path.endswith("/info/"):
        # Post by pk: the account is only under `owner` here, like page data.
        return httpx.Response(200, json={"items": [{
            "code": "FILLME1", "taken_at": 1764720000, "media_type": 1,
            "owner": {"username": "poster"},
            "image_versions2": {"candidates": [{"url": "https://cdn.test/fill.jpg",
                                                "width": 1080, "height": 1080}]},
        }]})
    if url.path.startswith("/api/v1/users/") and url.path.endswith("/info/"):
        user_id = url.path.split("/")[4]
        if not logged_in or user_id == "43":
            return httpx.Response(401, json=_SLOW_DOWN)
        return httpx.Response(200, json={"user": {"username": "jono_throwaway"}})
    if url.path == "/api/v1/feed/reels_media/":
        reel_id = url.params["reel_ids"]
        if reel_id == "111":
            return httpx.Response(200, json={"reels": {"111": {
                "user": {"username": "alice"},
                "items": [_story_item(9001), _story_item(9002, video=True)],
            }}})
        if reel_id == "444":  # reel and items carry no account name at all
            return httpx.Response(200, json={"reels": {"444": {"items": [_story_item(9005)]}}})
        if reel_id == "333":
            return httpx.Response(200, json={"reels": {"333": {
                "user": {"username": "nosearch"}, "items": [_story_item(9004)],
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
    from app.core.logging_setup import setup_logging
    setup_logging()
    init_db()
    mp = pytest.MonkeyPatch()
    mp.setattr(httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(_instagram)))
    mp.setattr(runner_module, "RATE_LIMIT_RETRY_WAIT", 0.0)
    yield
    mp.undo()


def _add_cookie(name: str = "test.txt", extra: str = "", enabled: bool = True) -> int:
    path = config.COOKIES_DIR / f"cookies_{name}"
    path.write_text(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc\n"
                    ".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\tdef\n" + extra)
    with session_scope() as s:
        row = CookieFile(filename=path.name, original_name=name, enabled=enabled)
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
    # One wait-and-retry with the same cookie before giving up on it.
    assert "rate-limited fetching story:busy with cookie 'test.txt'; retrying once in 0s" in detail
    assert "cookie 'test.txt' rate_limited while fetching story:busy; rotating" in detail
    assert len(_requests("topsearch/?query=busy")) == 2
    assert "url: https://www.instagram.com/web/search/topsearch/?query=busy" in detail
    assert "http_status: 429" in detail
    assert "Please wait a few minutes" in detail  # Instagram's own explanation


def test_api_calls_send_xhr_headers_not_navigation_headers():
    api = [r for r in _requests("/api/v1/") if r.headers.get("cookie")]
    assert api, "expected authenticated API calls in earlier tests"
    for request in api:
        assert request.headers["X-Requested-With"] == "XMLHttpRequest"
        assert request.headers["X-IG-App-ID"] == "936619743392459"
        assert request.headers["Sec-Fetch-Mode"] == "cors"
        assert "Upgrade-Insecure-Requests" not in request.headers
        assert "Sec-Fetch-User" not in request.headers


# ---- option 1: username lookup --------------------------------------------

def test_lookup_avoids_web_profile_info_and_is_cached():
    assert not _requests("web_profile_info")
    # story:alice ran in three jobs above, but its id was looked up once.
    assert len(_requests("topsearch/?query=alice")) == 1
    # The near-miss search result ("alice_fan") was not taken.
    reels = [r.url.params["reel_ids"] for r in _requests("/api/v1/feed/reels_media/")]
    assert "999" not in reels


def test_profile_page_fallback_is_a_real_page_load():
    job_id = _run(["story:nosearch"])
    assert _links(job_id)["story:nosearch"].status == "done"
    page = _requests("instagram.com/nosearch/")[-1]
    assert page.headers["Sec-Fetch-Mode"] == "navigate"
    for header in ("X-Requested-With", "X-IG-App-ID", "X-CSRFToken"):
        assert header not in page.headers
    with session_scope() as s:
        assert s.exec(select(Media).where(Media.shortcode == "story_9004")).first()


def test_www_claim_is_echoed_after_instagram_sets_it():
    after_search = _requests("/api/v1/feed/reels_media/?reel_ids=333")[-1]
    assert after_search.headers["X-IG-WWW-Claim"] == "hmac.TEST"


# ---- cookie check ------------------------------------------------------------

def _client():
    # No lifespan: its shutdown would stop the shared job pool for later tests.
    import contextlib
    from app.main import app
    return contextlib.nullcontext(TestClient(app))


def test_cookie_check_reports_account_or_rejection():
    good = _add_cookie("good.txt", ".instagram.com\tTRUE\t/\tTRUE\t0\tds_user_id\t42\n", enabled=False)
    revoked = _add_cookie("revoked.txt", ".instagram.com\tTRUE\t/\tTRUE\t0\tds_user_id\t43\n", enabled=False)
    expired = _add_cookie("expired.txt", enabled=False)
    path = config.COOKIES_DIR / "cookies_expired.txt"
    path.write_text(path.read_text().replace("\t0\tsessionid", "\t1600000000\tsessionid"))
    partial = _add_cookie("partial.txt", enabled=False)

    with _client() as client:
        r = client.post(f"/api/cookies/{good}/check").json()
        assert (r["status"], r["account"]) == ("ok", "jono_throwaway")
        assert r["cookie"]["status"] == "ok"

        r = client.post(f"/api/cookies/{revoked}/check").json()
        assert r["status"] == "invalid" and "rejected this session" in r["summary"]
        assert r["cookie"]["status"] == "invalid"

        calls = len(_REQUESTS)
        r = client.post(f"/api/cookies/{expired}/check").json()
        assert r["status"] == "invalid" and "expired" in r["summary"]
        assert any("EXPIRED 2020-09-13" in n for n in r["notes"])
        r = client.post(f"/api/cookies/{partial}/check").json()
        assert r["status"] == "error" and "ds_user_id" in r["summary"]
        assert len(_REQUESTS) == calls  # both decided from the file alone

    log = (config.LOGS_DIR / "gramglean.log").read_text()
    assert "cookie check 'revoked.txt'" in log and "http_status: 401" in log


# ---- option 3: browser companion ---------------------------------------------

def _companion_item(pk: int, host: str = "scontent-syd2-1.cdninstagram.com") -> dict:
    return {
        "pk": pk, "taken_at": 1764720000, "media_type": 1, "product_type": "story",
        "image_versions2": {"candidates": [{"url": f"https://{host}/v/{pk}.jpg",
                                            "width": 1080, "height": 1920}]},
        "user": {"username": "carol"},
    }


def _wait_for_job(job_id: int) -> Job:
    import time
    for _ in range(100):
        with session_scope() as s:
            job = s.get(Job, job_id)
            if job.status not in ("queued", "running"):
                s.expunge(job)
                return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_companion_userscript_and_ingest():
    with _client() as client:
        script = client.get("/api/companion/gramglean.user.js")
        assert script.status_code == 200
        assert "// @connect      testserver" in script.text
        assert 'const SERVER = "http://testserver";' in script.text
        token = script.text.split('const TOKEN = "')[1].split('"')[0]
        assert len(token) > 20 and "__TOKEN__" not in script.text

        body = {"page_url": "https://www.instagram.com/stories/carol/9101/?r=1",
                "items": [_companion_item(9101), _companion_item(9102)]}
        assert client.post("/api/companion/ingest", json=body).status_code == 401
        assert client.post("/api/companion/ingest", json=body,
                           headers={"X-Gramglean-Token": "wrong"}).status_code == 401

        calls = len(_REQUESTS)
        r = client.post("/api/companion/ingest", json=body,
                        headers={"X-Gramglean-Token": token})
        assert r.status_code == 201 and r.json()["items"] == 2
        job = _wait_for_job(r.json()["job_id"])
        assert (job.downloaded, job.failed, job.cookie_used) == (2, 0, None)
        assert len(_REQUESTS) == calls  # not a single call to Instagram's API

        # The server only ever downloads from Instagram's CDNs.
        evil = dict(body, items=[_companion_item(9103, host="192.168.1.1")])
        r = client.post("/api/companion/ingest", json=evil, headers={"X-Gramglean-Token": token})
        assert r.status_code == 400 and "log file" in r.json()["detail"]
        # And only for story pages.
        post = dict(body, page_url="https://www.instagram.com/p/DcZ7gGEkiM8/")
        r = client.post("/api/companion/ingest", json=post, headers={"X-Gramglean-Token": token})
        assert r.status_code == 400

    with session_scope() as s:
        media = {m.shortcode for m in s.exec(select(Media)).all()}
        from app.db.models import LinkPayload
        assert not s.exec(select(LinkPayload)).all()  # payload consumed and removed
    assert {"story_9101", "story_9102"} <= media
    assert (config.DOWNLOAD_DIR / "carol").is_dir()


# ---- SPA deep links ----------------------------------------------------------

def test_spa_deep_links_fall_back_to_index(tmp_path):
    """Refreshing /settings or /jobs/3 must serve the app, not a 404."""
    from starlette.applications import Starlette
    from app.main import SPAStaticFiles

    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "app.js").write_text("console.log(1)")
    spa = Starlette()
    spa.mount("/", SPAStaticFiles(directory=str(tmp_path), html=True))
    client = TestClient(spa)
    for path in ("/", "/settings", "/gallery", "/jobs/3"):
        r = client.get(path)
        assert (r.status_code, "id=root" in r.text) == (200, True), path
    assert client.get("/app.js").text == "console.log(1)"  # real files still served


# ---- gallery delete ------------------------------------------------------------

def _media_row(shortcode: str, path: Path, media_type: str = "image") -> int:
    with session_scope() as s:
        row = Media(job_id=1, shortcode=shortcode, child_index=0, username="del",
                    media_type=media_type, file_path=str(path))
        s.add(row)
        s.flush()
        return row.id


def test_delete_media_removes_file_sidecar_and_row():
    folder = config.DOWNLOAD_DIR / "del"
    folder.mkdir(parents=True, exist_ok=True)
    video = folder / "20261217_DEL1.mp4"
    video.write_bytes(b"\x00mp4")
    sidecar = folder / "20261217_DEL1.mp4.json"
    sidecar.write_text("{}")
    gone = folder / "20261217_DEL2.jpg"  # already removed from disk by hand
    outside = config.CONFIG_DIR / "not-a-download.jpg"
    outside.write_bytes(_JPEG)

    video_id = _media_row("DEL1", video, "video")
    gone_id = _media_row("DEL2", gone)
    outside_id = _media_row("DEL3", outside)

    with _client() as client:
        assert client.delete(f"/api/media/{video_id}").json() == {"ok": True}
        assert not video.exists() and not sidecar.exists()
        assert client.delete(f"/api/media/{video_id}").status_code == 404

        assert client.delete(f"/api/media/{gone_id}").status_code == 200

        r = client.delete(f"/api/media/{outside_id}")
        assert r.status_code == 409 and "log file" in r.json()["detail"]
        assert outside.exists()

    with session_scope() as s:
        assert s.get(Media, video_id) is None and s.get(Media, gone_id) is None
        assert s.get(Media, outside_id) is not None
    assert "Refusing to delete media" in (config.LOGS_DIR / "gramglean.log").read_text()


# ---- thumbnails & post ordering --------------------------------------------------

def test_thumbnails_are_small_cached_and_removed_with_the_photo():
    from datetime import datetime
    from PIL import Image
    folder = config.DOWNLOAD_DIR / "thumbs-user"
    folder.mkdir(parents=True, exist_ok=True)
    big = folder / "20261217_THUMB1.jpg"
    Image.new("RGB", (1080, 1350), (120, 40, 200)).save(big, quality=92)
    broken = folder / "20261217_THUMB2.jpg"
    broken.write_bytes(b"not really a jpeg")
    with session_scope() as s:
        rows = [Media(job_id=1, shortcode="THUMB1", child_index=0, username="thumbs-user",
                      media_type="image", file_path=str(big), taken_at=datetime(2026, 12, 17)),
                Media(job_id=1, shortcode="THUMB2", child_index=0, username="thumbs-user",
                      media_type="image", file_path=str(broken), taken_at=datetime(2026, 12, 16))]
        s.add_all(rows)
        s.flush()
        good_id, broken_id = rows[0].id, rows[1].id

    with _client() as client:
        r = client.get(f"/api/media/{good_id}/thumb?v=THUMB1_0")
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
        assert "immutable" in r.headers["cache-control"]
        with Image.open(io.BytesIO(r.content)) as thumb:
            assert max(thumb.size) == 512 and thumb.size == (410, 512)
        assert len(r.content) < 60_000
        cached = config.THUMBS_DIR / f"{good_id}.webp"
        assert cached.exists()
        assert client.get(f"/api/media/{good_id}/thumb").content == r.content

        # Unreadable as an image: the original is served instead of an error.
        r = client.get(f"/api/media/{broken_id}/thumb")
        assert r.status_code == 200 and r.content == b"not really a jpeg"

        client.delete(f"/api/media/{good_id}")
        assert not cached.exists()


def test_media_list_keeps_a_carousel_together_in_order():
    from datetime import datetime
    when = datetime(2030, 1, 1)
    with session_scope() as s:
        for child in (2, 0, 1):  # inserted out of order on purpose
            s.add(Media(job_id=9000, shortcode="CAROUSEL", child_index=child, username="order",
                        media_type="image", file_path=f"/nowhere/{child}.jpg", taken_at=when))
    with _client() as client:
        items = client.get("/api/media?limit=3").json()["items"]
    assert [(m["shortcode"], m["child_index"]) for m in items] == [
        ("CAROUSEL", 0), ("CAROUSEL", 1), ("CAROUSEL", 2)]


def test_newest_download_comes_first_even_for_an_older_post():
    """An 8 Dec post downloaded today must not sink below posts from 20 Dec
    that were downloaded last week (the gallery used to sort by post date)."""
    from datetime import datetime
    with session_scope() as s:
        # Earlier job: two recent posts.
        for code, day in (("RECENT1", 20), ("RECENT2", 21)):
            s.add(Media(job_id=9100, shortcode=code, child_index=0, username="order",
                        media_type="image", file_path=f"/nowhere/{code}.jpg",
                        taken_at=datetime(2031, 12, day)))
        # Later job: an older post with three items, plus a newer one.
        for child in range(3):
            s.add(Media(job_id=9101, shortcode="OLDPOST", child_index=child, username="order",
                        media_type="image", file_path=f"/nowhere/old{child}.jpg",
                        taken_at=datetime(2031, 12, 8)))
        s.add(Media(job_id=9101, shortcode="SAMEJOB", child_index=0, username="order",
                    media_type="image", file_path="/nowhere/same.jpg", taken_at=datetime(2031, 12, 9)))
    with _client() as client:
        items = client.get("/api/media?limit=6").json()["items"]
    assert [(m["shortcode"], m["child_index"]) for m in items] == [
        ("SAMEJOB", 0),  # newest job first; within a job, newest post first
        ("OLDPOST", 0), ("OLDPOST", 1), ("OLDPOST", 2),
        ("RECENT2", 0), ("RECENT1", 0),
    ]


def test_job_media_lists_only_that_jobs_files_in_gallery_order():
    from datetime import datetime
    rows = [(901, "JOBOLD", 0, datetime(2026, 1, 1)), (901, "JOBNEW", 1, datetime(2026, 2, 1)),
            (902, "OTHERJOB", 0, datetime(2026, 3, 1)), (901, "JOBNEW", 0, datetime(2026, 2, 1))]
    with session_scope() as s:
        for job_id, code, child, when in rows:
            s.add(Media(job_id=job_id, shortcode=code, child_index=child, username="jobmedia",
                        media_type="image", file_path=f"/nowhere/{code}{child}.jpg", taken_at=when))
    with _client() as client:
        items = client.get("/api/jobs/901/media").json()
        assert client.get("/api/jobs/999999/media").json() == []
    assert [(m["shortcode"], m["child_index"]) for m in items] == [
        ("JOBNEW", 0), ("JOBNEW", 1), ("JOBOLD", 0)]


# ---- account names -------------------------------------------------------------

def test_username_read_from_owner_and_caption():
    from app.insta import client as ig
    base = {"image_versions2": {"candidates": [{"url": "https://cdn.test/a.jpg", "width": 1, "height": 1}]}}
    assert ig._normalise({**base, "owner": {"username": "owned"}}, "X1").username == "owned"
    assert ig._normalise({**base, "caption": {"text": "hi", "user": {"username": "capt"}}}, "X2").username == "capt"
    assert ig._normalise({**base, "user": {"username": "first"}, "owner": {"username": "second"}}, "X3").username == "first"


@pytest.mark.parametrize("url,name", [
    ("https://www.instagram.com/someone/p/DcZ7gGEkiM8/", "someone"),
    ("instagram.com/some.one_2/reel/DcZ7gGEkiM8", "some.one_2"),
    ("https://www.instagram.com/stories/storyteller/3512/", "storyteller"),
    ("https://www.instagram.com/p/DcZ7gGEkiM8/", None),
    ("https://www.instagram.com/stories/highlights/123/", None),
    ("https://www.instagram.com/../p/X/", None),
])
def test_username_from_url(url, name):
    from app.insta.urls import username_from_url
    assert username_from_url(url) == name


def test_story_without_owner_uses_the_link_username():
    job_id = _run(["story:noname"])
    assert _links(job_id)["story:noname"].status == "done"
    with session_scope() as s:
        row = s.exec(select(Media).where(Media.shortcode == "story_9005")).one()
        assert row.username == "noname"
        assert Path(row.file_path).parent == config.DOWNLOAD_DIR / "noname"


def _nameless(shortcode: str, job_id: int, name: str = "x.jpg") -> int:
    unknown = config.DOWNLOAD_DIR / "unknown"
    unknown.mkdir(parents=True, exist_ok=True)
    path = unknown / name
    path.write_bytes(_JPEG)
    with session_scope() as s:
        row = Media(job_id=job_id, shortcode=shortcode, child_index=0, media_type="image",
                    file_path=str(path))
        s.add(row)
        s.flush()
        return row.id


def test_startup_repair_names_items_from_their_links_and_moves_files():
    from app.jobs import accounts
    with session_scope() as s:
        job = Job(link_count=2)
        s.add(job)
        s.flush()
        s.add(Link(job_id=job.id, url="https://www.instagram.com/linkuser/p/REPAIR1/", shortcode="REPAIR1"))
        s.add(Link(job_id=job.id, url="https://www.instagram.com/stories/storyowner/", shortcode="story:storyowner"))
        job_id = job.id
    post_id = _nameless("REPAIR1", job_id, "20261201_REPAIR1.jpg")
    story_id = _nameless("story_77", job_id, "20261201_story_77.jpg")
    orphan_id = _nameless("NOLINK1", job_id, "20261201_NOLINK1.jpg")

    assert accounts.repair_from_links() == 2
    with session_scope() as s:
        post, story, orphan = s.get(Media, post_id), s.get(Media, story_id), s.get(Media, orphan_id)
        assert (post.username, story.username, orphan.username) == ("linkuser", "storyowner", None)
        assert Path(post.file_path) == config.DOWNLOAD_DIR / "linkuser" / "20261201_REPAIR1.jpg"
        assert Path(post.file_path).exists() and Path(story.file_path).exists()
        assert not (config.DOWNLOAD_DIR / "unknown" / "20261201_REPAIR1.jpg").exists()
    assert accounts.repair_from_links() == 0  # idempotent


def test_refetching_an_archived_post_fills_in_its_account():
    row_id = _nameless("FILLME1", 1, "20261201_FILLME1.jpg")
    job_id = _run(["FILLME1"])
    assert _links(job_id)["FILLME1"].status == "skipped"  # nothing re-downloaded
    with session_scope() as s:
        row = s.get(Media, row_id)
        assert row.username == "poster"
        assert Path(row.file_path) == config.DOWNLOAD_DIR / "poster" / "20261201_FILLME1.jpg"


def test_repair_endpoint_rechecks_posts_and_counts_lost_stories():
    _nameless("ORPHAN2", 999, "20261201_ORPHAN2.jpg")
    _nameless("story_88", 999, "20261201_story_88.jpg")
    with _client() as client:
        r = client.post("/api/media/repair-accounts").json()
    assert r["rechecking"] >= 1 and r["job_id"] and r["stories_unrecoverable"] >= 1
    job = _wait_for_job(r["job_id"])
    assert job.link_count == r["rechecking"]


# ---- memory ---------------------------------------------------------------

def test_optional_libraries_are_not_loaded_at_startup():
    """Pillow and cryptography cost ~12 MB; a start without a cookie key or
    new thumbnails must not pay for them."""
    code = ("import sys, app.main; "
            "print([m for m in ('PIL', 'cryptography') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_post_pages_are_released_without_waiting_for_the_garbage_collector():
    node = {"code": "BIGPAGE", "user": {"username": "someone"}, "taken_at": 1750000000,
            "image_versions2": {"candidates": [{"url": "https://x.cdninstagram.com/a.jpg"}]}}
    page = (f"<html>{'x' * 1_000_000}<script type=\"application/json\">"
            f"{json.dumps(node)}</script></html>")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        with httpx.Client(transport=transport) as http:
            for _ in range(8):
                [info] = ig.fetch(http, "BIGPAGE", authenticated=False)
                assert info.username == "someone"
            held = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
        gc.enable()
    # MockTransport's own responses keep one copy each; ours must add none.
    assert held < 9 * len(page)


def test_encrypted_cookies_still_round_trip():
    code = ("from app.core import crypto; data = b'sessionid'; enc = crypto.encrypt(data); "
            "assert crypto.is_encrypted(enc) and crypto.decrypt(enc) == data; print('ok')")
    for key in ("a passphrase", base64.urlsafe_b64encode(b"k" * 32).decode()):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             cwd=Path(__file__).resolve().parents[1],
                             env={**os.environ, "COOKIE_ENCRYPTION_KEY": key})
        assert out.stdout.strip() == "ok", out.stderr
