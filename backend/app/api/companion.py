"""Browser companion: a userscript that runs in your logged-in browser and
sends the story items Instagram already showed you, so the server never has
to call Instagram's API for them (nothing to rate-limit)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlmodel import Session

from ..core import companion
from ..db.database import get_session
from ..db.models import Job, Link, LinkPayload
from ..insta import client as ig
from ..insta.urls import InvalidLink, key_from_url, story_target
from ..jobs.errors import write_failure_detail
from ..jobs.manager import manager

router = APIRouter()
log = logging.getLogger(__name__)

_TEMPLATE = Path(__file__).resolve().parent.parent / "companion" / "gramglean.user.js"
_MAX_ITEMS = 200
_MAX_BYTES = 5 * 1024 * 1024


@router.get("/companion/gramglean.user.js", include_in_schema=False)
def userscript(request: Request, session: Session = Depends(get_session)) -> Response:
    """The userscript, pre-filled with this server's address and the token.
    The .user.js suffix makes Tampermonkey/Violentmonkey offer to install it."""
    server = str(request.base_url).rstrip("/")
    script = (
        _TEMPLATE.read_text(encoding="utf-8")
        .replace("__SERVER__", server)
        .replace("__HOST__", request.url.hostname or "localhost")
        .replace("__TOKEN__", companion.token(session))
    )
    return Response(script, media_type="text/javascript",
                    headers={"Cache-Control": "no-store"})


class IngestBody(BaseModel):
    page_url: str
    items: list


class IngestResult(BaseModel):
    job_id: int
    items: int


@router.post("/companion/ingest", status_code=201, response_model=IngestResult)
def ingest(
    body: IngestBody,
    x_gramglean_token: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> IngestResult:
    if not companion.check(session, x_gramglean_token):
        raise HTTPException(status_code=401, detail=(
            "Gramglean rejected the companion's token — reinstall the userscript "
            "from Gramglean's Settings page."))
    try:
        key = key_from_url(body.page_url)
    except InvalidLink:
        key = None
    target = story_target(key) if key else None
    if target is None:
        raise HTTPException(status_code=400, detail="Open an Instagram story or highlight first.")

    data = json.dumps(body.items, ensure_ascii=False)
    if len(body.items) > _MAX_ITEMS or len(data.encode("utf-8")) > _MAX_BYTES:
        raise HTTPException(status_code=400, detail="Too much data in one go — send fewer stories.")
    try:
        infos = ig.infos_from_raw_items(
            body.items, target.ident if target.kind == "user" else None
        )
    except ig.FetchError as exc:
        write_failure_detail(log, job_id=0,
                             context=f"companion ingest page_url={body.page_url}", exc=exc)
        raise HTTPException(status_code=400, detail=(
            "The browser sent story data Gramglean can't use. "
            "See the log file for full details.")) from exc

    job = Job(link_count=1)
    session.add(job)
    session.commit()
    session.refresh(job)
    link = Link(job_id=job.id, url=body.page_url.split("?")[0], shortcode=key)
    session.add(link)
    session.commit()
    session.refresh(link)
    session.add(LinkPayload(link_id=link.id, data=data))
    session.commit()

    log.info("Companion sent %d story item(s) for %s -> job %d", len(infos), key, job.id)
    manager.submit(job.id)
    return IngestResult(job_id=job.id, items=len(infos))
