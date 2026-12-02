"""Strava OAuth: build the consent link, exchange the code, keep the token fresh.

Each person registers their own API app at https://www.strava.com/settings/api with the
callback domain ``localhost``; the id and secret live in ``~/.groundcovered/.env``.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from urllib.parse import urlencode

import httpx

from . import db
from .config import Settings

AUTHORIZE_URL = "https://www.strava.com/oauth/authorize"
TOKEN_URL = "https://www.strava.com/oauth/token"
SCOPES = "read,activity:read_all,profile:read_all"
REFRESH_MARGIN_S = 300


class AuthError(RuntimeError):
    """Strava rejected an OAuth request."""


class NotAuthorized(RuntimeError):
    """No stored credentials: run ``groundcovered setup`` or open /auth/login."""


def authorize_url(settings: Settings, state: str) -> str:
    params = {
        "client_id": settings.client_id,
        "redirect_uri": settings.redirect_uri,
        "response_type": "code",
        "approval_prompt": "auto",
        "scope": SCOPES,
        "state": state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _post_token(http: httpx.Client, settings: Settings, **form) -> dict:
    form.update(client_id=settings.client_id, client_secret=settings.client_secret)
    resp = http.post(TOKEN_URL, data=form, timeout=30)
    if resp.status_code != 200:
        raise AuthError(f"Strava token request failed ({resp.status_code}): {resp.text[:200]}")
    return resp.json()


def exchange_code(http: httpx.Client, settings: Settings, code: str, scope: str | None = None) -> dict:
    """Trade the one-time code from the callback for tokens."""
    body = _post_token(http, settings, code=code, grant_type="authorization_code")
    athlete = body.get("athlete") or {}
    name = " ".join(p for p in (athlete.get("firstname"), athlete.get("lastname")) if p)
    return {
        "access_token": body["access_token"],
        "refresh_token": body["refresh_token"],
        "expires_at": int(body["expires_at"]),
        "athlete_id": str(athlete["id"]) if "id" in athlete else None,
        "athlete_name": name or None,
        "scope": scope,
    }


def refresh(http: httpx.Client, settings: Settings, refresh_token: str) -> dict:
    body = _post_token(http, settings, refresh_token=refresh_token, grant_type="refresh_token")
    return {
        "access_token": body["access_token"],
        "refresh_token": body["refresh_token"],
        "expires_at": int(body["expires_at"]),
    }


class TokenProvider:
    """Thread-safe access token source for a sync: reads the database only near expiry."""

    def __init__(self, conn: sqlite3.Connection, http: httpx.Client, settings: Settings,
                 clock=time.time):
        self.conn, self.http, self.settings, self.clock = conn, http, settings, clock
        self.lock = threading.Lock()
        self.token: str | None = None
        self.expires_at = 0.0

    def __call__(self) -> str:
        with self.lock:
            if not self.token or self.expires_at - self.clock() <= REFRESH_MARGIN_S:
                self.token = ensure_fresh(self.conn, self.http, self.settings, now=self.clock())
                self.expires_at = (db.load_credentials(self.conn) or {}).get("expires_at") or 0
            return self.token


def ensure_fresh(conn: sqlite3.Connection, http: httpx.Client, settings: Settings,
                 now: float | None = None) -> str:
    """Return a valid access token, refreshing (and saving) it when close to expiry."""
    creds = db.load_credentials(conn)
    if not creds:
        raise NotAuthorized("Not connected to Strava yet. Run `groundcovered setup`.")
    now = time.time() if now is None else now
    if creds["expires_at"] - now > REFRESH_MARGIN_S:
        return creds["access_token"]
    fresh = refresh(http, settings, creds["refresh_token"])
    db.save_credentials(conn, fresh)
    return fresh["access_token"]
