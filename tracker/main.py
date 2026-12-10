"""The web app: a small read-only JSON API plus the static front end.

This module never imports anything Gmail-related. The only way data gets into
the database is `python -m tracker sync`, run on your own machine.

Run it with:  uvicorn tracker.main:app --reload
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from tracker import db, demo, phone_auth
from tracker.bodies import split_quoted
from tracker.config import Mode, Settings
from tracker.models import ConversationMessage, Email, FollowUp, MessageKind, Status
from tracker.status import daily_summary, follow_up_date, follow_up_state, local_date

STATIC_DIR = Path(__file__).with_name("static")
LOCAL_HOSTS = ["localhost", "127.0.0.1"]

# Only this site's own files may run or load: a second line of defense against XSS.
# The interactive API docs (/docs) load Swagger UI from a CDN, so they're exempt.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; "
    # The phone app (/my/) reads Gmail straight from the browser.
    "connect-src 'self' https://gmail.googleapis.com; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """One connection per request, closed afterwards. SQLite connections are cheap."""
    with db.session(request.app.state.database_path()) as conn:
        yield conn


# Module-level on purpose: FastAPI resolves type hints by name in this module.
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


# --- Response shapes ------------------------------------------------------------


class EmailOut(BaseModel):
    id: int
    company: str
    contact_name: str | None
    contact_email: str
    subject: str
    sent_at: datetime
    sent_on: date  # sent_at as a date in your timezone
    status: Status
    status_changed_at: datetime | None
    follow_up_on: date | None  # None once it replied or bounced
    follow_up: FollowUp


class MessageOut(BaseModel):
    kind: MessageKind
    sender: str
    recipients: str
    sent_at: datetime
    body: str  # what this message says, as plain text
    quoted: str  # the earlier messages it quotes; the page folds this away


class EmailDetail(EmailOut):
    messages: list[MessageOut]  # oldest first, starting with the email you sent


class EmailList(BaseModel):
    count: int
    emails: list[EmailOut]


class SummaryOut(BaseModel):
    today: date
    mode: Mode
    timezone: str
    follow_up_days: int
    last_synced_at: datetime | None  # when sync last ran; None in demo mode or before the first
    sent_today: int
    replies_today: list[EmailOut]
    due_today: list[EmailOut]
    overdue: list[EmailOut]
    total: int
    replied: int
    bounced: int
    reply_rate: float | None


# --- Where the data lives -------------------------------------------------------


class DemoDatabase:
    """A throwaway database of fake data, rebuilt when the date changes.

    It lives in a temporary file, never at DATABASE_PATH, so demo data can't mix
    with real data. Rebuilding daily keeps a long-running demo current: "replies
    today" stays true tomorrow.
    """

    def __init__(self, settings: Settings, clock: Clock) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._seeded_for: date | None = None

    def path(self) -> Path:
        now = self._clock()
        today = local_date(now, self._settings.tz)
        with self._lock:
            if self._path is None or self._seeded_for != today:
                fd, name = tempfile.mkstemp(prefix="cold-email-demo-", suffix=".db")
                os.close(fd)
                with db.session(name) as conn:
                    demo.seed(conn, now, self._settings.tz)
                old, self._path, self._seeded_for = self._path, Path(name), today
                if old is not None:
                    old.unlink(missing_ok=True)
            return self._path


# --- The app --------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    clock: Clock = utc_now,
    google: phone_auth.Google | None = None,
) -> FastAPI:
    """Build the app. Tests pass their own settings, a fixed clock and a fake Google."""
    settings = settings or Settings()
    tz = settings.tz

    if settings.app_mode is Mode.DEMO:
        database_path: Callable[[], Path] = DemoDatabase(settings, clock).path
    else:

        def database_path() -> Path:
            return settings.database_path

    app = FastAPI(
        title="Cold Email Tracker",
        summary="Who you emailed, who replied, and when to follow up.",
        version="1.0.0",
    )
    app.state.database_path = database_path

    if settings.app_mode is Mode.GMAIL:
        # Real data stays on your devices: refuse any request that wasn't addressed
        # to localhost or a host name you listed in ALLOWED_HOSTS, even if the
        # server is accidentally exposed. This also blocks DNS rebinding, where a
        # web page points its own domain at 127.0.0.1 to read local servers.
        allowed = [*LOCAL_HOSTS, *settings.extra_hosts]
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed)

    if settings.redirect_to:
        # A retired address: send every visit, and old links and bookmarks, to the
        # same page on the new one. 308 keeps the method, and browsers remember it.
        @app.middleware("http")
        async def moved(request: Request, call_next):
            if request.url.path == "/api/health":  # keep the host's health check green
                return await call_next(request)
            target = settings.redirect_to + request.url.path
            if request.url.query:
                target += "?" + request.url.query
            return RedirectResponse(target, status_code=308)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith(("/api/", "/auth/")):
            # Email text must not linger in the browser's disk cache, and the data
            # should always be fresh.
            response.headers.setdefault("Cache-Control", "no-store")
        else:
            # The page, script and styles: the browser may keep a copy but must ask
            # first (a cheap 304 when unchanged), so an installed app picks up a
            # new version on its next launch.
            response.headers.setdefault("Cache-Control", "no-cache")
        if not request.url.path.startswith(_DOCS_PATHS):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response

    def today() -> date:
        return local_date(clock(), tz)

    def to_out(email: Email, on: date) -> EmailOut:
        due = follow_up_date(email.sent_at, tz, settings.follow_up_days)
        state = follow_up_state(email.status, due, on)
        return EmailOut(
            id=email.id,
            company=email.company,
            contact_name=email.contact_name,
            contact_email=email.contact_email,
            subject=email.subject,
            sent_at=email.sent_at,
            sent_on=local_date(email.sent_at, tz),
            status=email.status,
            status_changed_at=email.status_changed_at,
            follow_up_on=None if state is FollowUp.NOT_NEEDED else due,
            follow_up=state,
        )

    def message_out(msg: ConversationMessage) -> MessageOut:
        body, quoted = split_quoted(msg.body)
        return MessageOut(
            kind=msg.kind,
            sender=msg.sender,
            recipients=msg.recipients,
            sent_at=msg.sent_at,
            body=body,
            quoted=quoted,
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        """For uptime checks: is the server up, and which mode is it in?"""
        return {"status": "ok", "mode": settings.app_mode.value}

    @app.get("/api/emails")
    def list_emails(
        conn: Conn,
        status: Status | None = None,
        q: Annotated[str | None, Query(max_length=200, description="Search text")] = None,
        follow_up: FollowUp | None = None,
    ) -> EmailList:
        """Emails, newest first. Filter by status, follow-up state and search text."""
        on = today()
        emails = [to_out(e, on) for e in db.list_emails(conn, status=status, search=q)]
        if follow_up is not None:
            # Follow-up state depends on today's date, so it's filtered here, not in SQL.
            emails = [e for e in emails if e.follow_up is follow_up]
        return EmailList(count=len(emails), emails=emails)

    @app.get("/api/emails/{email_id}", responses={404: {"description": "No such email"}})
    def get_email(conn: Conn, email_id: int) -> EmailDetail:
        """One email with its conversation: what you sent, replies, bounces."""
        email = db.get_email(conn, email_id)
        if email is None:
            raise HTTPException(status_code=404, detail="No email with this id")
        messages = [message_out(m) for m in db.conversation(conn, email_id)]
        return EmailDetail(**to_out(email, today()).model_dump(), messages=messages)

    @app.get("/api/summary")
    def summary(conn: Conn) -> SummaryOut:
        """The daily summary: replies today, follow-ups due today and overdue."""
        on = today()
        s = daily_summary(db.list_emails(conn), on, tz, settings.follow_up_days)
        return SummaryOut(
            today=on,
            mode=settings.app_mode,
            timezone=settings.timezone,
            follow_up_days=settings.follow_up_days,
            last_synced_at=db.last_sync(conn),
            sent_today=s.sent_today,
            replies_today=[to_out(e, on) for e in s.replies_today],
            due_today=[to_out(e, on) for e in s.due_today],
            overdue=[to_out(e, on) for e in s.overdue],
            total=s.total,
            replied=s.replied,
            bounced=s.bounced,
            reply_rate=s.reply_rate,
        )

    app.include_router(phone_auth.make_router(settings, google))

    # Registered last so the /api routes above take precedence.
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
