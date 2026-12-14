from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from apartment_radar.errors import SetupError


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )
    photo_count: int = Field(default=3, ge=1, le=3)
    photo_bytes: int = Field(default=2_000_000, ge=10000, le=9_000_000)
    photo_cache_bytes: int = Field(default=100_000_000, ge=10000)
    data_dir: Path = Path("data")
    channels_file: Path = Path("config/channels.yaml")


class BotSettings(AppSettings):
    admin_ids: str = Field(
        default="", pattern=r"^\s*(?:[1-9]\d{0,17}(?:\s*,\s*[1-9]\d{0,17})*)?\s*$"
    )
    push_limit: int = Field(default=5, ge=1, le=100)
    push_window: int = Field(default=600, ge=10, le=86400)
    market_days: int = Field(default=30, ge=1, le=365)
    market_min: int = Field(default=10, ge=3)
    market_ratio: float = Field(default=0.65, gt=0, lt=1)
    stale_hours: int = Field(default=72, ge=1)
    export_seconds: int = Field(default=60, ge=1)

    @property
    def admins(self):
        return {int(i) for i in self.admin_ids.split(",") if i.strip()}

    bot_token: SecretStr | None = None
    bot_proxy_url: SecretStr | None = None


class Settings(AppSettings):
    session_dir: Path | None = None

    @property
    def reader_dir(self):
        return self.session_dir or self.data_dir

    api_id: int | None = Field(default=None, gt=0)
    api_hash: SecretStr | None = None
    reader_phone: SecretStr | None = None
    backfill_days: int = Field(default=7, ge=7, le=14)


class ChannelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: int | str
    topic: str
    segment: Literal["long", "daily", "mixed"] = "mixed"

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, value):
        import re

        if isinstance(value, int) and str(value).startswith("-100"):
            return value
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{3,31}", value):
            return value
        raise SetupError("Укажите username или числовой ID канала")


class ChannelList(BaseModel):
    channels: list[ChannelSpec] = Field(min_length=1)


def channels(path):
    if not path.is_file():
        raise SetupError("Создайте config/channels.yaml по примеру")
    return ChannelList.model_validate(yaml.safe_load(path.read_text(encoding="utf-8-sig"))).channels
