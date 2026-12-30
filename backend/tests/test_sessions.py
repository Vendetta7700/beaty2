
"""PostgreSQL integration tests for user sessions."""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, insert, select
from sqlalchemy.exc import IntegrityError

from app.models import sessions, telegram_identities


@pytest.fixture
def db():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL test database")

    engine = create_engine(url)

    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()

    engine.dispose()


def create_identity(db):
    return db.execute(
        insert(telegram_identities)
        .values(
            telegram_user_id=1 + uuid4().int % ((2**62) - 1),
        )
        .returning(telegram_identities.c.id)
    ).scalar_one()


def session_values(identity_id, **overrides):
    created = datetime(2099, 1, 1, tzinfo=timezone.utc)

    values = {
        "telegram_identity_id": identity_id,
        "token_hash": uuid4().bytes + uuid4().bytes,
        "created_at": created,
        "last_activity_at": created,
        "idle_expires_at": created + timedelta(minutes=30),
        "absolute_expires_at": created + timedelta(hours=12),
    }
    values.update(overrides)
    return values


def test_session_can_be_created(db):
    identity_id = create_identity(db)

    row = db.execute(
        insert(sessions)
        .values(**session_values(identity_id))
        .returning(
            sessions.c.id,
            sessions.c.telegram_identity_id,
            sessions.c.token_hash,
        )
    ).one()

    assert row.id > 0
    assert row.telegram_identity_id == identity_id
    assert len(row.token_hash) == 32


def test_token_hash_must_be_32_bytes(db):
    identity_id = create_identity(db)

    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                insert(sessions).values(
                    **session_values(
                        identity_id,
                        token_hash=b"too-short",
                    )
                )
            )


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "idle_expires_at": datetime(
                2099, 1, 1, tzinfo=timezone.utc
            ),
        },
        {
            "absolute_expires_at": datetime(
                2099, 1, 1, tzinfo=timezone.utc
            ),
        },
        {
            "idle_expires_at": datetime(
                2099, 1, 1, 13, tzinfo=timezone.utc
            ),
        },
    ],
)
def test_invalid_session_expiration_is_rejected(db, overrides):
    identity_id = create_identity(db)

    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                insert(sessions).values(
                    **session_values(identity_id, **overrides)
                )
            )


def test_session_requires_existing_telegram_identity(db):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                insert(sessions).values(
                    **session_values(-1)
                )
            )


def test_token_hash_must_be_unique(db):
    identity_id = create_identity(db)
    token_hash = b"x" * 32

    db.execute(
        insert(sessions).values(
            **session_values(identity_id, token_hash=token_hash)
        )
    )

    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                insert(sessions).values(
                    **session_values(identity_id, token_hash=token_hash)
                )
            )


def test_deleting_identity_deletes_its_sessions(db):
    identity_id = create_identity(db)

    db.execute(
        insert(sessions).values(
            **session_values(identity_id)
        )
    )

    db.execute(
        delete(telegram_identities).where(
            telegram_identities.c.id == identity_id
        )
    )

    remaining = db.execute(
        select(func.count())
        .select_from(sessions)
        .where(sessions.c.telegram_identity_id == identity_id)
    ).scalar_one()

    assert remaining == 0
