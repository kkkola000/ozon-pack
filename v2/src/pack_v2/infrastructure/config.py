from pathlib import Path
from typing import Literal, Self

from cryptography.fernet import Fernet
from pydantic import Field, PrivateAttr, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from .crypto import load_keyring


class Settings(BaseSettings):
    # No automatic .env lookup: the legacy root .env must never be consumed.
    model_config = SettingsConfigDict(env_prefix="PACK_V2_", extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr
    secret_key: SecretStr
    encryption_key: SecretStr
    keyring_file: Path | None = None
    _keyring: dict[str, list[SecretStr]] = PrivateAttr(default_factory=dict)

    @property
    def keyring(self):
        return self._keyring

    environment: Literal["development", "test", "production"] = "development"
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]
    secure_cookies: bool = False
    session_hours: int = Field(default=12, ge=1, le=168)
    login_limit: int = Field(default=10, ge=1, le=100)
    login_window_seconds: int = Field(default=300, ge=10, le=3600)
    catalog_sync_minutes: int = Field(default=720, ge=0, le=1440)
    orders_sync_minutes: int = Field(default=2, ge=0, le=1440)
    returns_pickup_sync_minutes: int = Field(default=30, ge=0, le=1440)
    returns_sync_minutes: int = Field(default=10, ge=0, le=1440)
    orders_lookback_days: int = Field(default=30, ge=1, le=90)
    split_orders_on_pack: bool = True
    ozon_label_size: Literal["small", "big"] = "small"
    updates_enabled: bool = False
    updates_state_dir: Path = Path("/var/lib/ozon-pack-v2/update/requests")

    @model_validator(mode="before")
    @classmethod
    def upgrade_schedule(cls, values):
        # a91 wrote the old defaults into .env.v2, which is retained by the updater.
        # Presence of the new pickup setting indicates an explicitly configured split schedule.
        if isinstance(values, dict) and "returns_pickup_sync_minutes" not in values:
            values = dict(values)
            for name, old, new in (
                ("catalog_sync_minutes", 15, 720),
                ("orders_sync_minutes", 5, 2),
                ("returns_sync_minutes", 5, 10),
            ):
                if str(values.get(name)) == str(old):
                    values[name] = new
            if str(values.get("returns_sync_minutes")) == "0":
                values["returns_pickup_sync_minutes"] = 0
        return values

    @model_validator(mode="after")
    def validate_separation(self) -> Self:
        if self.updates_enabled and not self.updates_state_dir.is_absolute():
            raise ValueError("PACK_V2_UPDATES_STATE_DIR должен быть абсолютным путём")
        url = make_url(self.database_url.get_secret_value())
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("Нужна отдельная PostgreSQL: postgresql+psycopg://…/pack_v2")
        if len(self.secret_key.get_secret_value()) < 32:
            raise ValueError("PACK_V2_SECRET_KEY должен содержать не менее 32 символов")
        Fernet(self.encryption_key.get_secret_value().encode("ascii"))
        if self.keyring_file is not None:
            self._keyring = load_keyring(self.keyring_file, self.encryption_key.get_secret_value())
        if not self.allowed_hosts or "*" in self.allowed_hosts:
            raise ValueError("Укажите конкретные PACK_V2_ALLOWED_HOSTS")
        if self.environment == "production" and not self.secure_cookies:
            raise ValueError("Для production нужны HTTPS и PACK_V2_SECURE_COOKIES=true")
        return self


def load_settings(env_file: Path | None = None) -> Settings:
    return Settings(_env_file=env_file)
