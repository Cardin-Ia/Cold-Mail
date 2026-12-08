"""Pull cold emails, replies and bounces from Gmail into the database.

This module talks to Gmail only through the small `GmailApi` interface below, so
tests can hand it a fake mailbox. The real implementation is
`tracker.gmail.GmailClient`. Nothing here imports Google's libraries.

One run:
  1. Find new cold emails: sent messages matching GMAIL_QUERY that start a thread.
  2. Find tracked threads that received mail since the last run.
  3. Re-read those threads: decide each email's status and save its conversation
     (the text of the email, the replies and so on) for the detail view.
  4. Catch bounces that Gmail filed outside the original thread, by address.

Only threads that one of your cold emails started are ever read in full. The rest
of the mailbox is only listed by ID or read as headers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from email.utils import getaddresses
from typing import Protocol

from tracker import db
from tracker.bodies import extract_text
from tracker.companies import company_from_email
from tracker.models import ConversationMessage, Message, MessageKind, Status
from tracker.status import Outcome, classify_thread, merge_outcome, message_kind

# The headers requested when a single message is read (new sent mail, bounces).
# Bodies are only downloaded with whole threads of tracked emails.
HEADERS = (
    "From", "To", "Subject", "Message-ID", "In-Reply-To", "References", "Content-Type",
    "Auto-Submitted", "X-Autoreply", "X-Autorespond", "Precedence", "X-Failed-Recipients",
)  # fmt: skip

LAST_SYNC_KEY = "last_sync_at"
# Look a little further back than the last run, in case mail was indexed late.
# Re-reading a message is harmless: sync is idempotent.
OVERLAP = timedelta(hours=1)
BOUNCE_QUERY = "from:(mailer-daemon OR postmaster)"
BOUNCE_WINDOW = timedelta(days=3)  # how long after sending a bounce can arrive
IGNORED_LABELS = frozenset({"DRAFT", "CHAT"})  # an unsent draft is not a reply


class GmailApi(Protocol):
    """The four Gmail calls sync needs, returning Gmail's own JSON shapes."""

    def my_address(self) -> str: ...
    def list_messages(self, query: str) -> Iterable[dict]: ...  # {"id", "threadId"}
    def get_message(self, message_id: str) -> dict: ...  # headers only
    # {"id", "messages": [...]} with bodies; no messages if the thread was deleted
    def get_thread(self, thread_id: str) -> dict: ...


# --- Parsing Gmail's JSON -------------------------------------------------------


@dataclass(frozen=True)
class GmailMessage:
    id: str
    thread_id: str
    labels: frozenset[str]
    received_at: datetime  # Gmail's internalDate, not the sender-controlled Date header
    headers: dict[str, str]  # lowercase names
    body: str = ""  # plain text; empty when only headers were requested

    @property
    def from_me(self) -> bool:
        return "SENT" in self.labels

    def for_rules(self) -> Message:
        senders = getaddresses([self.headers.get("from", "")])
        return Message(
            sent_at=self.received_at,
            from_me=self.from_me,
            sender=senders[0][1].lower() if senders else "",
            headers=self.headers,
        )


def parse_message(raw: dict) -> GmailMessage:
    headers: dict[str, str] = {}
    for header in raw.get("payload", {}).get("headers", []):
        headers.setdefault(header["name"].lower(), decode_header_value(header["value"]))
    return GmailMessage(
        id=raw["id"],
        thread_id=raw["threadId"],
        labels=frozenset(raw.get("labelIds", [])),
        received_at=datetime.fromtimestamp(int(raw["internalDate"]) / 1000, UTC),
        headers=headers,
        body=extract_text(raw.get("payload", {})),
    )


def decode_header_value(value: str) -> str:
    """Turn RFC 2047 encoded words like =?UTF-8?B?...?= into readable text."""
    try:
        return str(make_header(decode_header(value)))
    except (HeaderParseError, UnicodeDecodeError, LookupError):
        return value


def primary_recipient(to_header: str) -> tuple[str | None, str] | None:
    """The first real address in a To header, as (display name, lowercase address).

    Uses the standard library parser: a name like "Doe, Jane" contains a comma,
    so splitting on commas would break it.
    """
    for name, address in getaddresses([to_header]):
        if "@" in address:
            return (name or None, address.lower())
    return None


def is_cold_email(msg: GmailMessage, my_address: str) -> bool:
    """A message you sent that starts a new conversation, to someone else."""
    if not msg.from_me or msg.labels & IGNORED_LABELS:
        return False
    if msg.headers.get("in-reply-to") or msg.headers.get("references"):
        return False  # a reply or follow-up, not a new conversation
    recipient = primary_recipient(msg.headers.get("to", ""))
    return recipient is not None and recipient[1] != my_address.lower()


# --- The sync -------------------------------------------------------------------


@dataclass
class SyncReport:
    new_emails: list[str] = field(default_factory=list)
    status_changes: list[tuple[str, Status]] = field(default_factory=list)
    not_cold: int = 0  # sent messages that were replies or notes to yourself
    threads_checked: int = 0


def sync(
    api: GmailApi,
    conn: sqlite3.Connection,
    *,
    query: str,
    now: datetime,
    lookback_days: int,
) -> SyncReport:
    """Bring the database up to date with Gmail. Safe to run any number of times."""
    report = SyncReport()
    since = _since(conn, now, lookback_days)
    me = api.my_address().lower()
    touched: set[str] = set()

    # 1. New cold emails. Parentheses keep an OR in the user's query from
    #    swallowing the date condition.
    for ref in api.list_messages(f"({query}) after:{since}"):
        if db.is_tracked(conn, ref["id"]):
            continue
        msg = parse_message(api.get_message(ref["id"]))
        if not is_cold_email(msg, me):
            report.not_cold += 1
            continue
        name, address = primary_recipient(msg.headers["to"])
        db.insert_email(
            conn,
            gmail_message_id=msg.id,
            gmail_thread_id=msg.thread_id,
            company=company_from_email(address),
            contact_name=name,
            contact_email=address,
            subject=msg.headers.get("subject", ""),
            sent_at=msg.received_at,
        )
        report.new_emails.append(f"{name} <{address}>" if name else address)
        touched.add(msg.thread_id)  # it may already have replies

    # 2. Tracked threads with incoming mail since the last run. Listing returns
    #    only IDs, so this is cheap even with a busy inbox.
    tracked = db.tracked_threads(conn)
    for ref in api.list_messages(f"-in:sent after:{since}"):
        if ref["threadId"] in tracked:
            touched.add(ref["threadId"])

    # Also emails whose conversation was never saved (synced by an older version).
    touched |= db.threads_without_conversation(conn)

    # 3. Re-decide the status of the emails in those threads and save their messages.
    for thread_id in sorted(touched):
        raw = api.get_thread(thread_id)
        thread = [parse_message(m) for m in raw.get("messages", [])]
        report.threads_checked += 1
        _reclassify(conn, thread_id, thread, report)

    # 4. Bounces that landed outside the original thread.
    _match_bounces_by_address(api, conn, since, tracked, report)

    db.set_state(conn, LAST_SYNC_KEY, str(int(now.timestamp())))
    return report


def _since(conn: sqlite3.Connection, now: datetime, lookback_days: int) -> int:
    """Where this run starts, in epoch seconds.

    Gmail reads a date like after:2026/12/08 as midnight Pacific time, whatever
    your timezone. Epoch seconds mean exactly one moment.
    """
    last = db.get_state(conn, LAST_SYNC_KEY)
    if last:
        start = datetime.fromtimestamp(int(last), UTC) - OVERLAP
    else:
        start = now - timedelta(days=lookback_days)
    return int(start.timestamp())


def _reclassify(
    conn: sqlite3.Connection, thread_id: str, thread: list[GmailMessage], report: SyncReport
) -> None:
    usable = [m for m in thread if not m.labels & IGNORED_LABELS]
    for_rules = {m.id: m.for_rules() for m in usable}
    for email in db.emails_in_thread(conn, thread_id):
        original = for_rules.get(email.gmail_message_id)
        if original is None:
            continue  # deleted from Gmail: keep what we already know
        current = Outcome(email.status, email.status_changed_at)
        outcome = merge_outcome(current, classify_thread(original, for_rules.values()))
        if db.set_status(conn, email.gmail_message_id, outcome):
            report.status_changes.append((email.contact_email, outcome.status))

        for msg in usable:
            if msg.id == email.gmail_message_id:
                kind = MessageKind.SENT
            else:
                kind = message_kind(for_rules[msg.id], original)
            if kind is not None:
                db.save_message(conn, email.id, _conversation_message(msg, kind))


def _conversation_message(msg: GmailMessage, kind: MessageKind) -> ConversationMessage:
    return ConversationMessage(
        gmail_message_id=msg.id,
        kind=kind,
        sender=msg.headers.get("from", ""),
        recipients=msg.headers.get("to", ""),
        sent_at=msg.received_at,
        body=msg.body,
    )


def _match_bounces_by_address(
    api: GmailApi,
    conn: sqlite3.Connection,
    since: int,
    tracked_threads: set[str],
    report: SyncReport,
) -> None:
    for ref in api.list_messages(f"{BOUNCE_QUERY} after:{since}"):
        if ref["threadId"] in tracked_threads:
            continue  # already handled with its thread
        bounce = parse_message(api.get_message(ref["id"]))
        failed = {
            address.lower()
            for _, address in getaddresses([bounce.headers.get("x-failed-recipients", "")])
            if "@" in address
        }
        for email in db.no_reply_emails_to(conn, failed):
            if email.sent_at <= bounce.received_at <= email.sent_at + BOUNCE_WINDOW:
                outcome = Outcome(Status.BOUNCED, bounce.received_at)
                if db.set_status(conn, email.gmail_message_id, outcome):
                    report.status_changes.append((email.contact_email, Status.BOUNCED))
