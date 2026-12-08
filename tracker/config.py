"""Settings, read from environment variables or a `.env` file.

Real environment variables win over `.env`, so a host like Render can set
APP_MODE=demo regardless of what any file says.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# A plain DNS name: no scheme, port, path or wildcard.
_HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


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

    # In gmail mode the web server only answers requests addressed to localhost.
    # Extra host names it may answer to, comma-separated: for example your
    # laptop's Tailscale name, to open the app on your phone (see the README).
    allowed_hosts: str = ""

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}, e.g. America/Los_Angeles") from exc
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _plain_host_names(cls, value: str) -> str:
        hosts = [host.strip().lower() for host in value.split(",") if host.strip()]
        for host in hosts:
            if not _HOST_NAME.fullmatch(host):
                raise ValueError(
                    f"{host!r} isn't a plain host name like my-laptop.tail1234.ts.net "
                    "(no https://, port, path or *)"
                )
        return ",".join(hosts)

    @property
    def extra_hosts(self) -> list[str]:
        return [host for host in self.allowed_hosts.split(",") if host]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
