"""Gmail access: OAuth login and a thin read-only API client.

This is the only module that imports Google's libraries, and only the sync and
auth commands import it. The web app never does.

The scope is gmail.readonly: this code can read mail but has no permission to
send, change or delete anything, even if it had a bug.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from tracker.config import Settings
from tracker.sync import HEADERS

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
RETRIES = 5  # retried with exponential backoff on rate limits and server errors
THREAD_INTERVAL_S = 0.2  # at most 5 thread downloads a second (50 quota units)


class LoginRequired(Exception):
    """There is no usable token: run `python -m tracker auth`."""


class ConfigError(Exception):
    pass


# --- OAuth ----------------------------------------------------------------------


def login(settings: Settings) -> Credentials:
    """Open the browser, ask for read-only access, and save the token.

    Uses the "installed app" flow: a temporary server on localhost receives the
    authorization code, so nothing is ever pasted by hand.
    """
    secret = settings.google_client_secret.get_secret_value()
    if not settings.google_client_id or not secret:
        raise ConfigError(
            "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first (see the README)."
        )
    client_config = {
        "installed": {
            "client_id": settings.google_client_id,
            "client_secret": secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    _check_read_only(creds)
    _save(creds, settings.google_token_path)
    return creds


def load_credentials(settings: Settings) -> Credentials:
    """The saved token, refreshed if it expired. Raises LoginRequired if unusable."""
    path = settings.google_token_path
    if not path.exists():
        raise LoginRequired("No Gmail token yet.")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    _check_read_only(creds)
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            # Revoked, or the 7-day limit on tokens from apps in "Testing" status.
            raise LoginRequired(f"The saved Gmail token no longer works ({exc}).") from exc
        _save(creds, path)
        return creds
    raise LoginRequired("The saved Gmail token can't be refreshed.")


def _check_read_only(creds: Credentials) -> None:
    """Refuse a token that grants more than read-only access."""
    granted = set(creds.granted_scopes or []) or set(creds.scopes or [])
    if granted - set(SCOPES):
        raise ConfigError(
            f"Token grants more than read-only access: {sorted(granted)}. "
            "Delete it and run `python -m tracker auth`."
        )


def _save(creds: Credentials, path: Path) -> None:
    """Write the token readable by you only: it grants access to your mailbox."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(json.loads(creds.to_json()), file, indent=2)
    os.chmod(path, 0o600)  # also fixes an existing file with looser permissions


# --- API client -----------------------------------------------------------------


class GmailClient:
    """Implements `tracker.sync.GmailApi` with the real Gmail API."""

    def __init__(self, creds: Credentials) -> None:
        self._users = build("gmail", "v1", credentials=creds, cache_discovery=False).users()
        self._last_thread_request = 0.0

    def _pace_thread_requests(self) -> None:
        """Space out thread downloads to stay under Gmail's per-user rate limit.

        Reading a thread costs 10 quota units, and the first sync after an
        upgrade reads every tracked thread. Without pacing, a few dozen in a row
        trip "rateLimitExceeded".
        """
        wait = self._last_thread_request + THREAD_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_thread_request = time.monotonic()

    def my_address(self) -> str:
        return self._users.getProfile(userId="me").execute(num_retries=RETRIES)["emailAddress"]

    def list_messages(self, query: str) -> Iterator[dict]:
        page_token = None
        while True:
            response = (
                self._users.messages()
                .list(userId="me", q=query, maxResults=500, pageToken=page_token)
                .execute(num_retries=RETRIES)
            )
            yield from response.get("messages", [])
            page_token = response.get("nextPageToken")
            if not page_token:
                return

    def get_message(self, message_id: str) -> dict:
        request = self._users.messages().get(
            userId="me", id=message_id, format="metadata", metadataHeaders=list(HEADERS)
        )
        return request.execute(num_retries=RETRIES)

    def get_thread(self, thread_id: str) -> dict:
        """A whole thread with message bodies. Only called for tracked threads."""
        self._pace_thread_requests()
        request = self._users.threads().get(userId="me", id=thread_id, format="full")
        try:
            return request.execute(num_retries=RETRIES)
        except HttpError as exc:
            if exc.status_code == 404:  # you deleted the thread in Gmail
                return {"id": thread_id, "messages": []}
            raise
