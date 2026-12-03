"""Browser companion: the shared secret its userscript sends.

The token stops other websites from posting to Gramglean through your
browser (a custom header can't be sent cross-site without CORS approval).
It is not a login: anyone who can open the Gramglean UI can install the
script, the same trust boundary as the rest of the app.
"""
from __future__ import annotations

import secrets

from sqlmodel import Session

from ..db.models import Setting

_KEY = "companion_token"


def token(session: Session) -> str:
    row = session.get(Setting, _KEY)
    if row is None:
        row = Setting(key=_KEY, value=secrets.token_urlsafe(24))
        session.add(row)
        session.commit()
    return row.value


def check(session: Session, presented: str | None) -> bool:
    return bool(presented) and secrets.compare_digest(presented, token(session))
