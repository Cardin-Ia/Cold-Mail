"""The tracker's rules, as pure functions.

Nothing here touches the database, the network or the clock. Every function gets
what it needs as arguments, "today" included, so the rules are easy to test and
easy to read in one place.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from tracker.models import Email, FollowUp, Message, MessageKind, Status

DEFAULT_FOLLOW_UP_DAYS = 7

# Bounce notices come from these mailboxes (RFC 5321 requires `postmaster`;
# `mailer-daemon` is what Gmail and most mail servers use).
_BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")


# --- Classifying a thread ---------------------------------------------------


def is_bounce(msg: Message) -> bool:
    """A delivery-failure notice: the address doesn't exist or refused the mail."""
    if msg.from_me:
        return False
    if msg.sender.startswith(_BOUNCE_SENDERS):
        return True
    if msg.header("x-failed-recipients"):
        return True
    content_type = msg.header("content-type").lower()
    # RFC 3464 delivery status notification
    return "multipart/report" in content_type and "delivery-status" in content_type


def is_auto_reply(msg: Message) -> bool:
    """An automatic answer, such as an out-of-office message. Not a real reply."""
    # RFC 3834: any Auto-Submitted value other than "no" means a machine sent it.
    auto_submitted = msg.header("auto-submitted").split(";")[0].strip().lower()
    if auto_submitted and auto_submitted != "no":
        return True
    # Older, non-standard markers that some mail systems still use.
    if msg.header("x-autoreply") or msg.header("x-autorespond"):
        return True
    return msg.header("precedence").strip().lower() == "auto_reply"


def message_ids(header_value: str) -> set[str]:
    """Message-IDs listed in an In-Reply-To or References header."""
    return set(_MESSAGE_ID.findall(header_value))


def answers(msg: Message, original: Message) -> bool:
    """Is `msg` part of the conversation that `original` started?

    Gmail can put messages with the same subject in one thread even when they
    belong to different conversations: send ten emails titled "Internship
    inquiry" and their replies may share a thread. A real reply lists the
    original's Message-ID in its References or In-Reply-To header, so check that.
    A message without those headers (some bounce notices) gets the benefit of
    the doubt.
    """
    original_id = original.header("message-id").strip()
    if not original_id:
        return True
    referenced = message_ids(f"{msg.header('in-reply-to')} {msg.header('references')}")
    return not referenced or original_id in referenced


def message_kind(msg: Message, original: Message) -> MessageKind | None:
    """The part `msg` plays in the conversation `original` started.

    None means it isn't part of that conversation: it came earlier, or it
    answers a different email that Gmail grouped into the same thread. Call
    this for the other messages of the thread, not for `original` itself.
    """
    if msg.sent_at < original.sent_at or not answers(msg, original):
        return None
    if msg.from_me:
        # Your follow-ups reply to something in the conversation. A message of yours
        # without reply headers is another cold email that Gmail filed in this thread.
        replying_to = message_ids(f"{msg.header('in-reply-to')} {msg.header('references')}")
        return MessageKind.FOLLOW_UP if replying_to else None
    if is_bounce(msg):
        return MessageKind.BOUNCE
    if is_auto_reply(msg):
        return MessageKind.AUTO_REPLY
    return MessageKind.REPLY


@dataclass(frozen=True)
class Outcome:
    status: Status
    changed_at: datetime | None  # when the deciding reply or bounce arrived


def classify_thread(original: Message, thread: Iterable[Message]) -> Outcome:
    """Decide the status of the cold email `original` from the messages in its thread.

    - replied: someone else wrote back, and it wasn't an automatic reply
    - bounced: the mail system reported that delivery failed
    - no reply: anything else; your own follow-ups don't change it

    A reply wins over a bounce: if one address bounced but someone answered,
    the email did its job.
    """
    first_reply: datetime | None = None
    first_bounce: datetime | None = None
    for msg in sorted(thread, key=lambda m: m.sent_at):
        kind = message_kind(msg, original)
        if kind is MessageKind.REPLY:
            first_reply = first_reply or msg.sent_at
        elif kind is MessageKind.BOUNCE:
            first_bounce = first_bounce or msg.sent_at

    if first_reply:
        return Outcome(Status.REPLIED, first_reply)
    if first_bounce:
        return Outcome(Status.BOUNCED, first_bounce)
    return Outcome(Status.NO_REPLY, None)


_PROGRESS = {Status.NO_REPLY: 0, Status.BOUNCED: 1, Status.REPLIED: 2}


def merge_outcome(current: Outcome, new: Outcome) -> Outcome:
    """Statuses only move forward: no reply -> bounced -> replied.

    Re-checking a thread must never undo what was already learned. If you delete
    a reply in Gmail, they still replied. And a bounce that Gmail filed outside
    the thread (found by address instead) must survive the thread being re-checked.
    """
    return new if _PROGRESS[new.status] >= _PROGRESS[current.status] else current


# --- Dates ------------------------------------------------------------------


def local_date(moment: datetime, tz: ZoneInfo) -> date:
    """The calendar date of a moment, in your timezone (not UTC)."""
    if moment.tzinfo is None:
        raise ValueError("expected a timezone-aware datetime")
    return moment.astimezone(tz).date()


def follow_up_date(sent_at: datetime, tz: ZoneInfo, days: int = DEFAULT_FOLLOW_UP_DAYS) -> date:
    """The day to follow up: the local date you sent the email, plus `days` days.

    Adds calendar days to a date rather than 7 * 24 hours to a timestamp. Across
    a daylight-saving change, 168 hours can land on the wrong calendar day.
    """
    return local_date(sent_at, tz) + timedelta(days=days)


def follow_up_state(status: Status, follow_up_on: date, today: date) -> FollowUp:
    if status is not Status.NO_REPLY:
        return FollowUp.NOT_NEEDED
    if today < follow_up_on:
        return FollowUp.UPCOMING
    if today == follow_up_on:
        return FollowUp.DUE
    return FollowUp.OVERDUE


# --- Daily summary ----------------------------------------------------------


@dataclass(frozen=True)
class DailySummary:
    today: date
    sent_today: int
    replies_today: list[Email]  # replies that arrived today, newest first
    due_today: list[Email]  # follow-ups whose date is today
    overdue: list[Email]  # follow-ups whose date has passed, oldest first
    total: int
    replied: int
    bounced: int
    reply_rate: float | None  # replied / delivered; None until something is delivered


def daily_summary(
    emails: Sequence[Email],
    today: date,
    tz: ZoneInfo,
    follow_up_days: int = DEFAULT_FOLLOW_UP_DAYS,
) -> DailySummary:
    def needing(state: FollowUp) -> list[Email]:
        matches = [
            e
            for e in emails
            if follow_up_state(e.status, follow_up_date(e.sent_at, tz, follow_up_days), today)
            is state
        ]
        return sorted(matches, key=lambda e: e.sent_at)

    replies_today = [
        e
        for e in emails
        if e.status is Status.REPLIED
        and e.status_changed_at is not None
        and local_date(e.status_changed_at, tz) == today
    ]
    replied = sum(e.status is Status.REPLIED for e in emails)
    bounced = sum(e.status is Status.BOUNCED for e in emails)
    delivered = len(emails) - bounced

    return DailySummary(
        today=today,
        sent_today=sum(local_date(e.sent_at, tz) == today for e in emails),
        replies_today=sorted(replies_today, key=lambda e: e.status_changed_at, reverse=True),
        due_today=needing(FollowUp.DUE),
        overdue=needing(FollowUp.OVERDUE),
        total=len(emails),
        replied=replied,
        bounced=bounced,
        reply_rate=replied / delivered if delivered else None,
    )
