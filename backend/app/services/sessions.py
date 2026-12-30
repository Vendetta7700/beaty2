
"""Secure database-backed user session management."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from app.models import sessions, telegram_identities


ACTIVITY_UPDATE_INTERVAL = timedelta(minutes=1)

CLIENT_IDLE_TIMEOUT = timedelta(minutes=30)
CLIENT_ABSOLUTE_TIMEOUT = timedelta(hours=12)
ADMIN_IDLE_TIMEOUT = timedelta(minutes=15)
ADMIN_ABSOLUTE_TIMEOUT = timedelta(hours=8)


class SessionError(ValueError):
    """Session creation, validation, or revocation failed."""


@dataclass(frozen=True)
class CreatedSession:
    session_id: int
    token: str
    created_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime


@dataclass(frozen=True)
class SessionInfo:
    session_id: int
    telegram_identity_id: int
    created_at: datetime
    last_activity_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime


def _validate_now(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise SessionError("A timezone-aware timestamp is required")


def _token_hash(token: str) -> bytes:
    if not isinstance(token, str) or not token or len(token) > 512:
        raise SessionError("Invalid session token")

    try:
        token_bytes = token.encode("ascii")
    except UnicodeEncodeError as exc:
        raise SessionError("Invalid session token") from exc

    return hashlib.sha256(token_bytes).digest()


def _validate_timeouts(
    idle_timeout: timedelta,
    absolute_timeout: timedelta,
) -> None:
    if (
        not isinstance(idle_timeout, timedelta)
        or not isinstance(absolute_timeout, timedelta)
        or idle_timeout <= timedelta(0)
        or absolute_timeout <= timedelta(0)
        or idle_timeout > absolute_timeout
    ):
        raise SessionError("Invalid session expiration settings")


def _validate_identity_id(telegram_identity_id: int) -> None:
    if (
        not isinstance(telegram_identity_id, int)
        or isinstance(telegram_identity_id, bool)
        or telegram_identity_id <= 0
    ):
        raise SessionError("Invalid Telegram identity")


def create_session_in_transaction(
    db: Session,
    telegram_identity_id: int,
    *,
    idle_timeout: timedelta,
    absolute_timeout: timedelta,
    now: datetime | None = None,
) -> CreatedSession:
    """Create a session inside the caller's active transaction.

    This function never commits, rolls back, or opens a transaction.
    The caller is responsible for transaction completion.

    The raw token is returned exactly once. Only its SHA-256 hash
    is stored in PostgreSQL.
    """
    if not db.in_transaction():
        raise SessionError("An active database transaction is required")

    now = now or datetime.now(timezone.utc)
    _validate_now(now)
    _validate_timeouts(idle_timeout, absolute_timeout)
    _validate_identity_id(telegram_identity_id)

    token = secrets.token_urlsafe(32)
    token_hash = _token_hash(token)

    idle_expires_at = now + idle_timeout
    absolute_expires_at = now + absolute_timeout

    identity_exists = db.execute(
        select(telegram_identities.c.id).where(
            telegram_identities.c.id == telegram_identity_id
        )
    ).scalar_one_or_none()

    if identity_exists is None:
        raise SessionError("Telegram identity not found")

    session_id = db.execute(
        insert(sessions)
        .values(
            telegram_identity_id=telegram_identity_id,
            token_hash=token_hash,
            created_at=now,
            last_activity_at=now,
            idle_expires_at=idle_expires_at,
            absolute_expires_at=absolute_expires_at,
        )
        .returning(sessions.c.id)
    ).scalar_one()

    return CreatedSession(
        session_id=session_id,
        token=token,
        created_at=now,
        idle_expires_at=idle_expires_at,
        absolute_expires_at=absolute_expires_at,
    )


def create_session(
    db: Session,
    telegram_identity_id: int,
    *,
    idle_timeout: timedelta,
    absolute_timeout: timedelta,
    now: datetime | None = None,
) -> CreatedSession:
    """Create and commit a session using an independent transaction.

    The caller must provide a fresh SQLAlchemy Session without
    an active transaction.
    """
    with db.begin():
        created = create_session_in_transaction(
            db,
            telegram_identity_id,
            idle_timeout=idle_timeout,
            absolute_timeout=absolute_timeout,
            now=now,
        )

    return created


def validate_session(
    db: Session,
    token: str,
    *,
    now: datetime | None = None,
) -> SessionInfo:
    """Validate a token and atomically update its idle expiration.

    The row is locked until transaction completion. Revoked, unknown,
    idle-expired, and absolute-expired sessions are all rejected.
    """
    now = now or datetime.now(timezone.utc)
    _validate_now(now)
    token_hash = _token_hash(token)

    with db.begin():
        row = db.execute(
            select(sessions)
            .where(sessions.c.token_hash == token_hash)
            .with_for_update()
        ).mappings().one_or_none()

        if row is None:
            raise SessionError("Invalid or expired session")

        if row["revoked_at"] is not None:
            raise SessionError("Invalid or expired session")

        if (
            row["idle_expires_at"] <= now
            or row["absolute_expires_at"] <= now
        ):
            raise SessionError("Invalid or expired session")

        last_activity_at = row["last_activity_at"]
        idle_expires_at = row["idle_expires_at"]
        absolute_expires_at = row["absolute_expires_at"]

        if now - last_activity_at >= ACTIVITY_UPDATE_INTERVAL:
            idle_timeout = idle_expires_at - last_activity_at

            new_idle_expiration = min(
                now + idle_timeout,
                absolute_expires_at,
            )

            db.execute(
                update(sessions)
                .where(
                    sessions.c.id == row["id"],
                    sessions.c.revoked_at.is_(None),
                )
                .values(
                    last_activity_at=now,
                    idle_expires_at=new_idle_expiration,
                )
            )

            last_activity_at = now
            idle_expires_at = new_idle_expiration

        result = SessionInfo(
            session_id=row["id"],
            telegram_identity_id=row["telegram_identity_id"],
            created_at=row["created_at"],
            last_activity_at=last_activity_at,
            idle_expires_at=idle_expires_at,
            absolute_expires_at=absolute_expires_at,
        )

    return result


def revoke_session(
    db: Session,
    session_id: int,
    telegram_identity_id: int,
    *,
    now: datetime | None = None,
) -> bool:
    """Revoke one session belonging to the specified identity."""
    now = now or datetime.now(timezone.utc)
    _validate_now(now)

    if (
        not isinstance(session_id, int)
        or isinstance(session_id, bool)
        or session_id <= 0
        or not isinstance(telegram_identity_id, int)
        or isinstance(telegram_identity_id, bool)
        or telegram_identity_id <= 0
    ):
        raise SessionError("Invalid session or identity")

    with db.begin():
        result = db.execute(
            update(sessions)
            .where(
                sessions.c.id == session_id,
                sessions.c.telegram_identity_id == telegram_identity_id,
                sessions.c.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    return result.rowcount == 1


def revoke_all_sessions(
    db: Session,
    telegram_identity_id: int,
    *,
    now: datetime | None = None,
) -> int:
    """Revoke every active session belonging to one identity."""
    now = now or datetime.now(timezone.utc)
    _validate_now(now)
    _validate_identity_id(telegram_identity_id)

    with db.begin():
        result = db.execute(
            update(sessions)
            .where(
                sessions.c.telegram_identity_id == telegram_identity_id,
                sessions.c.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    return result.rowcount
