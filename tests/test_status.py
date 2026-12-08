from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tracker.models import Email, FollowUp, Message, MessageKind, Status
from tracker.status import (
    Outcome,
    classify_thread,
    daily_summary,
    follow_up_date,
    follow_up_state,
    is_auto_reply,
    is_bounce,
    merge_outcome,
    message_kind,
)

PACIFIC = ZoneInfo("America/Los_Angeles")
SENT = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)  # Dec 1, 9:00 am Pacific
ORIGINAL_ID = "<cold-1@mail.gmail.com>"


def original(**kwargs) -> Message:
    return Message(sent_at=SENT, from_me=True, headers={"message-id": ORIGINAL_ID}, **kwargs)


def later(hours: float) -> datetime:
    return SENT + timedelta(hours=hours)


def reply(hours: float = 5, sender: str = "jane@acme.example", **headers: str) -> Message:
    headers.setdefault("in-reply-to", ORIGINAL_ID)
    return Message(sent_at=later(hours), from_me=False, sender=sender, headers=headers)


def bounce(hours: float = 0.01) -> Message:
    return Message(
        sent_at=later(hours),
        from_me=False,
        sender="mailer-daemon@googlemail.com",
        headers={"x-failed-recipients": "jane@acme.example", "auto-submitted": "auto-replied"},
    )


def my_follow_up(hours: float = 24 * 7) -> Message:
    return Message(sent_at=later(hours), from_me=True, headers={"in-reply-to": ORIGINAL_ID})


# --- message_kind ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg", "kind"),
    [
        (reply(), MessageKind.REPLY),
        (reply(**{"auto-submitted": "auto-replied"}), MessageKind.AUTO_REPLY),
        (bounce(), MessageKind.BOUNCE),
        (my_follow_up(), MessageKind.FOLLOW_UP),
    ],
)
def test_message_kind(msg, kind):
    assert message_kind(msg, original()) is kind


def test_reply_to_a_different_email_in_the_same_thread_is_not_part_of_the_conversation():
    other = reply(**{"in-reply-to": "<cold-2@mail.gmail.com>"})
    assert message_kind(other, original()) is None


def test_another_cold_email_gmail_put_in_the_same_thread_is_not_a_follow_up():
    next_cold_email = Message(sent_at=later(1), from_me=True, headers={"message-id": "<cold-2@x>"})
    assert message_kind(next_cold_email, original()) is None


def test_message_from_before_the_email_was_sent_is_not_part_of_the_conversation():
    assert message_kind(reply(hours=-1), original()) is None


# --- classify_thread ----------------------------------------------------------


def test_thread_with_only_the_original_is_no_reply():
    assert classify_thread(original(), [original()]).status is Status.NO_REPLY


def test_human_reply_is_replied_with_its_arrival_time():
    outcome = classify_thread(original(), [original(), reply(hours=5)])
    assert outcome.status is Status.REPLIED
    assert outcome.changed_at == later(5)


def test_reply_from_a_colleague_of_the_recipient_counts():
    outcome = classify_thread(original(), [original(), reply(sender="recruiting@acme.example")])
    assert outcome.status is Status.REPLIED


def test_my_own_follow_up_does_not_count_as_a_reply():
    assert classify_thread(original(), [original(), my_follow_up()]).status is Status.NO_REPLY


def test_out_of_office_auto_reply_does_not_count():
    ooo = reply(**{"auto-submitted": "auto-replied"})
    assert classify_thread(original(), [original(), ooo]).status is Status.NO_REPLY


def test_bounce_is_bounced():
    outcome = classify_thread(original(), [original(), bounce(hours=0.01)])
    assert outcome.status is Status.BOUNCED
    assert outcome.changed_at == later(0.01)


def test_reply_wins_over_bounce():
    # Sent to two people: one address bounced, the other person answered.
    thread = [original(), bounce(hours=0.01), reply(hours=30)]
    outcome = classify_thread(original(), thread)
    assert outcome.status is Status.REPLIED
    assert outcome.changed_at == later(30)


def test_first_reply_sets_the_time_even_if_messages_arrive_out_of_order():
    thread = [reply(hours=50), original(), reply(hours=3)]
    assert classify_thread(original(), thread).changed_at == later(3)


def test_reply_to_a_different_conversation_in_the_same_thread_is_ignored():
    # Gmail can group two cold emails with the same subject into one thread.
    other = reply(**{"in-reply-to": "<cold-2@mail.gmail.com>"})
    assert classify_thread(original(), [original(), other]).status is Status.NO_REPLY


def test_reply_referencing_the_original_through_references_counts():
    # A reply to my follow-up lists the whole chain in References.
    chained = reply(**{"in-reply-to": "<follow-up@mail.gmail.com>",
                       "references": f"{ORIGINAL_ID} <follow-up@mail.gmail.com>"})  # fmt: skip
    assert classify_thread(original(), [original(), chained]).status is Status.REPLIED


def test_messages_older_than_the_original_are_ignored():
    earlier = reply(hours=-48, **{"in-reply-to": ""})
    assert classify_thread(original(), [earlier, original()]).status is Status.NO_REPLY


# --- is_bounce / is_auto_reply ------------------------------------------------


@pytest.mark.parametrize(
    "sender, headers",
    [
        ("mailer-daemon@googlemail.com", {}),
        ("postmaster@outlook.com", {}),
        ("noreply@acme.example", {"x-failed-recipients": "jane@acme.example"}),
        ("noreply@acme.example", {"content-type": "multipart/report; report-type=delivery-status"}),
    ],
)
def test_bounce_detection(sender, headers):
    assert is_bounce(Message(sent_at=SENT, from_me=False, sender=sender, headers=headers))


def test_ordinary_message_is_not_a_bounce():
    assert not is_bounce(reply())


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({"auto-submitted": "auto-replied"}, True),
        ({"auto-submitted": "auto-generated"}, True),
        ({"auto-submitted": "No"}, False),  # RFC 3834: "no" means a person sent it
        ({"x-autoreply": "yes"}, True),
        ({"precedence": "auto_reply"}, True),
        ({}, False),
    ],
)
def test_auto_reply_detection(headers, expected):
    msg = Message(sent_at=SENT, from_me=False, sender="jane@acme.example", headers=headers)
    assert is_auto_reply(msg) is expected


# --- follow-up dates ----------------------------------------------------------


def test_follow_up_is_seven_days_after_the_local_send_date():
    assert follow_up_date(SENT, PACIFIC) == date(2026, 12, 8)


def test_follow_up_days_is_configurable():
    assert follow_up_date(SENT, PACIFIC, days=3) == date(2026, 12, 4)


def test_evening_email_uses_the_pacific_date_not_the_utc_date():
    # 8:30 pm on Dec 1 in California is already Dec 2 in UTC.
    evening = datetime(2026, 12, 2, 4, 30, tzinfo=UTC)
    assert follow_up_date(evening, PACIFIC) == date(2026, 12, 8)


def test_daylight_saving_change_does_not_shift_the_follow_up():
    # Saturday Mar 7, 2026, 11:30 pm PST. Clocks spring forward that night, so
    # adding 168 hours would land on Mar 15, 12:30 am PDT: one day late.
    before_dst = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    assert (before_dst + timedelta(hours=168)).astimezone(PACIFIC).date() == date(2026, 3, 15)
    assert follow_up_date(before_dst, PACIFIC) == date(2026, 3, 14)


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValueError):
        follow_up_date(datetime(2026, 12, 1, 9, 0), PACIFIC)


@pytest.mark.parametrize(
    "today, expected",
    [
        (date(2026, 12, 7), FollowUp.UPCOMING),  # day 6
        (date(2026, 12, 8), FollowUp.DUE),  # day 7
        (date(2026, 12, 9), FollowUp.OVERDUE),  # day 8
    ],
)
def test_follow_up_state_boundaries(today, expected):
    assert follow_up_state(Status.NO_REPLY, date(2026, 12, 8), today) is expected


@pytest.mark.parametrize("status", [Status.REPLIED, Status.BOUNCED])
def test_no_follow_up_needed_after_a_reply_or_bounce(status):
    assert follow_up_state(status, date(2026, 12, 8), date(2026, 12, 20)) is FollowUp.NOT_NEEDED


# --- daily summary ------------------------------------------------------------


def make_email(id: int, sent: datetime, status=Status.NO_REPLY, changed=None) -> Email:
    return Email(
        id=id,
        gmail_message_id=f"m{id}",
        gmail_thread_id=f"t{id}",
        company="Acme",
        contact_name=None,
        contact_email=f"person{id}@acme.example",
        subject="Internship inquiry",
        sent_at=sent,
        status=status,
        status_changed_at=changed,
    )


def pacific(*args) -> datetime:
    return datetime(*args, tzinfo=PACIFIC).astimezone(UTC)


def test_daily_summary():
    today = date(2026, 12, 8)
    replied = Status.REPLIED
    emails = [
        make_email(1, pacific(2026, 12, 1, 9), replied, pacific(2026, 12, 8, 7)),  # reply today
        make_email(2, pacific(2026, 12, 2, 9), replied, pacific(2026, 12, 7, 22)),  # yesterday
        make_email(3, pacific(2026, 12, 1, 10)),  # follow-up due today
        make_email(4, pacific(2026, 11, 20, 9)),  # overdue
        make_email(5, pacific(2026, 11, 25, 9)),  # overdue, more recent
        make_email(6, pacific(2026, 11, 20, 9), Status.BOUNCED, pacific(2026, 11, 20, 9, 1)),
        make_email(7, pacific(2026, 12, 8, 8)),  # sent today
    ]

    summary = daily_summary(emails, today, PACIFIC)

    assert [e.id for e in summary.replies_today] == [1]
    assert [e.id for e in summary.due_today] == [3]
    assert [e.id for e in summary.overdue] == [4, 5]  # oldest first
    assert summary.sent_today == 1
    assert (summary.total, summary.replied, summary.bounced) == (7, 2, 1)
    assert summary.reply_rate == pytest.approx(2 / 6)  # bounced emails were never delivered


def test_reply_rate_is_none_before_anything_is_delivered():
    assert daily_summary([], date(2026, 12, 8), PACIFIC).reply_rate is None


# --- merge_outcome ------------------------------------------------------------

NO_REPLY = Outcome(Status.NO_REPLY, None)
BOUNCED = Outcome(Status.BOUNCED, later(0.01))
REPLIED = Outcome(Status.REPLIED, later(5))


@pytest.mark.parametrize(
    "current, new, expected",
    [
        (NO_REPLY, REPLIED, REPLIED),
        (NO_REPLY, BOUNCED, BOUNCED),
        (BOUNCED, REPLIED, REPLIED),  # a reply after a bounce still wins
        (REPLIED, NO_REPLY, REPLIED),  # the reply was deleted in Gmail: they still replied
        (BOUNCED, NO_REPLY, BOUNCED),  # a bounce found outside the thread survives
        (REPLIED, Outcome(Status.REPLIED, later(3)), Outcome(Status.REPLIED, later(3))),
    ],
)
def test_statuses_only_move_forward(current, new, expected):
    assert merge_outcome(current, new) == expected
