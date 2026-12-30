
"""Integration tests for session management services."""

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
def session_data():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to PostgreSQL")

    engine = create_engine(url)

    with engine.begin() as connection:
        identity_id = connection.execute(
            insert(telegram_identities)
            .values(telegram_user_id=uuid4().int % (2**62))
            .returning(telegram_identities.c.id)
        ).scalar_one()

    try:
        yield engine, identity_id
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(telegram_identities).where(
                    telegram_identities.c.id == identity_id
                )
            )
        engine.dispose()


def fixed_now():
    return datetime(2099, 1, 1, tzinfo=timezone.utc)


def create_test_session(engine, identity_id, now=None):
    with Session(engine) as db:
        return create_session(
            db,
            identity_id,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now or fixed_now(),
        )


def test_create_session_stores_only_token_hash(session_data):
    engine, identity_id = session_data
    now = fixed_now()

    created = create_test_session(engine, identity_id, now)

    assert isinstance(created.token, str)
    assert len(created.token) >= 43

    with Session(engine) as db:
        row = db.execute(
            select(sessions).where(
                sessions.c.id == created.session_id
            )
        ).mappings().one()

    import hashlib

    assert row["token_hash"] == hashlib.sha256(
        created.token.encode("ascii")
    ).digest()
    assert row["token_hash"].decode("latin1") != created.token


def test_client_and_admin_timeouts():
    assert CLIENT_IDLE_TIMEOUT == timedelta(minutes=30)
    assert CLIENT_ABSOLUTE_TIMEOUT == timedelta(hours=12)
    assert ADMIN_IDLE_TIMEOUT == timedelta(minutes=15)
    assert ADMIN_ABSOLUTE_TIMEOUT == timedelta(hours=8)


def test_session_validation_returns_identity(session_data):
    engine, identity_id = session_data
    created = create_test_session(engine, identity_id)

    with Session(engine) as db:
        info = validate_session(
            db,
            created.token,
            now=fixed_now() + timedelta(seconds=30),
        )

    assert info.session_id == created.session_id
    assert info.telegram_identity_id == identity_id


def test_activity_extends_idle_but_not_absolute_expiration(session_data):
    engine, identity_id = session_data
    now = fixed_now()
    created = create_test_session(engine, identity_id, now)

    later = now + timedelta(minutes=2)

    with Session(engine) as db:
        info = validate_session(db, created.token, now=later)

    assert info.last_activity_at == later
    assert info.idle_expires_at == later + CLIENT_IDLE_TIMEOUT
    assert info.absolute_expires_at == created.absolute_expires_at


def test_activity_is_not_updated_more_than_once_per_minute(session_data):
    engine, identity_id = session_data
    now = fixed_now()
    created = create_test_session(engine, identity_id, now)

    later = now + timedelta(seconds=30)

    with Session(engine) as db:
        info = validate_session(db, created.token, now=later)

    assert info.last_activity_at == now
    assert info.idle_expires_at == created.idle_expires_at


def test_idle_expiration_is_capped_by_absolute_expiration(session_data):
    engine, identity_id = session_data
    now = fixed_now()

    created = create_test_session(engine, identity_id, now)

    later = created.absolute_expires_at - timedelta(minutes=5)

    with Session(engine) as db:
        info = validate_session(db, created.token, now=later)

    assert info.idle_expires_at <= created.absolute_expires_at
    assert info.absolute_expires_at == created.absolute_expires_at


def test_unknown_token_is_rejected(session_data):
    engine, identity_id = session_data

    with Session(engine) as db:
        with pytest.raises(SessionError):
            validate_session(
                db,
                "unknown-token",
                now=fixed_now(),
            )


def test_expired_idle_session_is_rejected(session_data):
    engine, identity_id = session_data
    now = fixed_now()
    created = create_test_session(engine, identity_id, now)

    with Session(engine) as db:
        with pytest.raises(SessionError):
            validate_session(
                db,
                created.token,
                now=created.idle_expires_at,
            )


def test_expired_absolute_session_is_rejected(session_data):
    engine, identity_id = session_data
    now = fixed_now()
    created = create_test_session(engine, identity_id, now)

    with Session(engine) as db:
        with pytest.raises(SessionError):
            validate_session(
                db,
                created.token,
                now=created.absolute_expires_at,
            )


def test_revoked_session_is_rejected(session_data):
    engine, identity_id = session_data
    now = fixed_now()
    created = create_test_session(engine, identity_id, now)

    with Session(engine) as db:
        assert revoke_session(
            db,
            created.session_id,
            identity_id,
            now=now + timedelta(minutes=1),
        )

    with Session(engine) as db:
        with pytest.raises(SessionError):
            validate_session(
                db,
                created.token,
                now=now + timedelta(minutes=2),
            )


def test_session_can_only_be_revoked_by_its_identity(session_data):
    engine, identity_id = session_data
    created = create_test_session(engine, identity_id)

    with Session(engine) as db:
        assert not revoke_session(
            db,
            created.session_id,
            identity_id + 999999,
            now=fixed_now(),
        )

    with Session(engine) as db:
        validate_session(
            db,
            created.token,
            now=fixed_now(),
        )


def test_revoke_all_sessions(session_data):
    engine, identity_id = session_data
    now = fixed_now()

    first = create_test_session(engine, identity_id, now)
    second = create_test_session(engine, identity_id, now)

    with Session(engine) as db:
        count = revoke_all_sessions(
            db,
            identity_id,
            now=now + timedelta(minutes=1),
        )

    assert count == 2

    with Session(engine) as db:
        for token in (first.token, second.token):
            with pytest.raises(SessionError):
                validate_session(
                    db,
                    token,
                    now=now + timedelta(minutes=2),
                )


def test_revoke_all_is_idempotent(session_data):
    engine, identity_id = session_data
    now = fixed_now()

    create_test_session(engine, identity_id, now)

    with Session(engine) as db:
        first_count = revoke_all_sessions(
            db,
            identity_id,
            now=now + timedelta(minutes=1),
        )

    with Session(engine) as db:
        second_count = revoke_all_sessions(
            db,
            identity_id,
            now=now + timedelta(minutes=2),
        )

    assert first_count == 1
    assert second_count == 0


def test_invalid_timeouts_are_rejected(session_data):
    engine, identity_id = session_data

    with Session(engine) as db:
        with pytest.raises(SessionError):
            create_session(
                db,
                identity_id,
                idle_timeout=timedelta(hours=2),
                absolute_timeout=timedelta(hours=1),
                now=fixed_now(),
            )


def test_nonexistent_identity_is_rejected(session_data):
    engine, identity_id = session_data

    with Session(engine) as db:
        with pytest.raises(SessionError):
            create_session(
                db,
                identity_id + 999999,
                idle_timeout=CLIENT_IDLE_TIMEOUT,
                absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
                now=fixed_now(),
            )
