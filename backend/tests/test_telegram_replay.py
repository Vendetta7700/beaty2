
from datetime import datetime, timedelta, timezone
import os

import pytest
from sqlalchemy import create_engine

from app.models import telegram_initdata_replays
from app.services.telegram_replay import (
    InitDataReplayError,
    FingerprintConfigurationError,
    build_fingerprints,
    consume_initdata_replay,
)


NOW = datetime.now(timezone.utc)
KEYS = {
    1: b"a" * 32,
    2: b"b" * 32,
}


def test_fingerprints_are_32_bytes():
    result = build_fingerprints(b"test-data", KEYS)

    assert len(result) == 2
    assert all(len(item["fingerprint"]) == 32 for item in result)


def test_invalid_short_key_is_rejected():
    with pytest.raises(FingerprintConfigurationError):
        build_fingerprints(b"test-data", {1: b"short"})


def test_invalid_key_version_is_rejected():
    with pytest.raises(FingerprintConfigurationError):
        build_fingerprints(b"test-data", {0: b"a" * 32})


@pytest.fixture
def replay_engine():
    url = os.getenv("TEST_DATABASE_URL")

    if not url:
        pytest.skip("PostgreSQL test database is not configured")

    engine = create_engine(url)

    with engine.begin() as connection:
        telegram_initdata_replays.create(
            connection,
            checkfirst=True,
        )
        connection.execute(telegram_initdata_replays.delete())

    yield engine

    with engine.begin() as connection:
        telegram_initdata_replays.drop(
            connection,
            checkfirst=True,
        )

    engine.dispose()


def test_first_initdata_use_is_accepted(replay_engine):
    with replay_engine.begin() as connection:
        consume_initdata_replay(
            connection,
            b"unique-request",
            KEYS,
            NOW + timedelta(minutes=5),
            now=NOW,
        )


def test_repeated_initdata_is_rejected(replay_engine):
    with replay_engine.begin() as connection:
        consume_initdata_replay(
            connection,
            b"same-request",
            KEYS,
            NOW + timedelta(minutes=5),
            now=NOW,
        )

    with pytest.raises(InitDataReplayError):
        with replay_engine.begin() as connection:
            consume_initdata_replay(
                connection,
                b"same-request",
                KEYS,
                NOW + timedelta(minutes=5),
                now=NOW,
            )


def test_key_rotation_overlap_detects_old_request(replay_engine):
    with replay_engine.begin() as connection:
        consume_initdata_replay(
            connection,
            b"rotation-request",
            KEYS,
            NOW + timedelta(minutes=5),
            now=NOW,
        )

    with pytest.raises(InitDataReplayError):
        with replay_engine.begin() as connection:
            consume_initdata_replay(
                connection,
                b"rotation-request",
                {2: KEYS[2]},
                NOW + timedelta(minutes=5),
                now=NOW,
            )


def test_expired_fingerprint_is_removed(replay_engine):
    with replay_engine.begin() as connection:
        consume_initdata_replay(
            connection,
            b"expired-request",
            {1: KEYS[1]},
            NOW - timedelta(seconds=1),
            now=NOW - timedelta(minutes=10),
        )

    with replay_engine.begin() as connection:
        consume_initdata_replay(
            connection,
            b"expired-request",
            {1: KEYS[1]},
            NOW + timedelta(minutes=5),
            now=NOW,
        )
