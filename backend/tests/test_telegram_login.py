
"""PostgreSQL integration tests for atomic Telegram login."""

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, tuple_
from sqlalchemy.orm import Session

from app.models import (
    sessions,
    telegram_identities,
    telegram_initdata_replays,
)
from app.services.telegram_login import (
    TelegramLoginError,
    authenticate_telegram_user,
)
from app.services.telegram_replays import calculate_fingerprints


BOT_TOKEN = "123456789:test-token-for-tests-only"
KEYS = {1: b"a" * 32, 2: b"b" * 32}
NOW = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
AUTH_DATE = int(NOW.timestamp()) - 60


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
def now():
    return NOW


def unique_telegram_id():
    return 1 + uuid4().int % ((2**62) - 1)


def make_init_data(user_id, *, auth_date=AUTH_DATE, query_id=None):
    fields = {
        "auth_date": str(auth_date),
        "user": json.dumps(
            {
                "id": user_id,
                "first_name": "Test",
                "last_name": "User",
            },
            separators=(",", ":"),
        ),
        "query_id": query_id or str(uuid4()),
    }

    data_check_string = "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields)
    )

    secret_key = hmac.new(
        b"WebAppData",
        BOT_TOKEN.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    signature = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return urlencode({**fields, "hash": signature})


def count_identity(db, telegram_user_id):
    with db.begin():
        return db.execute(
            select(func.count())
            .select_from(telegram_identities)
            .where(
                telegram_identities.c.telegram_user_id == telegram_user_id
            )
        ).scalar_one()


def count_sessions(db, identity_id):
    with db.begin():
        return db.execute(
            select(func.count())
            .select_from(sessions)
            .where(
                sessions.c.telegram_identity_id == identity_id
            )
        ).scalar_one()


def count_replays(db, init_data):
    from app.services.telegram_auth import validate_init_data

    validated = validate_init_data(
        init_data,
        BOT_TOKEN,
        now=int(NOW.timestamp()),
    )
    fingerprints = calculate_fingerprints(
        validated.replay_material,
        KEYS,
    )

    with db.begin():
        return db.execute(
            select(func.count())
            .select_from(telegram_initdata_replays)
            .where(
                tuple_(
                    telegram_initdata_replays.c.key_version,
                    telegram_initdata_replays.c.fingerprint,
                ).in_(fingerprints)
            )
        ).scalar_one()


def test_successful_login_creates_identity_and_session(db, now):
    user_id = unique_telegram_id()
    init_data = make_init_data(user_id)

    result = authenticate_telegram_user(
        db,
        init_data,
        BOT_TOKEN,
        KEYS,
        now=now,
    )

    assert result.telegram_user_id == user_id
    assert result.telegram_identity_id > 0
    assert result.session.session_id > 0
    assert len(result.session.token) >= 40

    assert count_identity(db, user_id) == 1
    assert count_sessions(db, result.telegram_identity_id) == 1
    assert count_replays(db, init_data) == 2


def test_repeated_initdata_is_rejected(db, now):
    user_id = unique_telegram_id()
    init_data = make_init_data(user_id)

    first = authenticate_telegram_user(
        db, init_data, BOT_TOKEN, KEYS, now=now
    )

    with pytest.raises(TelegramLoginError):
        authenticate_telegram_user(
            db, init_data, BOT_TOKEN, KEYS, now=now
        )

    assert count_identity(db, user_id) == 1
    assert count_sessions(db, first.telegram_identity_id) == 1
    assert count_replays(db, init_data) == 2


def test_new_initdata_reuses_existing_identity(db, now):
    user_id = unique_telegram_id()

    first_data = make_init_data(user_id)
    second_data = make_init_data(user_id)

    first = authenticate_telegram_user(
        db, first_data, BOT_TOKEN, KEYS, now=now
    )
    second = authenticate_telegram_user(
        db, second_data, BOT_TOKEN, KEYS, now=now
    )

    assert first.telegram_identity_id == second.telegram_identity_id
    assert first.session.session_id != second.session.session_id

    assert count_identity(db, user_id) == 1
    assert count_sessions(db, first.telegram_identity_id) == 2


def test_session_failure_rolls_back_identity_and_replay(
    db, now, monkeypatch
):
    import app.services.telegram_login as login_service

    user_id = unique_telegram_id()
    init_data = make_init_data(user_id)

    def fail_session_creation(*args, **kwargs):
        raise RuntimeError("Simulated session creation failure")

    monkeypatch.setattr(
        login_service,
        "create_session_in_transaction",
        fail_session_creation,
    )

    with pytest.raises(RuntimeError, match="Simulated"):
        authenticate_telegram_user(
            db,
            init_data,
            BOT_TOKEN,
            KEYS,
            now=now,
        )

    assert count_identity(db, user_id) == 0
    assert count_replays(db, init_data) == 0


@pytest.mark.parametrize(
    "user_json",
    [
        "{}",
        '{"id": true}',
        '{"id": 0}',
        '{"id": -1}',
        '{"id": 1.5}',
        '{"id": "123"}',
        '{"id": 1, "id": 2}',
        "null",
        "[]",
    ],
)
def test_invalid_telegram_user_data_is_rejected(db, now, user_json):
    user_id = unique_telegram_id()

    fields = {
        "auth_date": str(AUTH_DATE),
        "user": user_json,
        "query_id": str(uuid4()),
    }

    data_check_string = "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields)
    )

    secret_key = hmac.new(
        b"WebAppData",
        BOT_TOKEN.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    signature = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    init_data = urlencode({**fields, "hash": signature})

    with pytest.raises(TelegramLoginError):
        authenticate_telegram_user(
            db,
            init_data,
            BOT_TOKEN,
            KEYS,
            now=now,
        )

    assert count_identity(db, user_id) == 0
