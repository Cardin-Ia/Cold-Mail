from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tracker import db, demo
from tracker.models import MessageKind, Status
from tracker.status import daily_summary

PACIFIC = ZoneInfo("America/Los_Angeles")


def test_demo_addresses_are_all_on_the_reserved_example_domain():
    emails = demo.generate(datetime(2026, 12, 8, 18, 0, tzinfo=UTC), PACIFIC)
    assert emails
    assert all(e["contact_email"].endswith(".example") for e in emails)


def test_demo_conversations_match_each_email():
    now = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    for email in demo.generate(now, PACIFIC):
        sent, *rest = email["messages"]
        assert (sent.kind, sent.gmail_message_id) == (MessageKind.SENT, email["gmail_message_id"])
        assert sent.sent_at == email["sent_at"]
        assert all(m.sent_at <= now for m in email["messages"])
        assert all(m.sender.endswith(".example>") for m in email["messages"])
        kinds = [m.kind for m in rest]
        outcome = email["outcome"]
        if outcome.status is Status.REPLIED:
            assert kinds[0] is MessageKind.REPLY and rest[0].sent_at == outcome.changed_at
        elif outcome.status is Status.BOUNCED:
            assert kinds == [MessageKind.BOUNCE] and rest[0].sent_at == outcome.changed_at
        else:
            assert kinds in ([], [MessageKind.AUTO_REPLY])


def test_demo_data_is_the_same_on_every_start():
    now = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    assert demo.generate(now, PACIFIC) == demo.generate(now, PACIFIC)


# Whatever day or time someone opens the demo, every summary box has something in it.
@pytest.mark.parametrize("days_later", [0, 1, 13, 200])
@pytest.mark.parametrize("local_hour", [0.5, 9, 23.9])
def test_demo_summary_is_never_empty(tmp_path, days_later, local_hour):
    start = datetime(2026, 12, 8, tzinfo=PACIFIC) + timedelta(days=days_later, hours=local_hour)
    now = start.astimezone(UTC)
    conn = db.connect(tmp_path / "demo.db")
    demo.seed(conn, now, PACIFIC)

    emails = db.list_emails(conn)
    summary = daily_summary(emails, now.astimezone(PACIFIC).date(), PACIFIC)

    assert all(e.sent_at <= now for e in emails)
    assert all(e.status_changed_at is None or e.status_changed_at <= now for e in emails)
    assert len(summary.replies_today) >= 1
    assert len(summary.due_today) >= 1
    assert len(summary.overdue) >= 5
    assert summary.bounced >= 1
    assert db.threads_without_conversation(conn) == set()  # every email has its conversation
