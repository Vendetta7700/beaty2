
"""PostgreSQL integration tests for Telegram initData replay protection."""

import os
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select, tuple_
from sqlalchemy.orm import Session

from app.models import telegram_initdata_replays
from app.services.telegram_replays import (
    TelegramReplayError,
    calculate_fingerprints,
    register_initdata_replay,
)


KEY_V1 = b"a" * 32
KEY_V2 = b"b" * 32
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


def count_replays(db, material, keys):
    fingerprints = calculate_fingerprints(material, keys)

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


def test_fingerprint_is_hmac_sha256():
    result = calculate_fingerprints(
        b"telegram-initdata-test",
        {1: KEY_V1},
    )

    assert len(result) == 1
    assert result[0][0] == 1
    assert len(result[0][1]) == 32


def test_initdata_is_registered_once(db):
    with db.begin():
        versions = register_initdata_replay(
            db,
            b"unique-initdata-1",
            AUTH_DATE,
            {1: KEY_V1},
            now=NOW,
        )

    assert versions == (1,)
    assert count_replays(db, b"unique-initdata-1", {1: KEY_V1}) == 1


def test_repeated_initdata_is_rejected(db):
    material = b"same-initdata"

    with db.begin():
        register_initdata_replay(
            db,
            material,
            AUTH_DATE,
            {1: KEY_V1},
            now=NOW,
        )

    with pytest.raises(TelegramReplayError, match="already been used"):
        with db.begin():
            register_initdata_replay(
                db,
                material,
                AUTH_DATE,
                {1: KEY_V1},
                now=NOW,
            )

    assert count_replays(db, material, {1: KEY_V1}) == 1


def test_old_key_detects_replay_after_rotation(db):
    material = b"rotation-initdata"

    with db.begin():
        register_initdata_replay(
            db,
            material,
            AUTH_DATE,
            {1: KEY_V1},
            now=NOW,
        )

    with pytest.raises(TelegramReplayError, match="already been used"):
        with db.begin():
            register_initdata_replay(
                db,
                material,
                AUTH_DATE,
                {
                    1: KEY_V1,
                    2: KEY_V2,
                },
                now=NOW,
            )

    assert count_replays(db, material, {1: KEY_V1, 2: KEY_V2}) == 1


def test_partial_fingerprint_registration_rolls_back(db):
    material = b"partial-registration"

    # First register the material under version 2.
    with db.begin():
        register_initdata_replay(
            db,
            material,
            AUTH_DATE,
            {2: KEY_V2},
            now=NOW,
        )

    # Version 1 would be inserted first, but version 2 conflicts.
    # The outer transaction must roll back the version 1 insertion.
    with pytest.raises(TelegramReplayError, match="already been used"):
        with db.begin():
            register_initdata_replay(
                db,
                material,
                AUTH_DATE,
                {
                    1: KEY_V1,
                    2: KEY_V2,
                },
                now=NOW,
            )

    assert count_replays(db, material, {1: KEY_V1, 2: KEY_V2}) == 1
