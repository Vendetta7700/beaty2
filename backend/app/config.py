
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str
    environment: str = "development"
    app_origin: str | None = None

    bot_token: SecretStr | None = None
    initdata_fingerprint_keys: SecretStr | None = None
    booking_fingerprint_key: SecretStr | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )

    def get_initdata_fingerprint_keys(self) -> dict[int, bytes]:
        """Parse versioned hexadecimal HMAC keys from environment."""
        if self.initdata_fingerprint_keys is None:
            raise ValueError("INITDATA_FINGERPRINT_KEYS is not configured")

        raw = self.initdata_fingerprint_keys.get_secret_value()
        result: dict[int, bytes] = {}

        for entry in raw.split(","):
            parts = entry.strip().split(":", 1)
            if len(parts) != 2:
                raise ValueError("Invalid fingerprint key format")

            version_text, key_text = parts

            try:
                version = int(version_text)
                key = bytes.fromhex(key_text)
            except ValueError as exc:
                raise ValueError("Invalid fingerprint key format") from exc

            if not 1 <= version <= 32767:
                raise ValueError("Fingerprint key version must be 1..32767")

            if len(key) < 32:
                raise ValueError("Fingerprint keys must contain at least 32 bytes")

            if version in result:
                raise ValueError("Duplicate fingerprint key version")

            result[version] = key

        if not result:
            raise ValueError("At least one fingerprint key is required")

        return result

def get_booking_fingerprint_key(self) -> bytes:
    if self.booking_fingerprint_key is None:
        raise ValueError(
            "BOOKING_FINGERPRINT_KEY is not configured"
        )

    try:
        key = bytes.fromhex(
            self.booking_fingerprint_key.get_secret_value()
        )
    except ValueError as exc:
        raise ValueError(
            "Invalid booking fingerprint key"
        ) from exc

    if len(key) < 32:
        raise ValueError(
            "Booking fingerprint key must contain at least 32 bytes"
        )

    return key

@lru_cache
def get_settings() -> Settings:
    return Settings()
