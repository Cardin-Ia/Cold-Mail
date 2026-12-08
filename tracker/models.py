"""Data shapes shared by the database layer, the rules, the API and the demo data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType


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


_NO_HEADERS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class Message:
    """One message in a Gmail thread, reduced to what the status rules need.

    `headers` maps lowercase header names to their raw values.
    """

    sent_at: datetime  # timezone-aware
    from_me: bool  # Gmail put its SENT label on this message
    sender: str = ""  # From address, lowercase
    headers: Mapping[str, str] = field(default=_NO_HEADERS)

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")
