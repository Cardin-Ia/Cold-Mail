import re
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from tracker import db
from tracker.config import Mode, Settings
from tracker.main import create_app

NOW = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)  # 10 am Pacific
TODAY = date(2026, 12, 8)


def fixed_clock() -> datetime:
    return NOW


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, app_mode=Mode.DEMO, database_path=tmp_path / "real.db")
    with TestClient(create_app(settings, clock=fixed_clock)) as test_client:
        yield test_client


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "mode": "demo"}


def test_lists_emails_newest_first_with_follow_up_fields(client):
    body = client.get("/api/emails").json()
    emails = body["emails"]
    assert body["count"] == len(emails) > 20
    sent = [e["sent_at"] for e in emails]
    assert sent == sorted(sent, reverse=True)
    assert {"company", "contact_email", "sent_on", "status", "follow_up_on", "follow_up"} <= set(
        emails[0]
    )


@pytest.mark.parametrize("status", ["no_reply", "replied", "bounced"])
def test_filter_by_status(client, status):
    emails = client.get("/api/emails", params={"status": status}).json()["emails"]
    assert emails
    assert {e["status"] for e in emails} == {status}


def test_replied_and_bounced_emails_have_no_follow_up_date(client):
    for status in ("replied", "bounced"):
        for email in client.get("/api/emails", params={"status": status}).json()["emails"]:
            assert email["follow_up_on"] is None
            assert email["follow_up"] == "not_needed"


def test_unknown_status_is_rejected(client):
    assert client.get("/api/emails", params={"status": "ghosted"}).status_code == 422


def test_overlong_search_is_rejected(client):
    assert client.get("/api/emails", params={"q": "x" * 201}).status_code == 422


def test_search(client):
    everything = client.get("/api/emails").json()["emails"]
    company = everything[0]["company"]
    found = client.get("/api/emails", params={"q": company.lower()}).json()["emails"]
    assert found
    assert all(
        company.lower() in " ".join([e["company"], e["contact_email"], e["subject"]]).lower()
        or company.lower() in (e["contact_name"] or "").lower()
        for e in found
    )
    assert client.get("/api/emails", params={"q": "no such company"}).json()["count"] == 0


def test_filter_overdue_follow_ups(client):
    overdue = client.get("/api/emails", params={"follow_up": "overdue"}).json()["emails"]
    assert overdue
    assert all(e["status"] == "no_reply" for e in overdue)
    assert all(date.fromisoformat(e["follow_up_on"]) < TODAY for e in overdue)


def test_summary(client):
    summary = client.get("/api/summary").json()
    assert summary["today"] == "2026-12-08"
    assert summary["mode"] == "demo"
    assert summary["replies_today"]
    assert all(e["status"] == "replied" for e in summary["replies_today"])
    assert all(e["follow_up_on"] == "2026-12-08" for e in summary["due_today"])
    assert summary["overdue"]
    assert summary["total"] == client.get("/api/emails").json()["count"]


# --- Email detail -----------------------------------------------------------------


def first_email(client, **params):
    return client.get("/api/emails", params=params).json()["emails"][0]


def test_email_detail_shows_the_sent_email_and_the_reply(client):
    email = first_email(client, status="replied")
    detail = client.get(f"/api/emails/{email['id']}").json()

    assert {k: detail[k] for k in email} == email  # the same fields as in the list
    sent, reply = detail["messages"][:2]
    assert sent["kind"] == "sent"
    assert sent["sent_at"] == email["sent_at"]
    assert email["contact_email"] in sent["recipients"]
    assert sent["body"] and sent["quoted"] == ""
    assert reply["kind"] == "reply"
    assert reply["sent_at"] == email["status_changed_at"]
    assert email["contact_email"] in reply["sender"]
    assert reply["quoted"].startswith("On ")  # the quoted original is split off
    assert "wrote:" not in reply["body"]


def test_bounced_email_detail_has_the_bounce_notice(client):
    email = first_email(client, status="bounced")
    kinds = [m["kind"] for m in client.get(f"/api/emails/{email['id']}").json()["messages"]]
    assert kinds == ["sent", "bounce"]


def test_unknown_email_is_404(client):
    response = client.get("/api/emails/99999")
    assert response.status_code == 404
    assert client.get("/api/emails/not-a-number").status_code == 422


def test_api_responses_are_not_cached(client):
    assert client.get("/api/emails").headers["cache-control"] == "no-store"


def test_serves_the_front_end_with_security_headers(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


# --- Installing it as an app --------------------------------------------------------


def test_web_app_manifest_and_icons_are_served(client):
    response = client.get("/manifest.webmanifest")
    assert response.headers["content-type"] == "application/manifest+json"
    manifest = response.json()
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).headers["content-type"] == "image/png"
    assert client.get("/apple-touch-icon.png").status_code == 200
    page = client.get("/").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png">' in page


# --- The phone app (/my/): same page, data kept on the phone ---------------------------


def test_phone_page_has_every_element_the_shared_script_uses(client):
    """/my/index.html is a copy of index.html plus the phone bar: keep them in step."""
    ids = re.compile(r'\bid="([^"]+)"')
    main_ids = set(ids.findall(client.get("/").text))
    phone_page = client.get("/my/").text
    assert main_ids <= set(ids.findall(phone_page))
    # The phone module must come before app.js, which reads window.phoneApp.
    assert phone_page.index('src="/phone/main.js"') < phone_page.index('src="/app.js"')


def test_phone_app_installs_separately_from_the_demo(client):
    manifest = client.get("/my/manifest.webmanifest").json()
    assert (manifest["id"], manifest["start_url"]) == ("/my/", "/my/")
    assert manifest["scope"] == "/"  # sign-in (/auth/...) stays inside the app
    assert '<link rel="manifest" href="/my/manifest.webmanifest">' in client.get("/my/").text


def test_pages_may_only_call_this_server_and_the_gmail_api(client):
    csp = client.get("/my/").headers["content-security-policy"]
    assert "connect-src 'self' https://gmail.googleapis.com;" in csp
    assert csp.startswith("default-src 'self';")  # scripts only from this server
    assert "unsafe" not in csp


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/app.js",
        "/styles.css",
        "/manifest.webmanifest",
        "/my/",
        "/phone/main.js",
        "/privacy.html",
        "/terms.html",
    ],
)
def test_page_files_are_revalidated_so_an_installed_app_gets_updates(client, path):
    response = client.get(path)
    assert response.headers["cache-control"] == "no-cache"
    # Unchanged files cost a 304 with no body.
    again = client.get(path, headers={"If-None-Match": response.headers["etag"]})
    assert again.status_code == 304


def test_demo_has_no_last_sync_time(client):
    assert client.get("/api/summary").json()["last_synced_at"] is None


def test_demo_mode_never_touches_the_real_database(client, tmp_path):
    client.get("/api/emails")
    client.get("/api/summary")
    assert not (tmp_path / "real.db").exists()


# --- Real-data (gmail) mode -------------------------------------------------------


@pytest.fixture
def gmail_app(tmp_path):
    path = tmp_path / "real.db"
    with db.session(path) as conn:
        db.insert_email(
            conn,
            gmail_message_id="m1",
            gmail_thread_id="t1",
            company="Acme",
            contact_name="Jane Doe",
            contact_email="jane@acme.example",
            subject="Internship inquiry",
            sent_at=datetime(2026, 12, 1, 17, 0, tzinfo=UTC),
        )
        db.set_last_sync(conn, datetime(2026, 12, 8, 17, 30, tzinfo=UTC))
    settings = Settings(_env_file=None, app_mode=Mode.GMAIL, database_path=path)
    return create_app(settings, clock=fixed_clock)


def test_gmail_mode_summary_says_when_sync_last_ran(gmail_app):
    with TestClient(gmail_app, base_url="http://localhost:8000") as local:
        assert local.get("/api/summary").json()["last_synced_at"] == "2026-12-08T17:30:00Z"


def test_gmail_mode_detail_before_the_conversation_was_synced(gmail_app):
    with TestClient(gmail_app, base_url="http://localhost:8000") as local:
        (email,) = local.get("/api/emails").json()["emails"]
        detail = local.get(f"/api/emails/{email['id']}").json()
    assert detail["contact_email"] == "jane@acme.example"
    assert detail["messages"] == []  # the page says to run sync


def test_gmail_mode_reads_the_real_database_on_localhost(gmail_app):
    with TestClient(gmail_app, base_url="http://localhost:8000") as local:
        emails = local.get("/api/emails").json()["emails"]
    assert [e["contact_email"] for e in emails] == ["jane@acme.example"]
    assert emails[0]["follow_up"] == "due"  # sent Dec 1, today is Dec 8


def test_gmail_mode_answers_a_host_listed_in_allowed_hosts(tmp_path):
    settings = Settings(
        _env_file=None,
        app_mode=Mode.GMAIL,
        database_path=tmp_path / "real.db",
        allowed_hosts="my-laptop.tail1234.ts.net",
    )
    app = create_app(settings, clock=fixed_clock)
    with TestClient(app, base_url="https://my-laptop.tail1234.ts.net") as phone:
        assert phone.get("/api/emails").status_code == 200
    with TestClient(app, base_url="http://evil.example") as other:
        assert other.get("/api/emails").status_code == 400


@pytest.mark.parametrize("host", ["tracker.onrender.com", "192.168.1.20", "evil.example"])
def test_gmail_mode_refuses_requests_not_addressed_to_localhost(gmail_app, host):
    with TestClient(gmail_app, base_url=f"http://{host}") as remote:
        assert remote.get("/api/emails").status_code == 400


# --- A retired address -----------------------------------------------------------


def test_a_retired_address_redirects_every_page_to_the_new_one():
    new = "https://cold-email-tracker-wl5j.onrender.com"
    settings = Settings(_env_file=None, app_mode=Mode.DEMO, redirect_to=new + "/")
    with TestClient(create_app(settings), follow_redirects=False) as old:
        response = old.get("/my/?auth=ok")
        assert response.status_code == 308
        assert response.headers["location"] == f"{new}/my/?auth=ok"
        assert old.get("/").headers["location"] == f"{new}/"
        assert old.post("/auth/token").headers["location"] == f"{new}/auth/token"
        assert old.get("/api/health").status_code == 200  # Render's health check


def test_redirect_to_must_be_an_https_origin():
    with pytest.raises(ValueError):
        Settings(_env_file=None, redirect_to="cold-email-tracker-wl5j.onrender.com")
