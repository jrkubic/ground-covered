import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from groundcovered import auth, db
from groundcovered.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(home=tmp_path, client_id="12345", client_secret="shh")


@pytest.fixture
def conn(tmp_path):
    c = db.open_db(tmp_path / "t.db")
    yield c
    c.close()


def token_response(**over):
    body = {"token_type": "Bearer", "access_token": "acc-1", "refresh_token": "ref-1",
            "expires_at": 2_000_000_000, "expires_in": 21600,
            "athlete": {"id": 1234567, "firstname": "Test", "lastname": "Runner"}}
    body.update(over)
    return body


def test_authorize_url_has_scopes_and_redirect(settings):
    url = auth.authorize_url(settings, state="xyz")
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://www.strava.com/oauth/authorize?")
    assert q["client_id"] == ["12345"]
    assert q["redirect_uri"] == ["http://localhost:8000/auth/callback"]
    assert q["response_type"] == ["code"]
    assert q["scope"] == ["read,activity:read_all,profile:read_all"]
    assert q["state"] == ["xyz"]


def test_exchange_code_posts_form_and_parses(settings):
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["form"] = parse_qs(request.content.decode())
        return httpx.Response(200, json=token_response())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        creds = auth.exchange_code(http, settings, "the-code", scope="read,activity:read_all")
    assert seen["url"] == auth.TOKEN_URL
    assert seen["form"]["grant_type"] == ["authorization_code"]
    assert seen["form"]["code"] == ["the-code"]
    assert seen["form"]["client_secret"] == ["shh"]
    assert creds["access_token"] == "acc-1"
    assert creds["athlete_id"] == "1234567"
    assert creds["athlete_name"] == "Test Runner"
    assert creds["scope"] == "read,activity:read_all"


def test_exchange_code_error_raises(settings):
    handler = lambda r: httpx.Response(400, json={"message": "Bad Request"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(auth.AuthError):
            auth.exchange_code(http, settings, "bad")


def test_ensure_fresh_skips_valid_token(settings, conn):
    db.save_credentials(conn, {"access_token": "a", "refresh_token": "r", "expires_at": 10_000})
    calls = []
    with httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r))) as http:
        token = auth.ensure_fresh(conn, http, settings, now=1_000)
    assert token == "a" and calls == []


def test_ensure_fresh_refreshes_near_expiry(settings, conn):
    db.save_credentials(conn, {"access_token": "old", "refresh_token": "r0", "expires_at": 1_100,
                               "athlete_id": "1", "units": "imperial"})

    def handler(request):
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["refresh_token"] and form["refresh_token"] == ["r0"]
        return httpx.Response(200, json={"access_token": "new", "refresh_token": "r1", "expires_at": 99_999})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        token = auth.ensure_fresh(conn, http, settings, now=1_000)
    assert token == "new"
    saved = db.load_credentials(conn)
    assert saved["refresh_token"] == "r1" and saved["units"] == "imperial"


def test_ensure_fresh_without_credentials_raises(settings, conn):
    with httpx.Client(transport=httpx.MockTransport(lambda r: None)) as http:
        with pytest.raises(auth.NotAuthorized):
            auth.ensure_fresh(conn, http, settings)



def test_token_provider_reads_db_only_near_expiry(settings, conn):
    db.save_credentials(conn, {"access_token": "a", "refresh_token": "r", "expires_at": 10_000})
    calls = []
    now = [1_000.0]
    with httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r))) as http:
        tokens = auth.TokenProvider(conn, http, settings, clock=lambda: now[0])
        db.save_credentials(conn, {"access_token": "changed-behind-its-back"})
        assert tokens() == "changed-behind-its-back"
        db.save_credentials(conn, {"access_token": "later"})
        assert tokens() == "changed-behind-its-back"  # cached until close to expiry
    assert calls == []
