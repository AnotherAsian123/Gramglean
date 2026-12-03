"""Persistent username -> user id cache (see db.models.InstagramUser)."""
from __future__ import annotations

from typing import Optional

from ..db.database import session_scope
from ..db.models import InstagramUser, utcnow


def get(username: str) -> Optional[str]:
    with session_scope() as session:
        row = session.get(InstagramUser, username.lower())
        return row.user_id if row else None


def put(username: str, user_id: str) -> None:
    with session_scope() as session:
        row = session.get(InstagramUser, username.lower())
        if row is None:
            row = InstagramUser(username=username.lower(), user_id=user_id)
        else:
            row.user_id, row.resolved_at = user_id, utcnow()
        session.add(row)
