
"""Atomic PostgreSQL replay protection for Telegram initData."""

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Mapping

from sqlalchemy import delete
from sqlalchemy.engine import Connection
from sqlalchemy.dialects.postgresql import insert

from app.models import telegram_initdata_replays


class InitDataReplayError(ValueError):
    """The same signed Telegram initData was already consumed."""


class FingerprintConfigurationError(ValueError):
    """Invalid fingerprint key configuration."""


def build_fingerprints(
    replay_material: bytes,
    keys: Mapping[int, bytes],
) -> list[dict]:
    if not isinstance(replay_material, bytes) or not replay_material:
        raise FingerprintConfigurationError(
            "Replay material must be non-empty bytes"
        )

    if not keys:
        raise FingerprintConfigurationError(
            "At least one fingerprint key is required"
        )

    fingerprints = []

    for version, key in sorted(keys.items()):
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or version < 1
            or version > 32767
        ):
            raise FingerprintConfigurationError(
                "Invalid fingerprint key version"
            )

        if not isinstance(key, bytes) or len(key) < 32:
            raise FingerprintConfigurationError(
                "Fingerprint keys must contain at least 32 bytes"
            )

        digest = hmac.new(
            key,
            b"beauty-booking:initdata-replay:v1\x00"
            + replay_material,
            hashlib.sha256,
        ).digest()

        fingerprints.append({
            "key_version": version,
            "fingerprint": digest,
        })

    return fingerprints


def consume_initdata_replay(
    connection: Connection,
    replay_material: bytes,
    keys: Mapping[int, bytes],
    expires_at: datetime,
    *,
    now: datetime | None = None,
) -> None:
    """Consume initData inside the caller's active transaction.

    All active key versions are inserted atomically. If any fingerprint
    already exists, the savepoint rolls back every insertion made here.
    The caller must let InitDataReplayError propagate.
    """

    current_time = now or datetime.now(timezone.utc)

    if current_time.tzinfo is None or expires_at.tzinfo is None:
        raise FingerprintConfigurationError(
            "Timestamps must be timezone-aware"
        )

    if expires_at <= current_time:
        raise FingerprintConfigurationError(
            "Replay expiration must be in the future"
        )

    candidates = build_fingerprints(replay_material, keys)

    with connection.begin_nested():
        connection.execute(
            delete(telegram_initdata_replays).where(
                telegram_initdata_replays.c.expires_at <= current_time
            )
        )

        statement = (
            insert(telegram_initdata_replays)
            .values([
                {
                    **candidate,
                    "expires_at": expires_at,
                }
                for candidate in candidates
            ])
            .on_conflict_do_nothing(
                index_elements=[
                    telegram_initdata_replays.c.key_version,
                    telegram_initdata_replays.c.fingerprint,
                ]
            )
        )

        result = connection.execute(statement)

        if result.rowcount != len(candidates):
            raise InitDataReplayError(
                "Telegram initData has already been used"
            )
