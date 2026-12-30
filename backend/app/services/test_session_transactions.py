
"""Tests for transaction composition of session creation."""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, insert, select
from sqlalchemy.orm import Session

from app.models import sessions, telegram_identities
from app.services.sessions import (
    CLIENT_ABSOLUTE_TIMEOUT,
    CLIENT_IDLE_TIMEOUT,
    SessionError,
    create_session,
    create_session_in_transaction,
)


@pytest.fixture
def engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL test database")

    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    with Session(engine) as session:
        yield session


@pytest.fixture
def identity_id(db):
    with db.begin():
        identity_id = db.execute(
            insert(telegram_identities)
            .values(
                telegram_user_id=1 + uuid4().int % ((2**62) - 1)
            )
            .returning(telegram_identities.c.id)
        ).scalar_one()

    yield identity_id

    with db.begin():
        db.execute(
            delete(telegram_identities).where(
                telegram_identities.c.id == identity_id
            )
        )


@pytest.fixture
def now():
    return datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def count_sessions(db, identity_id):
    with db.begin():
        return db.execute(
            select(func.count())
            .select_from(sessions)
            .where(
                sessions.c.telegram_identity_id == identity_id
            )
        ).scalar_one()


def test_create_session_in_transaction_requires_active_transaction(
    db, identity_id, now
):
    with pytest.raises(SessionError):
        create_session_in_transaction(
            db,
            identity_id,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now,
        )


def test_create_session_in_transaction_does_not_commit(
    db, identity_id, now
):
    with pytest.raises(RuntimeError):
        with db.begin():
            create_session_in_transaction(
                db,
                identity_id,
                idle_timeout=CLIENT_IDLE_TIMEOUT,
                absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
                now=now,
            )
            raise RuntimeError("Simulated authentication failure")

    assert count_sessions(db, identity_id) == 0


def test_create_session_in_transaction_commits_with_outer_transaction(
    db, identity_id, now
):
    with db.begin():
        created = create_session_in_transaction(
            db,
            identity_id,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now,
        )

        assert created.session_id > 0
        assert db.in_transaction()

    assert count_sessions(db, identity_id) == 1


def test_create_session_wrapper_still_commits_independently(
    db, identity_id, now
):
    created = create_session(
        db,
        identity_id,
        idle_timeout=CLIENT_IDLE_TIMEOUT,
        absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
        now=now,
    )

    assert created.session_id > 0
    assert count_sessions(db, identity_id) == 1


def test_transactional_creation_rejects_unknown_identity(db, now):
    with pytest.raises(SessionError):
        with db.begin():
            create_session_in_transaction(
                db,
                999999999,
                idle_timeout=CLIENT_IDLE_TIMEOUT,
                absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
                now=now,
            )
