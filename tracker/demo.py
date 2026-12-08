"""Fake sample data for the public demo and the screenshots.

- Companies and people are invented.
- Every address is on the `.example` top-level domain, which RFC 2606 reserves
  for documentation: no mail can ever be delivered there.
- Dates are generated relative to "now", so the demo always has replies that
  arrived today, follow-ups due today and overdue ones, however long after this
  was written you look at it.
- A fixed random seed makes the data the same on every start (for a given day).
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from tracker import db
from tracker.companies import company_from_email
from tracker.models import Status
from tracker.status import Outcome

DOMAINS = [
    "bluefin-labs", "quillstone", "northpeak-robotics", "lumen-analytics", "harborline",
    "tidewater-capital", "copperleaf", "sable-systems", "brightforge", "orchard-health",
    "kestrel-finance", "pinecrest-games", "vantage-bio", "riverstone-data", "cobalt-cloud",
    "maplewave", "ironbark-security", "solstice-energy", "glasswing", "fernhill-media",
]  # fmt: skip

FIRST_NAMES = [
    "Avery", "Jordan", "Priya", "Marcus", "Elena", "Kenji", "Sofia", "Daniel", "Amara",
    "Lucas", "Mei", "Omar", "Hannah", "Diego", "Grace", "Ravi", "Chloe", "Samuel",
]  # fmt: skip

LAST_NAMES = [
    "Nguyen", "Patel", "Garcia", "Kim", "Okafor", "Rossi", "Chen", "Silva", "Novak",
    "Brooks", "Haddad", "Larsen", "Mendes", "Tanaka", "Walsh", "Iyer",
]  # fmt: skip

SUBJECTS = [
    "Summer 2027 software engineering internship",
    "Berkeley CS student interested in {company}",
    "Question about internships on the {company} data team",
    "Backend internship inquiry",
    "Interested in machine learning internships at {company}",
    "Quick question about your internship program",
]

DAYS_OF_HISTORY = 24
SEED = 61


def generate(now: datetime, tz: ZoneInfo, seed: int = SEED) -> list[dict]:
    """Build the demo emails as plain dicts, ready for `db.insert_email`."""
    rng = random.Random(seed)
    today = now.astimezone(tz).date()
    emails: list[dict] = []

    for days_ago in range(DAYS_OF_HISTORY, -1, -1):
        day = today - timedelta(days=days_ago)
        for _ in range(rng.randint(2, 4)):
            sent_at = _at(day, rng.randint(8, 20), rng.randint(0, 59), tz)
            if sent_at > now:  # emails "sent today" must be in the past
                sent_at = now - timedelta(minutes=rng.randint(5, 120))
            emails.append(_fake_email(len(emails) + 1, sent_at, rng))

    for email in emails:
        roll = rng.random()
        if roll < 0.07:
            _resolve(email, Status.BOUNCED, email["sent_at"] + timedelta(minutes=rng.randint(1, 3)))
        elif roll < 0.30:
            replied_at = email["sent_at"] + timedelta(hours=rng.uniform(3, 96))
            if replied_at <= now:
                _resolve(email, Status.REPLIED, replied_at)

    _guarantee_interesting_today(emails, now, today, tz, rng)
    return sorted(emails, key=lambda e: e["sent_at"])


def seed(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo) -> int:
    """Insert the demo emails. Returns how many were added."""
    added = 0
    for email in generate(now, tz):
        added += db.insert_email(conn, **{k: v for k, v in email.items() if k != "outcome"})
        db.set_status(conn, email["gmail_message_id"], email["outcome"])
    return added


def _fake_email(number: int, sent_at: datetime, rng: random.Random) -> dict:
    first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
    address = f"{first}.{last}@{rng.choice(DOMAINS)}.example".lower()
    company = company_from_email(address)  # same heuristic as real synced data
    return {
        "gmail_message_id": f"demo-message-{number:04d}",
        "gmail_thread_id": f"demo-thread-{number:04d}",
        "company": company,
        "contact_name": f"{first} {last}",
        "contact_email": address,
        "subject": rng.choice(SUBJECTS).format(company=company),
        "sent_at": sent_at,
        "outcome": Outcome(Status.NO_REPLY, None),
    }


def _resolve(email: dict, status: Status, when: datetime) -> None:
    email["outcome"] = Outcome(status, when)


def _guarantee_interesting_today(
    emails: list[dict], now: datetime, today: date, tz: ZoneInfo, rng: random.Random
) -> None:
    """Make sure the summary has something in every box, whatever the random rolls were."""

    def local_day(email: dict) -> date:
        return email["sent_at"].astimezone(tz).date()

    # Follow-ups due today: emails sent exactly 7 days ago that are still waiting.
    for email in [e for e in emails if (today - local_day(e)).days == 7][:2]:
        _resolve(email, Status.NO_REPLY, None)

    # Two replies that arrived earlier today, to emails sent 2 to 5 days ago.
    start_of_today = _at(today, 0, 0, tz)
    candidates = [
        e
        for e in emails
        if 2 <= (today - local_day(e)).days <= 5 and e["outcome"].status is Status.NO_REPLY
    ]
    for email in rng.sample(candidates, k=min(2, len(candidates))):
        replied_at = max(now - timedelta(minutes=rng.randint(20, 300)), start_of_today)
        _resolve(email, Status.REPLIED, replied_at)


def _at(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=tz)
