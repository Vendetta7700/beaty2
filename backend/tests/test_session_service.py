
"""Integration tests for the user session service."""

import hashlib
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, insert, select
from sqlalchemy.orm import Session

from app.models import sessions, telegram_identities
from app.services.sessions import (
    ADMIN_ABSOLUTE_TIMEOUT,
    ADMIN_IDLE_TIMEOUT,
    CLIENT_ABSOLUTE_TIMEOUT,
    CLIENT_IDLE_TIMEOUT,
    SessionError,
    create_session,
    revoke_all_sessions,
    revoke_session,
    validate_session,
)


@pytest.fixture
def database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL test database")
    return url


@pytest.fixture
def engine(database_url):
    engine = create_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def identity_id(engine):
    telegram_user_id = 1 + uuid4().int % ((2**62) - 1)

    with engine.begin() as connection:
        identity_id = connection.execute(
            insert(telegram_identities)
            .values(telegram_user_id=telegram_user_id)
            .returning(telegram_identities.c.id)
        ).scalar_one()

    yield identity_id

    with engine.begin() as connection:
        connection.execute(
            delete(telegram_identities).where(
                telegram_identities.c.id == identity_id
            )
        )


@pytest.fixture
def db(engine):
    with Session(engine) as session:
        yield session


@pytest.fixture
def now():
    return datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def test_create_session_returns_secure_token(db, identity_id, now):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    assert created.session_id > 0
    assert isinstance(created.token, str)
    assert len(created.token) >= 43
    assert created.created_at == now
    assert created.idle_expires_at == now + CLIENT_IDLE_TIMEOUT
    assert created.absolute_expires_at == now + CLIENT_ABSOLUTE_TIMEOUT

    with db.begin():
        stored = db.execute(
            select(sessions).where(
                sessions.c.id == created.session_id
            )
        ).mappings().one()

    assert stored["token_hash"] == hashlib.sha256(
        created.token.encode("ascii")
    ).digest()
    assert stored["token_hash"] != created.token.encode("ascii")


def test_create_session_rejects_unknown_identity(db, now):
    with pytest.raises(SessionError):
        create_session(
            db,
            999999999,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now,
        )


def test_client_and_admin_timeouts_are_configured():
    assert CLIENT_IDLE_TIMEOUT == timedelta(minutes=30)
    assert CLIENT_ABSOLUTE_TIMEOUT == timedelta(hours=12)
    assert ADMIN_IDLE_TIMEOUT == timedelta(minutes=15)
    assert ADMIN_ABSOLUTE_TIMEOUT == timedelta(hours=8)


def test_validate_session_returns_session_info(db, identity_id, now):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    info = validate_session(db, created.token, now=now)

    assert info.session_id == created.session_id
    assert info.telegram_identity_id == identity_id
    assert info.created_at == now
    assert info.last_activity_at == now
    assert info.idle_expires_at == now + CLIENT_IDLE_TIMEOUT


def test_validate_session_refreshes_idle_timeout(db, identity_id, now):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    later = now + timedelta(minutes=5)
    info = validate_session(db, created.token, now=later)

    assert info.last_activity_at == later
    assert info.idle_expires_at == later + CLIENT_IDLE_TIMEOUT
    assert info.absolute_expires_at == created.absolute_expires_at


def test_validate_session_does_not_refresh_too_frequently(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    later = now + timedelta(seconds=30)
    info = validate_session(db, created.token, now=later)

    assert info.last_activity_at == now
    assert info.idle_expires_at == created.idle_expires_at


def test_validate_session_rejects_unknown_token(db, now):
    with pytest.raises(SessionError):
        validate_session(db, "unknown-token", now=now)


def test_validate_session_rejects_idle_expired_session(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    expired_at = now + CLIENT_IDLE_TIMEOUT

    with pytest.raises(SessionError):
        validate_session(db, created.token, now=expired_at)


def test_validate_session_rejects_absolute_expiration(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    # Simulate regular activity without allowing the session
    # to exceed its absolute lifetime.
    current = now
    while current + timedelta(minutes=25) < created.absolute_expires_at:
        current += timedelta(minutes=25)
        validate_session(db, created.token, now=current)

    with pytest.raises(SessionError):
        validate_session(
            db,
            created.token,
            now=created.absolute_expires_at,
        )


def test_revoke_session_invalidates_token(db, identity_id, now):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    revoked = revoke_session(
        db,
        created.session_id,
        identity_id,
        now=now + timedelta(minutes=1),
    )

    assert revoked is True

    with pytest.raises(SessionError):
        validate_session(
            db,
            created.token,
            now=now + timedelta(minutes=2),
        )


def test_revoke_session_rejects_wrong_identity(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    assert revoke_session(
        db,
        created.session_id,
        identity_id + 999999,
        now=now + timedelta(minutes=1),
    ) is False

    validate_session(
        db,
        created.token,
        now=now + timedelta(minutes=2),
    )


def test_revoke_session_is_idempotent(db, identity_id, now):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    assert revoke_session(
        db, created.session_id, identity_id, now=now
    ) is True

    assert revoke_session(
        db,
        created.session_id,
        identity_id,
        now=now + timedelta(minutes=1),
    ) is False


def test_revoke_all_sessions(db, identity_id, now):
    created_sessions = [
        create_session(
            db,
            identity_id,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now + timedelta(seconds=index),
        )
        for index in range(3)
    ]

    revoked_count = revoke_all_sessions(
        db,
        identity_id,
        now=now + timedelta(minutes=1),
    )

    assert revoked_count == 3

    for created in created_sessions:
        with pytest.raises(SessionError):
            validate_session(
                db,
                created.token,
                now=now + timedelta(minutes=2),
            )


def test_revoke_all_sessions_does_not_revoke_other_identity(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    revoked_count = revoke_all_sessions(
        db,
        identity_id + 999999,
        now=now + timedelta(minutes=1),
    )

    assert revoked_count == 0

    validate_session(
        db,
        created.token,
        now=now + timedelta(minutes=2),
    )
