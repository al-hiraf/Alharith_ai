"""Rafiq browser Google session and link behavior; no real account or network."""
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from harith.google_web import GoogleWeb, COOKIE as GCOOKIE
from harith.security import create_user
from harith.web import COOKIE, create_app

BASE = "https://rafiq.example"
CB = "/oauth/gmail/callback"
START = "/api/public/google/web/start"
STATUS = "/api/google/web/status"
HDR = {"X-Harith": "1"}


@pytest.fixture
def client(app, monkeypatch):
    app.s.google_web_client_id = "test-client"
    app.s.google_web_client_secret = "test-not-real"
    app.s.google_web_redirect = BASE + CB

    async def identity(self, code, flow, redirect):
        assert redirect == BASE + CB
        return {"known": ("subject1", "demo@example.com"),
                "new-email": ("subject1", "renamed@example.com"),
                "same-email": ("other-subject", "demo@example.com")}.get(code)

    monkeypatch.setattr(GoogleWeb, "identity", identity)
    with TestClient(create_app(app, manage_lifecycle=False), base_url=BASE, headers=HDR) as c:
        yield c


def password_login(c, username="mohand", password="password123"):
    assert c.post("/api/login", json={"username": username, "password": password}).status_code == 200


def start(c, **kwargs):
    r = c.post(START, json=kwargs)
    assert r.status_code == 200, r.text
    url = urlsplit(r.json()["url"])
    assert url.hostname == "accounts.google.com"
    assert "secure" in r.headers["set-cookie"].lower()
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=lax" in r.headers["set-cookie"].lower()
    q = parse_qs(url.query)
    assert q["scope"] == ["openid email"]
    assert q["code_challenge_method"] == ["S256"] and q["nonce"] and q["code_challenge"]
    assert q["redirect_uri"] == [BASE + CB]
    return q["state"][0]


def callback(c, state, code="known", **kwargs):
    return c.get(CB, params={"state": state, "code": code, **kwargs}, follow_redirects=False)


def test_disabled_without_config_or_correct_host(app, client):
    assert client.get("/api/setup-state").json()["google_web"] is True
    assert client.post("https://other.example" + START, json={}).status_code == 503
    assert client.post("http://rafiq.example" + START, json={}).status_code == 503
    app.s.google_web_client_secret = ""
    assert client.get("/api/setup-state").json()["google_web"] is False
    assert client.post(START, json={}).status_code == 503


def test_link_then_login_by_subject_without_mail_access(app, user, client):
    password_login(client)
    state = start(client, link=True, password="password123")
    linked = callback(client, state)
    assert linked.status_code == 303 and linked.headers["location"] == "/?google=linked#settings"
    assert linked.headers["cache-control"] == "no-store"
    assert client.get(STATUS).json()["email"] == "demo@example.com"
    assert not app.db.one("SELECT 1 FROM gmail_links") and not app.db.one("SELECT 1 FROM api_tokens")
    assert client.post("/api/logout", json={}).status_code == 200
    assert client.get("/api/me").status_code == 401
    r = callback(client, start(client), code="new-email")
    assert r.headers["location"] == "/?google=signed-in"
    cookie = next(v for v in r.headers.get_list("set-cookie") if v.startswith(COOKIE + "="))
    assert all(flag in cookie.lower() for flag in ("secure", "httponly", "samesite=strict"))
    assert client.get("/api/me").json()["user"]["id"] == user["id"]
    client.post("/api/logout", json={})
    assert callback(client, start(client), code="same-email").headers["location"] == "/?google=unlinked"
    assert client.get("/api/me").status_code == 401


def test_state_bound_to_browser_single_use_and_revoked_session(app, client):
    password_login(client)
    state = start(client, link=True, password="password123")
    with TestClient(create_app(app, manage_lifecycle=False), base_url=BASE) as untrusted:
        assert callback(untrusted, state).headers["location"] == "/?google=expired"
    cookie = client.cookies.get(GCOOKIE)
    client.cookies.set(GCOOKIE, "wrong", domain="rafiq.example", path="/")
    assert callback(client, state).headers["location"] == "/?google=expired"
    client.cookies.set(GCOOKIE, cookie, domain="rafiq.example", path="/")
    assert callback(client, state).headers["location"] == "/?google=linked#settings"
    client.cookies.set(GCOOKIE, cookie, domain="rafiq.example", path="/")
    assert callback(client, state).headers["location"] == "/?google=expired"
    assert app.db.one("SELECT count(*) n FROM google_web_links")["n"] == 1
    assert client.post("/api/google/web/unlink", json={"password": "password123"}).status_code == 200
    state = start(client, link=True, password="password123")
    client.post("/api/logout", json={})
    assert callback(client, state).headers["location"] == "/?google=expired"
    assert not app.db.one("SELECT 1 FROM google_web_links")


def test_csrf_wrong_password_duplicate_and_cancel(app, client):
    client.headers.pop("X-Harith")
    assert client.post(START, json={}).status_code == 403
    client.headers.update(HDR)
    assert client.post(START, json={"link": True, "password": "password123"}).status_code == 401
    password_login(client)
    assert client.post(START, json={"link": True, "password": "wrong"}).status_code == 403
    assert callback(client, start(client, link=True, password="password123"), error="access_denied").headers["location"] == "/?google=cancelled#settings"
    assert not app.db.one("SELECT 1 FROM google_web_links")
    callback(client, start(client, link=True, password="password123"))
    assert client.post("/api/google/web/unlink", json={"password": "wrong"}).status_code == 403
    second = create_user(app.db, "other-user", "fake-pass-7890")
    password_login(client, "other-user", "fake-pass-7890")
    assert callback(client, start(client, link=True, password="fake-pass-7890")).headers["location"] == "/?google=conflict#settings"
    assert not app.db.one("SELECT 1 FROM google_web_links WHERE user_id=?", (second,))


def test_no_google_for_disabled_or_temporary_password(app, user, client):
    password_login(client)
    app.db.set_setting(user["id"], "password_change_required", True)
    assert client.post(START, json={"link": True, "password": "password123"}).status_code == 403
    app.db.set_setting(user["id"], "password_change_required", False)
    callback(client, start(client, link=True, password="password123"))
    client.post("/api/logout", json={})
    app.db.execute("UPDATE users SET disabled=1 WHERE id=?", (user["id"],))
    assert callback(client, start(client)).headers["location"] == "/?google=unlinked"
    assert client.get("/api/me").status_code == 401


def test_render_tls_proxy_requires_platform_and_exact_host(client, monkeypatch):
    forwarded = {"X-Forwarded-Proto": "https"}
    assert client.get("http://rafiq.example/api/setup-state", headers=forwarded).json()["google_web"] is False
    monkeypatch.setenv("RENDER", "true")
    assert client.get("http://rafiq.example/api/setup-state", headers=forwarded).json()["google_web"] is True
    assert client.get("http://other.example/api/setup-state", headers=forwarded).json()["google_web"] is False
    assert client.get("http://rafiq.example/api/setup-state", headers={"X-Forwarded-Proto": "https,http"}).json()["google_web"] is False
