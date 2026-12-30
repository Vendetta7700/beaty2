
"""Session-bound synchronizer CSRF tokens."""

import hashlib
import secrets
from datetime import datetime, timezone

from sqlalchemy import delete, insert, select

from app.models import csrf_tokens, sessions


MAX_CSRF_TOKENS_PER_SESSION = 10


class CsrfError(ValueError):
    """CSRF token validation or issuance failed."""


def _hash_token(token: str) -> bytes:
    if not isinstance(token, str) or not token or len(token) > 512:
        raise CsrfError("Invalid CSRF token")

    try:
        raw = token.encode("ascii")
    except UnicodeEncodeError as exc:
        raise CsrfError("Invalid CSRF token") from exc

    return hashlib.sha256(raw).digest()


def issue_csrf_token(db, session_id: int) -> str:
    """Issue a token and retain only the newest ten for this session."""

    if not isinstance(session_id, int) or isinstance(session_id, bool):
        raise CsrfError("Invalid session")

    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)

    with db.begin():
        session_row = db.execute(
            select(sessions.c.id)
            .where(
                sessions.c.id == session_id,
                sessions.c.revoked_at.is_(None),
            )
            .with_for_update()
        ).scalar_one_or_none()

        if session_row is None:
            raise CsrfError("Invalid session")

        db.execute(
            insert(csrf_tokens).values(
                session_id=session_id,
                token_hash=token_hash,
            )
        )

        old_token_ids = (
            select(csrf_tokens.c.id)
            .where(csrf_tokens.c.session_id == session_id)
            .order_by(
                csrf_tokens.c.created_at.desc(),
                csrf_tokens.c.id.desc(),
            )
            .offset(MAX_CSRF_TOKENS_PER_SESSION)
        )

        db.execute(
            delete(csrf_tokens).where(
                csrf_tokens.c.session_id == session_id,
                csrf_tokens.c.id.in_(old_token_ids),
            )
        )

    return token


def validate_csrf_token(
    db,
    session_id: int,
    token: str,
) -> bool:
    """Check that the token belongs to the specified session."""

    token_hash = _hash_token(token)

    with db.begin():
        result = db.execute(
            select(csrf_tokens.c.id)
            .join(
                sessions,
                sessions.c.id == csrf_tokens.c.session_id,
            )
            .where(
                csrf_tokens.c.session_id == session_id,
                csrf_tokens.c.token_hash == token_hash,
                sessions.c.revoked_at.is_(None),
            )
        ).scalar_one_or_none()

    return result is not None
