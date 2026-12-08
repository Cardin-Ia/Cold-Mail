"""Settings, read from environment variables or a `.env` file.

Real environment variables win over `.env`, so a host like Render can set
APP_MODE=demo regardless of what any file says.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Mode(StrEnum):
    DEMO = "demo"  # generated fake data; safe to deploy publicly
    GMAIL = "gmail"  # your real data; the web server only answers on localhost


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Secure by default: if nothing is configured, you get fake data, never real data.
    app_mode: Mode = Mode.DEMO
    database_path: Path = Path("data/tracker.db")

    timezone: str = "America/Los_Angeles"
    follow_up_days: int = Field(default=7, ge=1, le=90)

    gmail_query: str = "in:sent"
    sync_lookback_days: int = Field(default=60, ge=1, le=365)
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")  # SecretStr hides it in logs and reprs
    google_token_path: Path = Path("secrets/token.json")

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}, e.g. America/Los_Angeles") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
