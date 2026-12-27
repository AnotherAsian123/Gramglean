from __future__ import annotations

import logging
import mimetypes
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlmodel import Session, func, select

from ..core import config, thumbs
from ..db.database import get_session
from ..db.models import Job, Link, Media
from ..jobs import accounts
from ..jobs.errors import write_failure_detail
from ..jobs.manager import manager

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/media")
def list_media(
    username: Optional[str] = None,
    media_type: Optional[str] = None,
    offset: int = 0,
    limit: int = 60,
    session: Session = Depends(get_session),
) -> dict:
    limit = max(1, min(200, limit))
    query = select(Media)
    count_query = select(func.count()).select_from(Media)
    if username:
        query = query.where(Media.username == username)
        count_query = count_query.where(Media.username == username)
    if media_type in ("image", "video"):
        query = query.where(Media.media_type == media_type)
        count_query = count_query.where(Media.media_type == media_type)
    total = session.exec(count_query).one()
    # Newest download first (by the job that last added to the post), so a
    # just-downloaded older post shows at the top; within a job, newest post
    # first; a carousel's items stay together, in their own order.
    latest = (
        select(Media.shortcode, func.max(Media.job_id).label("latest_job"))
        .group_by(Media.shortcode)
        .subquery()
    )
    rows = session.exec(
        query.join(latest, latest.c.shortcode == Media.shortcode)
        .order_by(latest.c.latest_job.desc(), Media.taken_at.desc(),
                  Media.shortcode, Media.child_index)
        .offset(offset).limit(limit)
    ).all()
    return {"total": total, "items": rows}


@router.get("/media/usernames")
def list_usernames(session: Session = Depends(get_session)) -> list[dict]:
    rows = session.exec(
        select(Media.username, func.count())
        .group_by(Media.username)
        .order_by(func.count().desc())
    ).all()
    return [{"username": u or "unknown", "count": c} for u, c in rows]


@router.post("/media/repair-accounts")
def repair_accounts(session: Session = Depends(get_session)) -> dict:
    """Find account names for items saved without one: first from the links
    they came from (no requests), then by re-checking the remaining posts on
    Instagram in a normal, rate-limited job (archived files aren't
    re-downloaded; they just get their name and move to its folder)."""
    fixed = accounts.repair_from_links()
    posts, stories = accounts.unknown_post_shortcodes(session)
    job_id = None
    if posts:
        job = Job(link_count=len(posts))
        session.add(job)
        session.commit()
        session.refresh(job)
        for code in posts:
            session.add(Link(job_id=job.id, url=f"https://www.instagram.com/p/{code}/",
                             shortcode=code))
        session.commit()
        job_id = job.id
        manager.submit(job.id)
    log.info("Account repair: %d fixed from links, %d post(s) re-checking (job %s), "
             "%d story item(s) not recoverable", fixed, len(posts), job_id, stories)
    return {"fixed_from_links": fixed, "rechecking": len(posts), "job_id": job_id,
            "stories_unrecoverable": stories}


@router.delete("/media/{media_id}")
def delete_media(media_id: int, session: Session = Depends(get_session)) -> dict:
    """Delete a downloaded item: its file, its .json sidecar (videos) and its
    archive row. Re-pasting the post's link later downloads it again."""
    row = session.get(Media, media_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Media not found")
    path = Path(row.file_path)
    if not path.resolve().is_relative_to(config.DOWNLOAD_DIR.resolve()):
        log.error("Refusing to delete media %d: %s is outside DOWNLOAD_DIR %s",
                  media_id, path, config.DOWNLOAD_DIR)
        raise HTTPException(status_code=409, detail=(
            "This file isn't inside the downloads folder, so Gramglean won't delete "
            "it. See the log file for full details."))
    for target in (path, path.with_name(path.name + ".json")):
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            write_failure_detail(log, job_id=0,
                                 context=f"delete media {media_id}: {target}", exc=exc)
            raise HTTPException(status_code=500, detail=(
                "Couldn't delete the file — check the downloads folder's permissions. "
                "See the log file for full details.")) from exc
    thumbs.remove(media_id)
    session.delete(row)
    session.commit()
    log.info("Deleted media %d (%s child %d): %s",
             media_id, row.shortcode, row.child_index, path)
    return {"ok": True}


_CHUNK = 64 * 1024


@router.get("/media/{media_id}/file")
def media_file(media_id: int, request: Request, session: Session = Depends(get_session)):
    row = session.get(Media, media_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Media not found")
    path = Path(row.file_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File missing on disk")
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

    range_header = request.headers.get("range")
    if range_header is None:
        return FileResponse(path, media_type=mime, filename=path.name)
    return _range_response(path, mime, range_header)


@router.get("/media/{media_id}/thumb")
def media_thumb(media_id: int, session: Session = Depends(get_session)):
    """Small WebP for gallery tiles; the original if it can't be thumbnailed."""
    row = session.get(Media, media_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Media not found")
    source = Path(row.file_path)
    if not source.exists():
        raise HTTPException(status_code=404, detail="File missing on disk")
    thumb = thumbs.get_or_create(media_id, source) if row.media_type == "image" else None
    if thumb is None:
        return FileResponse(source, media_type=mimetypes.guess_type(source.name)[0])
    # The URL carries the post's shortcode (?v=...), so a reused id never
    # shows a stale cached thumbnail.
    return FileResponse(thumb, media_type="image/webp",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


def _range_response(path: Path, mime: str, range_header: str):
    """Minimal single-range implementation so video scrubbing works."""
    size = os.path.getsize(path)
    try:
        unit, _, spec = range_header.partition("=")
        if unit.strip().lower() != "bytes":
            raise ValueError
        start_s, _, end_s = spec.split(",")[0].partition("-")
        start = int(start_s) if start_s else size - int(end_s)
        end = int(end_s) if start_s and end_s else size - 1
        if start < 0 or start > end:
            raise ValueError
        end = min(end, size - 1)
    except (ValueError, TypeError):
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})

    length = end - start + 1

    def stream():
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Content-Range": f"bytes {start}-{end}/{size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
    }
    return StreamingResponse(stream(), status_code=206, media_type=mime, headers=headers)
