"""Fill in missing account names on archived media.

Items saved without an account name live in downloads/unknown/. When the
name turns up (a later fetch of the same post, or the link it came from),
the row is updated and its files move into downloads/<username>/.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlmodel import Session, select

from ..core import config
from ..db.database import session_scope
from ..db.models import Link, Media
from ..insta.urls import story_target, username_from_url, valid_username

log = logging.getLogger(__name__)


def assign(session: Session, rows: list[Media], username: str) -> int:
    """Set `username` on rows that have none; move their files out of
    downloads/unknown/. Returns how many rows changed."""
    username = valid_username(username)
    if not username:
        return 0
    unknown_dir = (config.DOWNLOAD_DIR / "unknown").resolve()
    changed = 0
    for row in rows:
        if row.username:
            continue
        row.username = username
        src = Path(row.file_path)
        try:
            in_unknown = src.resolve().parent == unknown_dir
        except OSError:
            in_unknown = False
        if in_unknown and src.exists():
            dest = config.DOWNLOAD_DIR / username / src.name
            if dest.exists():
                log.warning("Not moving %s: %s already exists", src, dest)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(src), dest)
                    sidecar = src.with_name(src.name + ".json")
                    if sidecar.exists():
                        shutil.move(str(sidecar), dest.with_name(dest.name + ".json"))
                    row.file_path = str(dest)
                except OSError as exc:
                    log.error("Couldn't move %s to %s: %s", src, dest, exc)
        session.add(row)
        changed += 1
    return changed


def repair_from_links() -> int:
    """Free pass (no Instagram requests): recover names from the links the
    items came from — stories/<user>/ links and instagram.com/<user>/p/...
    URLs. Safe to run at every start; does nothing once all are named."""
    fixed = 0
    with session_scope() as session:
        rows = session.exec(select(Media).where(Media.username.is_(None))).all()
        by_job: dict[int, list[Link]] = {}
        for row in rows:
            if row.job_id not in by_job:
                by_job[row.job_id] = list(
                    session.exec(select(Link).where(Link.job_id == row.job_id)).all()
                )
            links = by_job[row.job_id]
            name = None
            for link in links:
                if link.shortcode == row.shortcode:
                    name = username_from_url(link.url) or link.username
            if not name and row.shortcode.startswith("story_"):
                # Story items: only when the job's story links name one account.
                owners = {
                    t.ident for t in (story_target(l.shortcode) for l in links)
                    if t is not None and t.kind == "user"
                }
                if len(owners) == 1:
                    name = owners.pop()
            if name:
                fixed += assign(session, [row], name)
    if fixed:
        log.info("Filled in the account name for %d archived item(s) from their links", fixed)
    return fixed


def unknown_post_shortcodes(session: Session) -> tuple[list[str], int]:
    """(posts that can be re-checked on Instagram, story items that can't —
    expired stories are no longer fetchable)."""
    codes = session.exec(
        select(Media.shortcode).where(Media.username.is_(None)).distinct()
    ).all()
    posts = [c for c in codes if not c.startswith("story_")]
    return posts, len(codes) - len(posts)
