"""Sync tests against a fake Gmail that returns the real API's JSON shapes."""

import base64
import re
from datetime import UTC, datetime, timedelta

import pytest

from tracker import db
from tracker.models import MessageKind, Status
from tracker.sync import OVERLAP, sync

ME = "me@student.example"
T0 = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


def hours(n: float) -> datetime:
    return T0 + timedelta(hours=n)


class FakeGmail:
    """An in-memory mailbox implementing tracker.sync.GmailApi.

    `list_messages` understands the few search operators sync uses: in:sent,
    -in:sent, after:<epoch seconds> and from:(mailer-daemon OR postmaster).
    """

    def __init__(self):
        self.messages: dict[str, dict] = {}
        self.queries: list[str] = []
        self.threads_read: list[str] = []

    def add(self, id, thread, at, labels, headers, body=""):
        self.messages[id] = {
            "id": id,
            "threadId": thread,
            "labelIds": labels,
            "internalDate": str(int(at.timestamp() * 1000)),
            "payload": {
                "mimeType": "text/plain",
                "headers": [{"name": k, "value": v} for k, v in headers.items()],
                "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
            },
        }

    def sent(
        self, id, thread, at, to, subject="Internship inquiry", labels=("SENT",), body="", **extra
    ):
        headers = {"From": ME, "To": to, "Subject": subject, "Message-ID": f"<{id}@mail.example>"}
        self.add(id, thread, at, list(labels), headers | _header_names(extra), body)

    def received(self, id, thread, at, sender, reply_to=None, body="", **extra):
        headers = {"From": sender, "To": ME, "Message-ID": f"<{id}@mail.example>"}
        if reply_to:
            headers["In-Reply-To"] = f"<{reply_to}@mail.example>"
        self.add(id, thread, at, ["INBOX"], headers | _header_names(extra), body)

    # --- GmailApi ---

    def my_address(self):
        return ME

    def list_messages(self, query):
        self.queries.append(query)
        after = int(re.search(r"after:(\d+)", query).group(1))
        refs = []
        for m in sorted(self.messages.values(), key=lambda m: -int(m["internalDate"])):
            is_sent = "SENT" in m["labelIds"]
            sender = next(h["value"] for h in m["payload"]["headers"] if h["name"] == "From")
            if int(m["internalDate"]) // 1000 <= after:
                continue
            if "-in:sent" in query and is_sent:
                continue
            if "(in:sent" in query and not is_sent:
                continue
            if "mailer-daemon" in query and not re.search("mailer-daemon|postmaster", sender):
                continue
            refs.append({"id": m["id"], "threadId": m["threadId"]})
        return refs

    def get_message(self, message_id):
        # Like format=metadata: headers, no body.
        message = self.messages[message_id]
        return message | {"payload": {"headers": message["payload"]["headers"]}}

    def get_thread(self, thread_id):
        self.threads_read.append(thread_id)
        messages = [m for m in self.messages.values() if m["threadId"] == thread_id]
        return {"id": thread_id, "messages": sorted(messages, key=lambda m: int(m["internalDate"]))}


def _header_names(extra: dict) -> dict:
    """in_reply_to="x" -> {"In-Reply-To": "x"}"""
    return {"-".join(part.capitalize() for part in k.split("_")): v for k, v in extra.items()}


@pytest.fixture
def gmail():
    return FakeGmail()


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "tracker.db")
    yield connection
    connection.close()


def run(gmail, conn, now, query="in:sent"):
    return sync(gmail, conn, query=query, now=now, lookback_days=60)


def status_of(conn, message_id):
    (email,) = [e for e in db.list_emails(conn) if e.gmail_message_id == message_id]
    return email.status, email.status_changed_at


# --- Finding cold emails ----------------------------------------------------------


def test_first_sync_imports_cold_emails_and_skips_everything_else(gmail, conn):
    gmail.sent("m1", "t1", T0, '"Doe, Jane" <Jane.Doe@Jobs.Acme.com>')
    gmail.sent("m2", "t2", hours(1), "friend@else.example", in_reply_to="<x@else.example>")
    gmail.sent("m3", "t3", hours(1), ME, subject="note to self")

    report = run(gmail, conn, hours(2))

    assert report.new_emails == ["Doe, Jane <jane.doe@jobs.acme.com>"]
    assert report.not_cold == 2  # a reply in someone else's thread, and a note to myself
    (email,) = db.list_emails(conn)
    assert (email.company, email.contact_name, email.contact_email) == (
        "Acme",
        "Doe, Jane",  # the comma in the name didn't split the address
        "jane.doe@jobs.acme.com",
    )
    assert email.sent_at == T0
    assert email.status is Status.NO_REPLY


def test_running_sync_twice_creates_no_duplicates(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    run(gmail, conn, hours(2))
    second = run(gmail, conn, hours(3))
    assert second.new_emails == []
    assert len(db.list_emails(conn)) == 1


def test_second_sync_starts_shortly_before_the_last_one(gmail, conn):
    run(gmail, conn, hours(2))
    gmail.queries.clear()
    run(gmail, conn, hours(30))
    expected = int((hours(2) - OVERLAP).timestamp())
    assert all(f"after:{expected}" in q for q in gmail.queries)


def test_the_user_query_is_wrapped_in_parentheses(gmail, conn):
    run(gmail, conn, hours(2), query="in:sent subject:intern OR subject:internship")
    assert gmail.queries[0].startswith("(in:sent subject:intern OR subject:internship) after:")


def test_encoded_subjects_are_decoded(gmail, conn):
    encoded = "=?UTF-8?B?" + base64.b64encode("Café internship".encode()).decode() + "?="
    gmail.sent("m1", "t1", T0, "jane@acme.example", subject=encoded)
    run(gmail, conn, hours(2))
    assert db.list_emails(conn)[0].subject == "Café internship"


# --- Replies ----------------------------------------------------------------------


def test_reply_found_on_a_later_sync(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    run(gmail, conn, hours(2))
    gmail.received("r1", "t1", hours(5), "Jane <jane@acme.example>", reply_to="m1")

    report = run(gmail, conn, hours(6))

    assert report.status_changes == [("jane@acme.example", Status.REPLIED)]
    assert status_of(conn, "m1") == (Status.REPLIED, hours(5))


def test_reply_that_already_existed_on_the_first_sync(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.received("r1", "t1", hours(5), "jane@acme.example", reply_to="m1")
    run(gmail, conn, hours(6))
    assert status_of(conn, "m1") == (Status.REPLIED, hours(5))


def test_out_of_office_reply_does_not_count(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.received(
        "r1", "t1", hours(0.1), "jane@acme.example", reply_to="m1", auto_submitted="auto-replied"
    )
    run(gmail, conn, hours(1))
    assert status_of(conn, "m1") == (Status.NO_REPLY, None)


def test_an_unsent_draft_in_the_thread_is_not_a_reply(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.sent(
        "d1",
        "t1",
        hours(30),
        "jane@acme.example",
        labels=("DRAFT",),
        in_reply_to="<m1@mail.example>",
    )
    gmail.received("r0", "t1", hours(29), "jane@acme.example", auto_submitted="auto-replied")
    run(gmail, conn, hours(31))
    assert status_of(conn, "m1")[0] is Status.NO_REPLY


def test_two_emails_gmail_put_in_one_thread_are_judged_separately(gmail, conn):
    # Same subject, different people: Gmail may group them into one thread.
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.sent("m2", "t1", hours(1), "sam@globex.example")
    gmail.received("r2", "t1", hours(4), "sam@globex.example", reply_to="m2")
    run(gmail, conn, hours(5))
    assert status_of(conn, "m1")[0] is Status.NO_REPLY
    assert status_of(conn, "m2")[0] is Status.REPLIED


def test_status_never_goes_backwards_when_a_reply_is_deleted(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.received("r1", "t1", hours(5), "jane@acme.example", reply_to="m1")
    run(gmail, conn, hours(6))

    del gmail.messages["r1"]  # you deleted the reply in Gmail
    gmail.received("r2", "t1", hours(40), "jane@acme.example", auto_submitted="auto-replied")
    run(gmail, conn, hours(41))

    assert status_of(conn, "m1") == (Status.REPLIED, hours(5))


# --- Bounces ----------------------------------------------------------------------


def bounce(gmail, id, thread, at, failed="jane@acme.example"):
    gmail.received(
        id, thread, at, "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        x_failed_recipients=failed, auto_submitted="auto-replied",
    )  # fmt: skip


def test_bounce_in_the_same_thread(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    bounce(gmail, "b1", "t1", hours(0.05))
    run(gmail, conn, hours(1))
    assert status_of(conn, "m1") == (Status.BOUNCED, hours(0.05))


def test_bounce_in_a_separate_thread_is_matched_by_address(gmail, conn):
    gmail.sent("m1", "t1", T0, "Jane@Acme.example")
    bounce(gmail, "b1", "t-bounce", hours(0.05), failed="jane@acme.example")
    run(gmail, conn, hours(1))
    assert status_of(conn, "m1") == (Status.BOUNCED, hours(0.05))


def test_bounce_matched_by_address_survives_a_later_thread_check(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    bounce(gmail, "b1", "t-bounce", hours(0.05))
    run(gmail, conn, hours(1))
    gmail.received("r1", "t1", hours(20), "jane@acme.example", auto_submitted="auto-replied")
    run(gmail, conn, hours(21))
    assert status_of(conn, "m1")[0] is Status.BOUNCED


def test_old_bounce_for_the_same_address_is_ignored(gmail, conn):
    bounce(gmail, "b-old", "t-old", T0 - timedelta(days=10))
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    run(gmail, conn, hours(1))
    assert status_of(conn, "m1")[0] is Status.NO_REPLY


# --- Conversations ----------------------------------------------------------------


def conversation(conn, message_id):
    email_id = db.email_id_for(conn, message_id)
    return [(m.gmail_message_id, m.kind) for m in db.conversation(conn, email_id)]


def test_the_conversation_is_saved_with_bodies(gmail, conn):
    gmail.sent("m1", "t1", T0, "Jane Doe <jane@acme.example>", body="Hi Jane,\r\nCan we talk?")
    gmail.received(
        "a1",
        "t1",
        hours(0.1),
        "jane@acme.example",
        reply_to="m1",
        auto_submitted="auto-replied",
        body="I'm away this week.",
    )
    gmail.received(
        "r1", "t1", hours(5), "Jane Doe <jane@acme.example>", reply_to="m1", body="Sure, Thursday?"
    )
    gmail.sent(
        "f1",
        "t1",
        hours(6),
        "jane@acme.example",
        in_reply_to="<r1@mail.example>",
        references="<m1@mail.example> <r1@mail.example>",
        body="Thursday works!",
    )

    run(gmail, conn, hours(7))

    messages = db.conversation(conn, db.email_id_for(conn, "m1"))
    assert [(m.gmail_message_id, m.kind) for m in messages] == [
        ("m1", MessageKind.SENT),
        ("a1", MessageKind.AUTO_REPLY),
        ("r1", MessageKind.REPLY),
        ("f1", MessageKind.FOLLOW_UP),
    ]
    sent, _, reply, _ = messages
    assert (sent.sender, sent.recipients, sent.body) == (
        ME,
        "Jane Doe <jane@acme.example>",
        "Hi Jane,\nCan we talk?",
    )
    assert (reply.sender, reply.sent_at, reply.body) == (
        "Jane Doe <jane@acme.example>",
        hours(5),
        "Sure, Thursday?",
    )


def test_a_bounce_is_saved_in_the_conversation(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    bounce(gmail, "b1", "t1", hours(0.05))
    run(gmail, conn, hours(1))
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT), ("b1", MessageKind.BOUNCE)]


def test_drafts_are_not_saved(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.sent(
        "d1",
        "t1",
        hours(30),
        "jane@acme.example",
        labels=("DRAFT",),
        in_reply_to="<m1@mail.example>",
        body="unsent thoughts",
    )
    run(gmail, conn, hours(31))
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT)]


def test_two_emails_in_one_thread_each_get_only_their_own_conversation(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.sent("m2", "t1", hours(1), "sam@globex.example")
    gmail.received("r2", "t1", hours(4), "sam@globex.example", reply_to="m2")
    run(gmail, conn, hours(5))
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT)]
    assert conversation(conn, "m2") == [("m2", MessageKind.SENT), ("r2", MessageKind.REPLY)]


def test_a_reply_arriving_later_is_added_to_the_saved_conversation(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    run(gmail, conn, hours(1))
    gmail.received("r1", "t1", hours(20), "jane@acme.example", reply_to="m1", body="Yes!")
    run(gmail, conn, hours(21))
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT), ("r1", MessageKind.REPLY)]


def test_a_follow_up_sent_before_any_reply_is_added_to_the_conversation(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    run(gmail, conn, hours(1))
    gmail.sent(
        "f1",
        "t1",
        hours(170),
        "jane@acme.example",
        in_reply_to="<m1@mail.example>",
        body="Just following up",
    )
    run(gmail, conn, hours(171))
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT), ("f1", MessageKind.FOLLOW_UP)]
    assert status_of(conn, "m1")[0] is Status.NO_REPLY  # your own follow-up isn't a reply


def test_emails_synced_before_conversations_were_saved_get_them_once(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.received("r1", "t1", hours(5), "jane@acme.example", reply_to="m1")
    run(gmail, conn, hours(6))
    conn.execute("DELETE FROM messages")  # what an older version's database looks like

    gmail.threads_read.clear()
    run(gmail, conn, hours(48))  # no new mail since the last run
    assert gmail.threads_read == ["t1"]
    assert conversation(conn, "m1") == [("m1", MessageKind.SENT), ("r1", MessageKind.REPLY)]

    gmail.threads_read.clear()
    run(gmail, conn, hours(49))
    assert gmail.threads_read == []  # nothing left to fill in


def test_a_thread_deleted_in_gmail_is_skipped(gmail, conn):
    gmail.sent("m1", "t1", T0, "jane@acme.example")
    gmail.received("r1", "t1", hours(5), "jane@acme.example", reply_to="m1")
    run(gmail, conn, hours(6))
    conn.execute("DELETE FROM messages")
    gmail.messages.clear()  # the real client returns no messages for a deleted thread

    run(gmail, conn, hours(48))

    assert status_of(conn, "m1") == (Status.REPLIED, hours(5))
    assert conversation(conn, "m1") == []
