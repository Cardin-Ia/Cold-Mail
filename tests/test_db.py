import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from tracker import db
from tracker.models import ConversationMessage, MessageKind, Status
from tracker.status import Outcome

SENT = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "test.db")
    yield connection
    connection.close()


def add(conn, message_id="m1", **overrides):
    values = {
        "gmail_message_id": message_id,
        "gmail_thread_id": f"thread-{message_id}",
        "company": "Acme",
        "contact_name": "Jane Doe",
        "contact_email": "jane@acme.example",
        "subject": "Internship inquiry",
        "sent_at": SENT,
    } | overrides
    return db.insert_email(conn, **values)


def test_inserting_the_same_message_twice_keeps_one_row(conn):
    assert add(conn) is True
    assert add(conn) is False
    assert len(db.list_emails(conn)) == 1


def test_round_trip_keeps_utc_timestamps(conn):
    add(conn)
    email = db.list_emails(conn)[0]
    assert email.sent_at == SENT
    assert email.status is Status.NO_REPLY
    assert email.status_changed_at is None


def test_set_status_reports_whether_anything_changed(conn):
    add(conn)
    replied = Outcome(Status.REPLIED, datetime(2026, 12, 2, 9, 0, tzinfo=UTC))
    assert db.set_status(conn, "m1", replied) is True
    assert db.set_status(conn, "m1", replied) is False
    assert db.list_emails(conn)[0].status_changed_at == replied.changed_at


def test_database_rejects_an_unknown_status(conn):
    add(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE emails SET status = 'ghosted', status_changed_at = '2026-12-02'")


def test_database_rejects_a_reply_without_a_time(conn):
    add(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE emails SET status = 'replied'")


def test_filter_by_status(conn):
    add(conn, "m1")
    add(conn, "m2")
    db.set_status(conn, "m2", Outcome(Status.BOUNCED, SENT))
    assert [e.gmail_message_id for e in db.list_emails(conn, status=Status.BOUNCED)] == ["m2"]


def test_newest_first(conn):
    add(conn, "old", sent_at=datetime(2026, 11, 1, tzinfo=UTC))
    add(conn, "new", sent_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert [e.gmail_message_id for e in db.list_emails(conn)] == ["new", "old"]


@pytest.mark.parametrize("query", ["acme", "ACME", "jane@", "doe", "inquiry"])
def test_search_matches_company_address_name_and_subject_ignoring_case(conn, query):
    add(conn)
    assert len(db.list_emails(conn, search=query)) == 1


def test_search_treats_percent_and_underscore_literally(conn):
    add(conn, "m1", subject="100% committed")
    add(conn, "m2", subject="1000 users")
    assert [e.gmail_message_id for e in db.list_emails(conn, search="100%")] == ["m1"]
    assert db.list_emails(conn, search="_") == []


def test_search_input_cannot_change_the_query(conn):
    add(conn)
    assert db.list_emails(conn, search="'; DROP TABLE emails; --") == []
    assert len(db.list_emails(conn)) == 1


def test_sync_state_upserts(conn):
    assert db.last_sync(conn) is None
    assert db.get_state(conn, "last_sync_at") is None
    db.set_state(conn, "last_sync_at", "1")
    db.set_state(conn, "last_sync_at", "2")
    assert db.get_state(conn, "last_sync_at") == "2"


# --- Conversations ----------------------------------------------------------------


def message(id, kind=MessageKind.REPLY, hours=5, body="Sure!"):
    return ConversationMessage(
        gmail_message_id=id,
        kind=kind,
        sender="Jane Doe <jane@acme.example>",
        recipients="me@student.example",
        sent_at=SENT + timedelta(hours=hours),
        body=body,
    )


def test_conversation_is_returned_oldest_first(conn):
    add(conn)
    email_id = db.email_id_for(conn, "m1")
    db.save_message(conn, email_id, message("r1", hours=5))
    db.save_message(conn, email_id, message("m1", MessageKind.SENT, hours=0, body="Hi"))
    assert [m.gmail_message_id for m in db.conversation(conn, email_id)] == ["m1", "r1"]
    assert db.conversation(conn, email_id)[0] == message("m1", MessageKind.SENT, 0, "Hi")


def test_saving_a_message_again_updates_it(conn):
    add(conn)
    email_id = db.email_id_for(conn, "m1")
    db.save_message(conn, email_id, message("r1", body="old"))
    db.save_message(conn, email_id, message("r1", body="new"))
    assert [m.body for m in db.conversation(conn, email_id)] == ["new"]


def test_a_message_must_belong_to_an_email(conn):
    with pytest.raises(sqlite3.IntegrityError):
        db.save_message(conn, 999, message("r1"))


def test_unknown_message_kind_is_rejected(conn):
    add(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO messages (email_id, gmail_message_id, kind, sent_at) "
            "VALUES (?, 'x', 'spam', '2026-12-01T00:00:00Z')",
            (db.email_id_for(conn, "m1"),),
        )


def test_threads_without_a_saved_conversation(conn):
    add(conn, "m1")
    add(conn, "m2")
    db.save_message(conn, db.email_id_for(conn, "m1"), message("m1", MessageKind.SENT, 0))
    assert db.threads_without_conversation(conn) == {"thread-m2"}


def test_get_email(conn):
    add(conn)
    email_id = db.email_id_for(conn, "m1")
    assert db.get_email(conn, email_id).contact_email == "jane@acme.example"
    assert db.get_email(conn, email_id + 1) is None
    assert db.email_id_for(conn, "nope") is None


def test_last_sync_round_trip(conn):
    db.set_last_sync(conn, SENT)
    assert db.last_sync(conn) == SENT


def test_a_session_can_be_closed_on_another_thread(tmp_path):
    # FastAPI may run a dependency's setup and teardown on different threads.
    import threading

    cm = db.session(tmp_path / "test.db")
    conn = cm.__enter__()
    conn.execute("SELECT 1")
    errors = []

    def finish():
        try:
            cm.__exit__(None, None, None)
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=finish)
    worker.start()
    worker.join()
    assert errors == []
