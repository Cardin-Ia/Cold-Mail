"""Data shapes shared by the database layer, the rules, the API and the demo data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Status(StrEnum):
    """What happened to a cold email. Stored in the database as these strings."""

    NO_REPLY = "no_reply"
    REPLIED = "replied"
    BOUNCED = "bounced"


class FollowUp(StrEnum):
    """Where an email stands relative to its follow-up date. Derived, never stored."""

    NOT_NEEDED = "not_needed"  # replied or bounced: nothing to follow up on
    UPCOMING = "upcoming"
    DUE = "due"  # the follow-up date is today
    OVERDUE = "overdue"  # the follow-up date has passed


class MessageKind(StrEnum):
    """The part a message plays in the conversation a cold email started."""

    SENT = "sent"  # the cold email itself
    FOLLOW_UP = "follow_up"  # anything you wrote later in the same conversation
    REPLY = "reply"
    AUTO_REPLY = "auto_reply"  # out-of-office and other automatic answers
    BOUNCE = "bounce"  # a delivery-failure notice


@dataclass(frozen=True)
class Email:
    """One cold email you sent: a row of the `emails` table."""

    id: int
    gmail_message_id: str
    gmail_thread_id: str
    company: str
    contact_name: str | None
    contact_email: str
    subject: str
    sent_at: datetime  # timezone-aware, UTC
    status: Status
    status_changed_at: datetime | None  # when the reply or bounce arrived


@dataclass(frozen=True)
class Message:
    """One message in a Gmail thread, reduced to what the status rules need.

    `headers` maps lowercase header names to their raw values.
    """

    sent_at: datetime  # timezone-aware
    from_me: bool  # Gmail put its SENT label on this message
    sender: str = ""  # From address, lowercase
    headers: Mapping[str, str] = field(default_factory=dict)

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")


@dataclass(frozen=True)
class ConversationMessage:
    """A message shown in an email's detail view: a row of the `messages` table."""

    gmail_message_id: str
    kind: MessageKind
    sender: str  # From header, e.g. "Jane Doe <jane@acme.com>"
    recipients: str  # To header
    sent_at: datetime  # timezone-aware, UTC
    body: str  # plain text, never HTML
