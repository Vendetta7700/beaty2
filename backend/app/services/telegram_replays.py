
"""Atomic replay protection for Telegram Mini App initData."""

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Mapping

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import telegram_initdata_replays
from app.services.telegram_auth import MAX_AUTH_AGE_SECONDS


class TelegramReplayError(ValueError):
    """The Telegram initData has already been used or is invalid."""


class TelegramReplayConfigurationError(ValueError):
    """Replay protection keys are missing or invalid."""


def _validate_keys(keys: Mapping[int, bytes]) -> list[tuple[int, bytes]]:
    if not isinstance(keys, Mapping) or not keys:
        raise TelegramReplayConfigurationError(
            "At least one fingerprint key is required"
        )

    validated = []

    for version, key in keys.items():
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or not 1 <= version <= 32767
        ):
            raise TelegramReplayConfigurationError(
                "Invalid fingerprint key version"
            )

        if not isinstance(key, bytes) or len(key) < 32:
            raise TelegramReplayConfigurationError(
                "Fingerprint keys must contain at least 32 bytes"
            )

        validated.append((version, key))

    return sorted(validated)


def _validate_now(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise TelegramReplayError(
            "A timezone-aware timestamp is required"
        )


def calculate_fingerprints(
    replay_material: bytes,
    keys: Mapping[int, bytes],
) -> list[tuple[int, bytes]]:
    """Calculate an HMAC-SHA256 fingerprint for every active key version."""
    if not isinstance(replay_material, bytes) or not replay_material:
        raise TelegramReplayError("Invalid replay material")

    validated_keys = _validate_keys(keys)

    return [
        (
            version,
            hmac.new(key, replay_material, hashlib.sha256).digest(),
        )
        for version, key in validated_keys
    ]


def register_initdata_replay(
    db: Session,
    replay_material: bytes,
    auth_date: int,
    keys: Mapping[int, bytes],
    *,
    now: datetime | None = None,
) -> tuple[int, ...]:
    """Register initData fingerprints inside the caller's transaction.

    The caller MUST allow TelegramReplayError to escape the transaction
    so that any fingerprints inserted earlier in this operation roll back.

    No commit, rollback, or transaction creation is performed here.
    """
    if not db.in_transaction():
        raise TelegramReplayError(
            "An active database transaction is required"
        )

    now = now or datetime.now(timezone.utc)
    _validate_now(now)

    if (
        not isinstance(auth_date, int)
        or isinstance(auth_date, bool)
        or auth_date <= 0
    ):
        raise TelegramReplayError("Invalid Telegram auth_date")

    expires_at = datetime.fromtimestamp(
        auth_date + MAX_AUTH_AGE_SECONDS,
        tz=timezone.utc,
    )

    if expires_at <= now:
        raise TelegramReplayError("Telegram initData has expired")

    fingerprints = calculate_fingerprints(replay_material, keys)
    registered_versions: list[int] = []

    for version, fingerprint in fingerprints:
        statement = (
            insert(telegram_initdata_replays)
            .values(
                fingerprint=fingerprint,
                key_version=version,
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    telegram_initdata_replays.c.key_version,
                    telegram_initdata_replays.c.fingerprint,
                ]
            )
            .returning(telegram_initdata_replays.c.id)
        )

        inserted_id = db.execute(statement).scalar_one_or_none()

        if inserted_id is None:
            raise TelegramReplayError(
                "Telegram initData has already been used"
            )

        registered_versions.append(version)

    return tuple(registered_versions)
