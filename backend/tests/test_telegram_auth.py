
import hashlib
import hmac
from urllib.parse import urlencode

import pytest

from app.services.telegram_auth import (
    TelegramAuthError,
    validate_init_data,
)


BOT_TOKEN = "123456:TEST_TOKEN"
NOW = 1_800_000_000


def make_init_data(auth_date=NOW, **extra):
    fields = {
        "auth_date": str(auth_date),
        "query_id": "test-query",
        **extra,
    }

    data_check_string = "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields)
    )

    secret_key = hmac.new(
        b"WebAppData",
        BOT_TOKEN.encode(),
        hashlib.sha256,
    ).digest()

    signature = hmac.new(
        secret_key,
        data_check_string.encode(),
        hashlib.sha256,
    ).hexdigest()

    return urlencode({**fields, "hash": signature})


def test_valid_init_data_is_accepted():
    result = validate_init_data(
        make_init_data(),
        BOT_TOKEN,
        now=NOW,
    )

    assert result.auth_date == NOW
    assert result.fields["query_id"] == "test-query"


def test_expired_init_data_is_rejected():
    with pytest.raises(TelegramAuthError, match="expired"):
        validate_init_data(
            make_init_data(auth_date=NOW - 301),
            BOT_TOKEN,
            now=NOW,
        )


def test_future_timestamp_is_rejected():
    with pytest.raises(TelegramAuthError, match="future"):
        validate_init_data(
            make_init_data(auth_date=NOW + 31),
            BOT_TOKEN,
            now=NOW,
        )


def test_small_future_skew_is_allowed():
    result = validate_init_data(
        make_init_data(auth_date=NOW + 30),
        BOT_TOKEN,
        now=NOW,
    )

    assert result.auth_date == NOW + 30


def test_invalid_signature_is_rejected():
    data = make_init_data().replace(
        "test-query", "modified-query"
    )

    with pytest.raises(TelegramAuthError, match="signature"):
        validate_init_data(data, BOT_TOKEN, now=NOW)


def test_duplicate_parameters_are_rejected():
    data = make_init_data() + "&auth_date=1800000000"

    with pytest.raises(TelegramAuthError, match="Duplicate"):
        validate_init_data(data, BOT_TOKEN, now=NOW)


def test_missing_hash_is_rejected():
    with pytest.raises(TelegramAuthError, match="hash"):
        validate_init_data(
            "auth_date=1800000000",
            BOT_TOKEN,
            now=NOW,
        )


def test_missing_bot_token_is_rejected():
    with pytest.raises(TelegramAuthError, match="token"):
        validate_init_data(make_init_data(), "", now=NOW)
