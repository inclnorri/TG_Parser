from pathlib import Path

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
    data_dir: Path = Path("data")
    channels_file: Path = Path("config/channels.yaml")


class BotSettings(AppSettings):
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
