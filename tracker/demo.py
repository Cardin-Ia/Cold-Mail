"""Fake sample data for the public demo and the screenshots.

- Companies and people are invented.
- Every address is on the `.example` top-level domain, which RFC 2606 reserves
  for documentation: no mail can ever be delivered there.
- Dates are generated relative to "now", so the demo always has replies that
  arrived today, follow-ups due today and overdue ones, however long after this
  was written you look at it.
- A fixed random seed makes the data the same on every start (for a given day).
- Each email comes with a made-up conversation (the email, replies, bounce
  notices) for the detail view, written in the same plain-text form that sync
  stores for real email.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from tracker import db
from tracker.companies import company_from_email
from tracker.models import ConversationMessage, MessageKind, Status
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

ME = "Alex Morgan <alex.morgan@student.example>"
MAILER_DAEMON = "Mail Delivery Subsystem <mailer-daemon@mail.example>"

TOPICS = [
    "developer tools", "data infrastructure", "applied machine learning", "payments",
    "mobile apps", "search", "cloud reliability",
]  # fmt: skip

PROJECTS = [
    ("a course-planning web app that 300 classmates use", "working with real users"),
    ("a Discord bot that summarizes lecture notes", "designing clean APIs"),
    ("a ray tracer in C++", "performance and testing"),
    ("a tracker for my internship emails", "SQL and careful date handling"),
]

SENT_BODY = """Hi {first},

I'm a first-year computer science student at UC Berkeley, and I've been following \
{company}'s work on {topic}. I'm looking for a software engineering internship for \
summer 2027 and would love to know whether your team hosts interns.

This semester I built {project}, which taught me a lot about {skill}.

Would you have 15 minutes in the next couple of weeks for a quick call?

Thank you for your time,
Alex Morgan
UC Berkeley, Computer Science"""

REPLY_BODIES = [
    """Hi Alex,

Thanks for reaching out! Our summer internship applications open in mid-January, and \
I'd be glad to refer you when they do. Could you send me your resume?

Best,
{first}""",
    """Hi Alex,

Great to hear from you. I'd be happy to chat. Does Thursday at 3pm Pacific work? \
I'll send an invite.

{first}""",
    """Hi Alex,

Thanks for your note. My team isn't taking interns this cycle, but I've forwarded \
your email to our university recruiting team, and they'll follow up with you.

Good luck!
{first} {last}
{company}""",
    """Hey Alex, thanks for the kind words about our {topic} work! Happy to answer \
questions over email. What would you most like to know about the internship?

{first}""",
]

MY_ANSWERS = [
    """Thank you so much, {first}! I really appreciate it. My resume is attached.

Best,
Alex""",
    """That works perfectly. Thank you, {first}, and talk soon!

Alex""",
]

AUTO_REPLY_BODY = """Thank you for your email. I'm out of the office until {back} with \
limited access to email, and I'll reply when I'm back.

{first}"""

BOUNCE_BODY = """Address not found

Your message wasn't delivered to {address} because the address couldn't be found, \
or is unable to receive mail.

The response from the remote server was:
550 5.1.1 The email account that you tried to reach does not exist."""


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
    for email in emails:
        # Its own random stream, so the conversations can't change the statuses above.
        email["messages"] = _conversation(email, now, tz, random.Random(f"{seed}:{email['id']}"))
    return sorted(emails, key=lambda e: e["sent_at"])


def seed(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo) -> int:
    """Insert the demo emails and their conversations. Returns how many were added."""
    added = 0
    for email in generate(now, tz):
        row = {k: v for k, v in email.items() if k not in ("id", "outcome", "messages")}
        added += db.insert_email(conn, **row)
        db.set_status(conn, email["gmail_message_id"], email["outcome"])
        email_id = db.email_id_for(conn, email["gmail_message_id"])
        for message in email["messages"]:
            db.save_message(conn, email_id, message)
    return added


def _fake_email(number: int, sent_at: datetime, rng: random.Random) -> dict:
    first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
    address = f"{first}.{last}@{rng.choice(DOMAINS)}.example".lower()
    company = company_from_email(address)  # same heuristic as real synced data
    return {
        "id": number,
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


def _conversation(
    email: dict, now: datetime, tz: ZoneInfo, rng: random.Random
) -> list[ConversationMessage]:
    """The messages of one demo email's thread, consistent with its status."""
    first, last = email["contact_name"].split(" ", 1)
    contact = f"{email['contact_name']} <{email['contact_email']}>"
    project, skill = rng.choice(PROJECTS)
    names = {"first": first, "last": last, "company": email["company"], "topic": rng.choice(TOPICS)}
    base_id = email["gmail_message_id"]

    sent = ConversationMessage(
        base_id, MessageKind.SENT, ME, contact, email["sent_at"],
        SENT_BODY.format(project=project, skill=skill, **names),
    )  # fmt: skip
    thread = [sent]
    outcome = email["outcome"]

    if outcome.status is Status.BOUNCED:
        thread.append(ConversationMessage(
            f"{base_id}-bounce", MessageKind.BOUNCE, MAILER_DAEMON, ME, outcome.changed_at,
            BOUNCE_BODY.format(address=email["contact_email"]),
        ))  # fmt: skip

    elif outcome.status is Status.REPLIED:
        reply = ConversationMessage(
            f"{base_id}-reply", MessageKind.REPLY, contact, ME, outcome.changed_at,
            rng.choice(REPLY_BODIES).format(**names) + _quote(sent, tz),
        )  # fmt: skip
        thread.append(reply)
        answered_at = outcome.changed_at + timedelta(hours=rng.uniform(1, 6))
        if rng.random() < 0.5 and answered_at <= now:
            thread.append(ConversationMessage(
                f"{base_id}-answer", MessageKind.FOLLOW_UP, ME, contact, answered_at,
                rng.choice(MY_ANSWERS).format(**names) + _quote(reply, tz),
            ))  # fmt: skip

    elif rng.random() < 0.1:  # some unanswered emails got an out-of-office reply
        auto_at = email["sent_at"] + timedelta(minutes=rng.randint(1, 4))
        back = (auto_at + timedelta(days=rng.randint(3, 10))).astimezone(tz)
        if auto_at <= now:
            thread.append(ConversationMessage(
                f"{base_id}-auto", MessageKind.AUTO_REPLY, contact, ME, auto_at,
                AUTO_REPLY_BODY.format(back=f"{back:%B} {back.day}", **names),
            ))  # fmt: skip

    return thread


def _quote(msg: ConversationMessage, tz: ZoneInfo) -> str:
    """The earlier message quoted below a reply, the way Gmail does it."""
    local = msg.sent_at.astimezone(tz)
    when = f"{local:%a, %b} {local.day}, {local.year} at {local:%I:%M %p}".replace(" 0", " ")
    quoted = "\n".join(f"> {line}" if line else ">" for line in msg.body.split("\n"))
    return f"\n\nOn {when} {msg.sender} wrote:\n\n{quoted}"


def _at(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=tz)
