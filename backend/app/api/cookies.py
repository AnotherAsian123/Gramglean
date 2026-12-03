from __future__ import annotations

import logging
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel
from sqlmodel import Session, select

from ..core import config, crypto
from ..db.database import get_session
from ..db.models import CookieFile
from ..insta import client as ig
from ..insta.cookies import cookie_expiries, parse_cookies_txt, read_cookie_file
from ..jobs.errors import summarise_error, write_failure_detail

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/cookies", response_model=list[CookieFile])
def list_cookies(session: Session = Depends(get_session)) -> list[CookieFile]:
    return session.exec(select(CookieFile).order_by(CookieFile.uploaded_at)).all()


@router.post("/cookies", status_code=201, response_model=CookieFile)
async def upload_cookie(file: UploadFile, session: Session = Depends(get_session)) -> CookieFile:
    raw = await file.read()
    if len(raw) > 1024 * 1024:
        raise HTTPException(status_code=400, detail="Cookie file is too large.")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="Not a text file — export cookies in Netscape cookies.txt format.")
    jar = parse_cookies_txt(raw)
    if "sessionid" not in jar:
        raise HTTPException(
            status_code=400,
            detail="No Instagram sessionid found — export cookies.txt while logged in to instagram.com.",
        )

    filename = f"cookies_{secrets.token_hex(6)}.txt"
    path = config.COOKIES_DIR / filename
    path.write_bytes(crypto.encrypt(raw))
    try:
        path.chmod(0o600)
    except OSError:
        pass

    row = CookieFile(
        filename=filename,
        original_name=file.filename or filename,
        encrypted=crypto.encryption_enabled(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


class CookiePatch(BaseModel):
    enabled: bool | None = None
    original_name: str | None = None


@router.patch("/cookies/{cookie_id}", response_model=CookieFile)
def patch_cookie(cookie_id: int, payload: CookiePatch, session: Session = Depends(get_session)) -> CookieFile:
    row = session.get(CookieFile, cookie_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Cookie not found")
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if payload.original_name:
        row.original_name = payload.original_name.strip()[:100]
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@router.delete("/cookies/{cookie_id}")
def delete_cookie(cookie_id: int, session: Session = Depends(get_session)) -> dict:
    row = session.get(CookieFile, cookie_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Cookie not found")
    (config.COOKIES_DIR / row.filename).unlink(missing_ok=True)
    session.delete(row)
    session.commit()
    return {"ok": True}


class CookieCheck(BaseModel):
    status: str  # ok | invalid | rate_limited | error
    summary: str  # one friendly line for the UI
    account: str | None = None
    notes: list[str] = []  # what the file itself shows (no secrets)
    cookie: CookieFile


@router.post("/cookies/{cookie_id}/check", response_model=CookieCheck)
def check_cookie(cookie_id: int, session: Session = Depends(get_session)) -> CookieCheck:
    """Is this cookie still a logged-in Instagram session? Reads the file,
    then makes one lightweight request as that session."""
    row = session.get(CookieFile, cookie_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Cookie not found")

    def finish(status: str, summary: str, account: str | None = None,
               notes: list[str] | None = None) -> CookieCheck:
        row.status = {"ok": "ok", "invalid": "invalid", "rate_limited": "rate_limited"}.get(
            status, row.status
        )
        row.last_error = None if status == "ok" else summary
        session.add(row)
        session.commit()
        session.refresh(row)
        return CookieCheck(status=status, summary=summary, account=account,
                           notes=notes or [], cookie=row)

    try:
        raw = read_cookie_file(row)
    except crypto.DecryptionError as exc:
        log.error("Cookie check: cannot decrypt %s: %s", row.original_name, exc)
        return finish("invalid", f"{exc} Re-upload the cookie file.")
    except OSError as exc:
        log.error("Cookie check: cannot read %s: %s", row.original_name, exc)
        return finish("error", "The cookie file is missing on disk — re-upload it. "
                               "See the log file for full details.")

    jar = parse_cookies_txt(raw)
    expiries = cookie_expiries(raw)
    notes: list[str] = []
    now = int(time.time())
    for name in ("sessionid", "ds_user_id", "csrftoken"):
        if name not in jar:
            notes.append(f"{name}: missing")
        elif expiries.get(name, 0) == 0:
            notes.append(f"{name}: present (no expiry date)")
        elif expiries[name] < now:
            notes.append(f"{name}: EXPIRED {time.strftime('%Y-%m-%d', time.gmtime(expiries[name]))}")
        else:
            notes.append(f"{name}: present, expires "
                         f"{time.strftime('%Y-%m-%d', time.gmtime(expiries[name]))}")

    if "sessionid" not in jar:
        return finish("invalid", "No sessionid in this file — export cookies.txt while "
                                 "logged in to instagram.com.", notes=notes)
    if expiries.get("sessionid", 0) and expiries["sessionid"] < now:
        return finish("invalid", "The session in this file has expired — log in again "
                                 "and export a fresh cookies.txt.", notes=notes)
    if "ds_user_id" not in jar:
        return finish("error", "This export has no ds_user_id cookie, so the account "
                               "can't be checked. Export all instagram.com cookies.",
                      notes=notes)

    http = ig.build_http_client(jar)
    try:
        account = ig.session_username(http, jar["ds_user_id"])
    except Exception as exc:  # every outcome is reported to the user
        write_failure_detail(
            log, job_id=0, context=f"cookie check '{row.original_name}'", exc=exc
        )
        if isinstance(exc, ig.RateLimited):
            return finish("rate_limited", "Instagram is rate-limiting this session right "
                          "now — the cookie may still be fine. Try again in a while. "
                          "See the log file for full details.", notes=notes)
        if isinstance(exc, ig.LoginRequired):
            return finish("invalid", "Instagram rejected this session — it was logged out "
                          "or revoked. Log in again and export a fresh cookies.txt. "
                          "See the log file for full details.", notes=notes)
        return finish("error", summarise_error(exc), notes=notes)
    finally:
        http.close()
    return finish("ok", f"Logged in as @{account}.", account=account, notes=notes)
