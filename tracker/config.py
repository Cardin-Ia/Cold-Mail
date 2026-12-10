"""Settings, read from environment variables or a `.env` file.

Real environment variables win over `.env`, so a host like Render can set
APP_MODE=demo regardless of what any file says.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit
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

    # The phone app (/my/): Gmail read from the phone itself. Its sign-in helper
    # (tracker/phone_auth.py) needs a "Web application" OAuth client and the Gmail
    # addresses allowed to sign in, comma-separated, or * for any Google account.
    # Leave empty to switch it off. See the README.
    public_url: str = ""  # where the app is served, e.g. https://my-app.onrender.com
    phone_client_id: str = ""
    phone_client_secret: SecretStr = SecretStr("")
    phone_allowed_email: str = ""

    # Set on a retired copy of the site: every page answers with a permanent
    # redirect to the same path here, e.g. https://cold-email-tracker-wl5j.onrender.com
    redirect_to: str = ""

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

    @field_validator("public_url", "redirect_to")
    @classmethod
    def _https_origin(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlsplit(value)
        local = parsed.hostname in ("localhost", "127.0.0.1")
        if value and (
            parsed.scheme not in ("https", "http") or (parsed.scheme == "http" and not local)
            or parsed.path or parsed.query or not parsed.hostname
        ):  # fmt: skip
            raise ValueError(
                "must be an https:// address with no path, like https://x.onrender.com"
            )
        return value

    @field_validator("phone_allowed_email")
    @classmethod
    def _email_list(cls, value: str) -> str:
        emails = [email.strip().lower() for email in value.split(",") if email.strip()]
        if "*" in emails:
            if len(emails) > 1:
                raise ValueError("use * on its own (anyone) or a list of addresses, not both")
            return "*"
        for email in emails:
            if email.count("@") != 1 or " " in email:
                raise ValueError(f"{email!r} isn't an email address")
        return ",".join(emails)

    @property
    def phone_enabled(self) -> bool:
        return bool(
            self.public_url
            and self.phone_client_id
            and self.phone_client_secret.get_secret_value()
            and (self.phone_open_to_anyone or self.phone_allowed_emails)
        )

    @property
    def phone_allowed_emails(self) -> frozenset[str]:
        """The allowed addresses; empty when anyone may sign in (*)."""
        if self.phone_open_to_anyone:
            return frozenset()
        return frozenset(email for email in self.phone_allowed_email.split(",") if email)

    @property
    def phone_open_to_anyone(self) -> bool:
        return self.phone_allowed_email == "*"

    @property
    def extra_hosts(self) -> list[str]:
        return [host for host in self.allowed_hosts.split(",") if host]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
