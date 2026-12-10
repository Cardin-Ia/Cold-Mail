"""The phone app's sign-in helper, against a fake Google."""

from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tracker.config import Mode, Settings
from tracker.main import create_app
from tracker.phone_auth import SCOPE, GoogleError

ORIGIN = "https://tracker.example"
ME = "me@student.example"


class FakeGoogle:
    def __init__(self):
        self.account = ME
        self.scope = SCOPE
        self.refresh_error = None
        self.revoked = []
        self.refreshed_with = []

    def exchange_code(self, code, redirect_uri):
        assert redirect_uri == f"{ORIGIN}/auth/callback"
        if code != "good-code":
            raise GoogleError(400, "invalid_grant")
        return {"access_token": "access-1", "refresh_token": "refresh-1", "scope": self.scope}

    def refresh(self, refresh_token):
        self.refreshed_with.append(refresh_token)
        if self.refresh_error:
            raise GoogleError(400, self.refresh_error)
        return {"access_token": "access-2", "expires_in": 3599}

    def revoke(self, token):
        self.revoked.append(token)

    def profile_email(self, access_token):
        return self.account


def settings(**overrides):
    values = {
        "app_mode": Mode.DEMO,
        "public_url": ORIGIN,
        "phone_client_id": "client-id",
        "phone_client_secret": "client-secret",
        "phone_allowed_email": "Me@Student.example",
    } | overrides
    return Settings(_env_file=None, **values)


@pytest.fixture
def google():
    return FakeGoogle()


@pytest.fixture
def client(google):
    app = create_app(settings(), google=google)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as test_client:
        yield test_client


def sign_in(client, code="good-code"):
    start = client.get("/auth/start")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return client.get("/auth/callback", params={"state": state, "code": code})


def test_everything_is_404_until_configured():
    app = create_app(settings(phone_client_secret=""), google=FakeGoogle())
    with TestClient(app, base_url=ORIGIN) as unconfigured:
        assert unconfigured.get("/auth/start").status_code == 404
        assert unconfigured.post("/auth/token").status_code == 404


def test_start_asks_google_for_read_only_access_with_a_refresh_token(client):
    response = client.get("/auth/start")
    assert response.status_code == 303
    url = urlsplit(response.headers["location"])
    assert (url.netloc, url.path) == ("accounts.google.com", "/o/oauth2/v2/auth")
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert query["scope"] == SCOPE
    assert query["access_type"] == "offline"
    assert query["login_hint"] == ME  # the allowed address, lowercased
    assert query["redirect_uri"] == f"{ORIGIN}/auth/callback"
    cookie = response.headers["set-cookie"]
    assert f"oauth_state={query['state']}" in cookie
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie


def test_sign_in_then_get_access_tokens_without_signing_in_again(client, google):
    response = sign_in(client)
    assert response.headers["location"] == "/my/?auth=ok"
    cookie = [c for c in response.headers.get_list("set-cookie") if "gmail_refresh=" in c][0]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/auth" in cookie

    for _ in range(2):  # e.g. an hour later, and the next day
        token = client.post("/auth/token", headers={"Origin": ORIGIN})
        assert token.status_code == 200
        assert token.json() == {"access_token": "access-2", "expires_in": 3599}
        assert token.headers["cache-control"] == "no-store"
    assert google.refreshed_with == ["refresh-1", "refresh-1"]
    assert "refresh-1" not in token.text  # the refresh token never reaches JavaScript


def test_a_callback_without_the_matching_state_is_refused(client, google):
    client.get("/auth/start")
    response = client.get("/auth/callback", params={"state": "forged", "code": "good-code"})
    assert response.headers["location"] == "/my/?auth=expired"
    assert client.post("/auth/token").status_code == 401


def test_another_google_account_is_refused_and_its_token_revoked(client, google):
    google.account = "someone.else@example.com"
    response = sign_in(client)
    assert response.headers["location"] == "/my/?auth=wrong_account"
    assert "refresh-1" in google.revoked
    assert client.post("/auth/token").status_code == 401


def test_more_than_read_only_access_is_refused(client, google):
    google.scope = f"{SCOPE} https://www.googleapis.com/auth/gmail.modify"
    assert sign_in(client).headers["location"] == "/my/?auth=failed"
    assert "refresh-1" in google.revoked


def test_cancelling_on_googles_screen(client):
    start = client.get("/auth/start")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    response = client.get("/auth/callback", params={"state": state, "error": "access_denied"})
    assert response.headers["location"] == "/my/?auth=cancelled"


def test_an_expired_refresh_token_signs_you_out(client, google):
    sign_in(client)
    google.refresh_error = "invalid_grant"  # e.g. Google's 7-day limit for apps in Testing
    response = client.post("/auth/token")
    assert response.status_code == 401
    assert response.json() == {"detail": "signed_out"}
    assert "gmail_refresh=" in response.headers["set-cookie"]  # deleted
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_google_being_down_is_not_a_sign_out(client, google):
    sign_in(client)
    google.refresh_error = "backend_error"
    assert client.post("/auth/token").status_code == 502


def test_other_sites_cannot_ask_for_a_token(client):
    sign_in(client)
    assert client.post("/auth/token", headers={"Origin": "https://evil.example"}).status_code == 403


def test_logout_revokes_the_token_and_deletes_the_cookie(client, google):
    sign_in(client)
    response = client.post("/auth/logout", headers={"Origin": ORIGIN})
    assert response.status_code == 204
    assert google.revoked == ["refresh-1"]
    assert client.post("/auth/token").status_code == 401


def test_several_people_can_each_sign_in_on_their_own_phone(google):
    app = create_app(
        settings(phone_allowed_email=" Me@Student.example, friend@example.com "), google=google
    )
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as friends_phone:
        start = urlsplit(friends_phone.get("/auth/start").headers["location"])
        assert "login_hint" not in parse_qs(start.query)  # whose phone is this? unknown
        google.account = "friend@example.com"
        assert sign_in(friends_phone).headers["location"] == "/my/?auth=ok"
        google.account = "stranger@example.com"
        assert sign_in(friends_phone).headers["location"] == "/my/?auth=wrong_account"


def test_star_lets_any_google_account_sign_in(google):
    app = create_app(settings(phone_allowed_email="*"), google=google)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as anyones_phone:
        start = urlsplit(anyones_phone.get("/auth/start").headers["location"])
        assert "login_hint" not in parse_qs(start.query)
        google.account = "stranger@example.com"
        assert sign_in(anyones_phone).headers["location"] == "/my/?auth=ok"
        assert anyones_phone.post("/auth/token").status_code == 200
        # Still read-only, whoever it is.
        google.scope = f"{SCOPE} https://www.googleapis.com/auth/gmail.send"
        assert sign_in(anyones_phone).headers["location"] == "/my/?auth=failed"


def test_allowed_emails_are_checked():
    assert settings(phone_allowed_email="A@x.com, b@y.com").phone_allowed_emails == {
        "a@x.com",
        "b@y.com",
    }
    with pytest.raises(ValueError):
        settings(phone_allowed_email="me@x.com, not an email")
    with pytest.raises(ValueError):
        settings(phone_allowed_email="me@x.com, *")  # ambiguous: anyone, or a list?


@pytest.mark.parametrize(
    "value", ["http://tracker.example", "https://tracker.example/app", "tracker.example"]
)
def test_public_url_must_be_an_https_origin(value):
    with pytest.raises(ValueError):
        settings(public_url=value)
