"""SQLite access. Every query in the app lives in this file.

All values reach SQLite as `?`/`:name` parameters, never by building SQL strings
from input, so text like `'; DROP TABLE emails; --` is just text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from tracker.models import ConversationMessage, Email, MessageKind, Status
from tracker.status import Outcome

SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")


# --- Connections --------------------------------------------------------------


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) the database at `path` and make sure the tables exist."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # FastAPI runs a request's dependency setup and teardown in thread-pool
    # threads that can differ, so the connection may be closed on another thread
    # than the one that opened it. Each connection still serves one request at a
    # time, so turning off sqlite3's same-thread check is safe here.
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores REFERENCES unless asked
    conn.executescript(SCHEMA)  # CREATE ... IF NOT EXISTS, so this is safe every time
    return conn


@contextmanager
def session(path: Path | str) -> Iterator[sqlite3.Connection]:
    """A connection that commits on success, rolls back on error, and always closes."""
    conn = connect(path)
    try:
        with conn:  # sqlite3's context manager wraps the block in a transaction
            yield conn
    finally:
        conn.close()


# --- Timestamps ---------------------------------------------------------------


def to_db_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("expected a timezone-aware datetime")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_db_time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


# --- Emails -------------------------------------------------------------------


def insert_email(
    conn: sqlite3.Connection,
    *,
    gmail_message_id: str,
    gmail_thread_id: str,
    company: str,
    contact_name: str | None,
    contact_email: str,
    subject: str,
    sent_at: datetime,
) -> bool:
    """Add a cold email. Returns False if it was already tracked (sync is idempotent)."""
    cursor = conn.execute(
        """
        INSERT INTO emails (gmail_message_id, gmail_thread_id, company, contact_name,
                            contact_email, subject, sent_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (gmail_message_id) DO NOTHING
        """,
        (
            gmail_message_id,
            gmail_thread_id,
            company,
            contact_name,
            contact_email,
            subject,
            to_db_time(sent_at),
        ),
    )
    return cursor.rowcount == 1


def set_status(conn: sqlite3.Connection, gmail_message_id: str, outcome: Outcome) -> bool:
    """Record a status. Returns True if it changed."""
    changed_at = to_db_time(outcome.changed_at) if outcome.changed_at else None
    cursor = conn.execute(
        """
        UPDATE emails SET status = ?, status_changed_at = ?
        WHERE gmail_message_id = ?
          AND (status IS NOT ? OR status_changed_at IS NOT ?)
        """,
        (outcome.status.value, changed_at, gmail_message_id, outcome.status.value, changed_at),
    )
    return cursor.rowcount == 1


def get_email(conn: sqlite3.Connection, email_id: int) -> Email | None:
    row = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
    return _to_email(row) if row else None


def email_id_for(conn: sqlite3.Connection, gmail_message_id: str) -> int | None:
    row = conn.execute("SELECT id FROM emails WHERE gmail_message_id = ?", (gmail_message_id,))
    found = row.fetchone()
    return found[0] if found else None


def is_tracked(conn: sqlite3.Connection, gmail_message_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM emails WHERE gmail_message_id = ?", (gmail_message_id,))
    return row.fetchone() is not None


def tracked_threads(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT DISTINCT gmail_thread_id FROM emails")
    return {row[0] for row in rows}


def emails_in_thread(conn: sqlite3.Connection, gmail_thread_id: str) -> list[Email]:
    rows = conn.execute(
        "SELECT * FROM emails WHERE gmail_thread_id = ? ORDER BY sent_at", (gmail_thread_id,)
    )
    return [_to_email(row) for row in rows]


def no_reply_emails_to(conn: sqlite3.Connection, addresses: set[str]) -> list[Email]:
    """Emails still waiting for a reply that were sent to any of these addresses."""
    if not addresses:
        return []
    # Only "?" placeholders are formatted into the SQL; the addresses are parameters.
    placeholders = ", ".join("?" for _ in addresses)
    rows = conn.execute(
        f"SELECT * FROM emails WHERE status = 'no_reply' "
        f"AND lower(contact_email) IN ({placeholders})",
        [a.lower() for a in addresses],
    )
    return [_to_email(row) for row in rows]


def list_emails(
    conn: sqlite3.Connection,
    status: Status | None = None,
    search: str | None = None,
) -> list[Email]:
    """Emails, newest first, optionally filtered by status and a search text.

    The SQL is assembled from fixed fragments; user input only travels as parameters.
    """
    conditions, params = [], {}
    if status is not None:
        conditions.append("status = :status")
        params["status"] = status.value
    if search and search.strip():
        conditions.append(
            "(company LIKE :pattern ESCAPE '\\' OR contact_email LIKE :pattern ESCAPE '\\'"
            " OR contact_name LIKE :pattern ESCAPE '\\' OR subject LIKE :pattern ESCAPE '\\')"
        )
        params["pattern"] = like_pattern(search.strip())
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = conn.execute(f"SELECT * FROM emails {where} ORDER BY sent_at DESC, id DESC", params)
    return [_to_email(row) for row in rows]


def like_pattern(text: str) -> str:
    """A LIKE pattern matching `text` anywhere, with LIKE's own wildcards escaped.

    Without escaping, searching for "100%" or "first_name" would treat % and _ as
    wildcards. SQLite's LIKE ignores case for ASCII letters.
    """
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _to_email(row: sqlite3.Row) -> Email:
    return Email(
        id=row["id"],
        gmail_message_id=row["gmail_message_id"],
        gmail_thread_id=row["gmail_thread_id"],
        company=row["company"],
        contact_name=row["contact_name"],
        contact_email=row["contact_email"],
        subject=row["subject"],
        sent_at=from_db_time(row["sent_at"]),
        status=Status(row["status"]),
        status_changed_at=from_db_time(row["status_changed_at"]),
    )


# --- Conversations --------------------------------------------------------------


def save_message(conn: sqlite3.Connection, email_id: int, msg: ConversationMessage) -> None:
    """Store a message of an email's conversation, replacing an older copy of it."""
    conn.execute(
        """
        INSERT INTO messages (email_id, gmail_message_id, kind, sender, recipients, sent_at, body)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (email_id, gmail_message_id) DO UPDATE SET
            kind = excluded.kind, sender = excluded.sender, recipients = excluded.recipients,
            sent_at = excluded.sent_at, body = excluded.body
        """,
        (
            email_id,
            msg.gmail_message_id,
            msg.kind.value,
            msg.sender,
            msg.recipients,
            to_db_time(msg.sent_at),
            msg.body,
        ),
    )


def conversation(conn: sqlite3.Connection, email_id: int) -> list[ConversationMessage]:
    """The stored messages of an email's conversation, oldest first."""
    rows = conn.execute(
        "SELECT * FROM messages WHERE email_id = ? ORDER BY sent_at, gmail_message_id",
        (email_id,),
    )
    return [
        ConversationMessage(
            gmail_message_id=row["gmail_message_id"],
            kind=MessageKind(row["kind"]),
            sender=row["sender"],
            recipients=row["recipients"],
            sent_at=from_db_time(row["sent_at"]),
            body=row["body"],
        )
        for row in rows
    ]


def threads_without_conversation(conn: sqlite3.Connection) -> set[str]:
    """Threads of emails whose conversation was never stored.

    Emails synced before conversations were saved, for example. Sync fetches
    these threads once, and then they have at least the email you sent.
    """
    rows = conn.execute(
        """
        SELECT DISTINCT gmail_thread_id FROM emails
        WHERE NOT EXISTS (SELECT 1 FROM messages WHERE messages.email_id = emails.id)
        """
    )
    return {row[0] for row in rows}


# --- Sync bookkeeping ---------------------------------------------------------


LAST_SYNC_KEY = "last_sync_at"


def last_sync(conn: sqlite3.Connection) -> datetime | None:
    """When `python -m tracker sync` last finished, or None if it never ran."""
    value = get_state(conn, LAST_SYNC_KEY)
    return datetime.fromtimestamp(int(value), UTC) if value else None


def set_last_sync(conn: sqlite3.Connection, moment: datetime) -> None:
    set_state(conn, LAST_SYNC_KEY, str(int(moment.timestamp())))


def get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO sync_state (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
