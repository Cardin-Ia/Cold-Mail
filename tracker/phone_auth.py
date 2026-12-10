"""Sign-in helper for the phone app (/my/): Google OAuth with a refresh token.

The phone app reads Gmail directly from the phone and keeps the data there. What
it can't do alone is stay signed in: Google only gives long-lived refresh tokens
to a server that holds the OAuth client secret. These four endpoints are that
server, and nothing more:

  GET  /auth/start     send you to Google's consent screen (read-only Gmail)
  GET  /auth/callback  Google sends you back here; the refresh token is saved in
                       a cookie on your phone that page scripts can't read
  POST /auth/token     a fresh one-hour access token, made from that cookie
  POST /auth/logout    revoke the token at Google and delete the cookie

The server never stores tokens and never reads mail: its only Gmail call checks
which address signed in, and anything but PHONE_ALLOWED_EMAIL is revoked and
refused. Uses only the standard library, so the demo deploy needs nothing new.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from tracker.config import Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"

STATE_COOKIE = "oauth_state"
REFRESH_COOKIE = "gmail_refresh"
# How long the phone keeps the cookie. Google decides when the token itself stops
# working (7 days for apps in "Testing"); /auth/token then says to sign in again.
REFRESH_COOKIE_SECONDS = 180 * 24 * 3600
COOKIE_PATH = "/auth"  # the cookie is only ever sent to these endpoints
APP_PATH = "/my/"


class GoogleError(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(f"Google answered {status}: {error}")
        self.status = status
        self.error = error  # e.g. "invalid_grant": the refresh token no longer works


class Google(Protocol):
    """The four calls to Google this module makes. Tests pass a fake."""

    def exchange_code(self, code: str, redirect_uri: str) -> dict: ...
    def refresh(self, refresh_token: str) -> dict: ...
    def revoke(self, token: str) -> None: ...
    def profile_email(self, access_token: str) -> str: ...


class GoogleOAuth:
    """Google's OAuth and Gmail profile endpoints, with urllib from the standard library."""

    def __init__(self, client_id: str, client_secret: str, timeout: float = 15) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        return self._post(
            TOKEN_URL,
            {
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )

    def refresh(self, refresh_token: str) -> dict:
        return self._post(
            TOKEN_URL,
            {
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
            },
        )

    def revoke(self, token: str) -> None:
        self._post(REVOKE_URL, {"token": token})

    def profile_email(self, access_token: str) -> str:
        request = urllib.request.Request(
            PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"}
        )
        return self._send(request)["emailAddress"]

    def _post(self, url: str, form: dict) -> dict:
        body = urllib.parse.urlencode(form).encode()
        request = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        return self._send(request)

    def _send(self, request: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read().decode()).get("error", "")
            except ValueError:
                error = ""
            if isinstance(error, dict):  # Gmail errors nest it: {"error": {"status": ...}}
                error = error.get("status", "")
            raise GoogleError(exc.code, str(error)) from None
        return json.loads(text) if text else {}


def make_router(settings: Settings, google: Google | None = None) -> APIRouter:
    """The /auth endpoints. They answer 404 until the PHONE_* settings are filled in."""
    router = APIRouter(prefix="/auth", include_in_schema=False)
    redirect_uri = f"{settings.public_url}/auth/callback"
    allowed = settings.phone_allowed_emails

    def may_sign_in(email: str) -> bool:
        if not email:
            return False
        return settings.phone_open_to_anyone or email in allowed

    def client() -> Google:
        if not settings.phone_enabled:
            raise HTTPException(status_code=404)
        if google is not None:
            return google
        secret = settings.phone_client_secret.get_secret_value()
        return GoogleOAuth(settings.phone_client_id, secret)

    def set_cookie(response: Response, name: str, value: str, max_age: int, same_site: str):
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            path=COOKIE_PATH,
            secure=True,  # HTTPS only
            httponly=True,  # invisible to JavaScript, so a script bug can't leak it
            samesite=same_site,
        )

    def back_to_app(outcome: str) -> RedirectResponse:
        return RedirectResponse(f"{APP_PATH}?auth={outcome}", status_code=303)

    @router.get("/start")
    def start() -> RedirectResponse:
        client()
        # A random value checked on the way back, so another site can't trick your
        # phone into finishing a sign-in that someone else started (login CSRF).
        state = secrets.token_urlsafe(32)
        query = urllib.parse.urlencode(
            {
                "client_id": settings.phone_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": SCOPE,
                "access_type": "offline",  # ask for a refresh token
                "prompt": "consent",  # Google only sends one on the consent screen
                "state": state,
            }
            # With one allowed account, Google can preselect it.
            | ({"login_hint": next(iter(allowed))} if len(allowed) == 1 else {})
        )
        response = RedirectResponse(f"{AUTH_URL}?{query}", status_code=303)
        # Lax, not Strict: it must come back on the redirect from accounts.google.com.
        set_cookie(response, STATE_COOKIE, state, max_age=600, same_site="lax")
        return response

    @router.get("/callback")
    def callback(
        request: Request, state: str = "", code: str = "", error: str = ""
    ) -> RedirectResponse:
        google = client()
        expected = request.cookies.get(STATE_COOKIE, "")
        if not expected or not secrets.compare_digest(state, expected):
            return back_to_app("expired")
        if error or not code:
            return back_to_app("cancelled")
        try:
            tokens = google.exchange_code(code, redirect_uri)
        except GoogleError:
            return back_to_app("failed")

        refresh_token = tokens.get("refresh_token", "")
        granted = set(tokens.get("scope", "").split())
        try:
            email = google.profile_email(tokens["access_token"]).lower()
        except (GoogleError, KeyError):
            email = ""
        if not refresh_token or granted != {SCOPE} or not may_sign_in(email):
            # Someone else's account, or more access than read-only: undo it.
            for token in (refresh_token, tokens.get("access_token", "")):
                if token:
                    with contextlib.suppress(GoogleError):
                        google.revoke(token)
            return back_to_app("wrong_account" if email and not may_sign_in(email) else "failed")

        response = back_to_app("ok")
        response.delete_cookie(STATE_COOKIE, path=COOKIE_PATH)
        set_cookie(response, REFRESH_COOKIE, refresh_token, REFRESH_COOKIE_SECONDS, "strict")
        return response

    def same_origin(request: Request) -> None:
        # Browsers send Origin with POSTs. The SameSite=Strict cookie already keeps
        # other sites out; this is a second check.
        origin = request.headers.get("origin")
        if origin is not None and origin != settings.public_url:
            raise HTTPException(status_code=403, detail="cross-origin request")

    def signed_out() -> JSONResponse:
        response = JSONResponse({"detail": "signed_out"}, status_code=401)
        response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH, secure=True, httponly=True)
        return response

    @router.post("/token")
    def token(request: Request) -> JSONResponse:
        google = client()
        same_origin(request)
        refresh_token = request.cookies.get(REFRESH_COOKIE)
        if not refresh_token:
            return signed_out()
        try:
            tokens = google.refresh(refresh_token)
        except GoogleError as exc:
            if exc.error == "invalid_grant":  # expired or revoked: sign in again
                return signed_out()
            raise HTTPException(status_code=502, detail="Google is unavailable") from None
        response = JSONResponse(
            {"access_token": tokens["access_token"], "expires_in": tokens.get("expires_in", 3600)}
        )
        if tokens.get("refresh_token"):  # Google may hand out a replacement
            set_cookie(
                response, REFRESH_COOKIE, tokens["refresh_token"], REFRESH_COOKIE_SECONDS, "strict"
            )
        return response

    @router.post("/logout", status_code=204)
    def logout(request: Request) -> Response:
        google = client()
        same_origin(request)
        refresh_token = request.cookies.get(REFRESH_COOKIE)
        if refresh_token:
            with contextlib.suppress(GoogleError):  # already invalid is fine
                google.revoke(refresh_token)
        response = Response(status_code=204)
        response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH, secure=True, httponly=True)
        return response

    return router
