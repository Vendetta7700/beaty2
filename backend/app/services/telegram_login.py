
"""Atomic Telegram Mini App authentication and session creation."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import telegram_identities
from app.services.telegram_auth import (
    TelegramAuthError,
    validate_init_data,
)
from app.services.telegram_replays import (
    TelegramReplayError,
    register_initdata_replay,
)
from app.services.sessions import (
    CLIENT_ABSOLUTE_TIMEOUT,
    CLIENT_IDLE_TIMEOUT,
    CreatedSession,
    create_session_in_transaction,
)


class TelegramLoginError(ValueError):
    """Telegram login failed."""


@dataclass(frozen=True)
class TelegramLoginResult:
    telegram_identity_id: int
    telegram_user_id: int
    session: CreatedSession


def _extract_telegram_user_id(user_json: str) -> int:
    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    try:
        user = json.loads(
            user_json,
            object_pairs_hook=reject_duplicate_keys,
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TelegramLoginError("Invalid Telegram user data") from exc

    if not isinstance(user, dict):
        raise TelegramLoginError("Invalid Telegram user data")

    user_id = user.get("id")

    if (
        not isinstance(user_id, int)
        or isinstance(user_id, bool)
        or not 1 <= user_id <= 9223372036854775807
    ):
        raise TelegramLoginError("Invalid Telegram user ID")

    return user_id


def authenticate_telegram_user(
    db: Session,
    init_data: str,
    bot_token: str,
    fingerprint_keys: dict[int, bytes],
    *,
    now: datetime | None = None,
) -> TelegramLoginResult:
    """Authenticate Telegram user and create a session atomically."""

    now = now or datetime.now(timezone.utc)

    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise TelegramLoginError("Timezone-aware timestamp required")

    try:
        validated = validate_init_data(
            init_data,
            bot_token,
            now=int(now.timestamp()),
        )
    except TelegramAuthError as exc:
        raise TelegramLoginError("Telegram authentication failed") from exc

    user_json = validated.fields.get("user")
    if not user_json:
        raise TelegramLoginError("Telegram user data is missing")

    telegram_user_id = _extract_telegram_user_id(user_json)

    with db.begin():
        try:
            register_initdata_replay(
                db,
                validated.replay_material,
                validated.auth_date,
                fingerprint_keys,
                now=now,
            )
        except TelegramReplayError as exc:
            raise TelegramLoginError(
                "Telegram initData has already been used or is invalid"
            ) from exc

        identity_id = db.execute(
            pg_insert(telegram_identities)
            .values(telegram_user_id=telegram_user_id)
            .on_conflict_do_nothing(
                index_elements=[telegram_identities.c.telegram_user_id]
            )
            .returning(telegram_identities.c.id)
        ).scalar_one_or_none()

        if identity_id is None:
            identity_id = db.execute(
                select(telegram_identities.c.id).where(
                    telegram_identities.c.telegram_user_id
                    == telegram_user_id
                )
            ).scalar_one()

        created_session = create_session_in_transaction(
            db,
            identity_id,
            idle_timeout=CLIENT_IDLE_TIMEOUT,
            absolute_timeout=CLIENT_ABSOLUTE_TIMEOUT,
            now=now,
        )

    return TelegramLoginResult(
        telegram_identity_id=identity_id,
        telegram_user_id=telegram_user_id,
        session=created_session,
    )
