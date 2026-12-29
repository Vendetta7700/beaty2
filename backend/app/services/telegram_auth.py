
"""Telegram Mini App initData signature and freshness validation."""

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping
from urllib.parse import parse_qsl


MAX_AUTH_AGE_SECONDS = 300
MAX_FUTURE_SKEW_SECONDS = 30


class TelegramAuthError(ValueError):
    """Invalid or expired Telegram initData."""


@dataclass(frozen=True)
class ValidatedInitData:
    fields: Mapping[str, str]
    auth_date: int
    replay_material: bytes


def validate_init_data(
    init_data: str,
    bot_token: str,
    *,
    now: int | None = None,
) -> ValidatedInitData:
    if not isinstance(init_data, str) or not init_data:
        raise TelegramAuthError("initData is required")

    if not isinstance(bot_token, str) or not bot_token:
        raise TelegramAuthError("Bot token is not configured")

    try:
        pairs = parse_qsl(
            init_data,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=64,
        )
    except ValueError as exc:
        raise TelegramAuthError("Malformed initData") from exc

    fields: dict[str, str] = {}

    for key, value in pairs:
        if not key or key in fields:
            raise TelegramAuthError("Duplicate or empty parameter")
        fields[key] = value

    supplied_hash = fields.pop("hash", None)

    if supplied_hash is None or not re.fullmatch(
        r"[0-9a-f]{64}", supplied_hash
    ):
        raise TelegramAuthError("Invalid Telegram hash")

    auth_date_value = fields.get("auth_date")

    if auth_date_value is None or not re.fullmatch(
        r"[0-9]+", auth_date_value
    ):
        raise TelegramAuthError("Invalid auth_date")

    auth_date = int(auth_date_value)
    current_time = int(time.time()) if now is None else now

    if auth_date > current_time + MAX_FUTURE_SKEW_SECONDS:
        raise TelegramAuthError("initData timestamp is in the future")

    if current_time - auth_date > MAX_AUTH_AGE_SECONDS:
        raise TelegramAuthError("initData has expired")

    data_check_string = "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields)
    )

    secret_key = hmac.new(
        b"WebAppData",
        bot_token.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    expected_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, supplied_hash):
        raise TelegramAuthError("Invalid Telegram signature")

    replay_material = (
        data_check_string.encode("utf-8")
        + b"\n"
        + supplied_hash.encode("ascii")
    )

    return ValidatedInitData(
        fields=MappingProxyType(fields),
        auth_date=auth_date,
        replay_material=replay_material,
    )
