"""Browser-only Google OpenID Connect; separate from Gmail and Android.

Use an authorization code with PKCE, a per-browser state cookie, and the
Google client library to validate the ID token. Never match by email.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

import httpx
from starlette.concurrency import run_in_threadpool

from .gmail_link import AUTH_URL, TOKEN_URL

COOKIE = "__Host-rafiq_google"
PREFIX = "web1."
TTL = 600
CALLBACK = "/oauth/gmail/callback"
MAX_FLOWS = 512


class Flow(NamedTuple):
    browser: str
    verifier: str
    nonce: str
    expires: float
    session_hash: str
    user_id: int | None


def _challenge(value: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).decode().rstrip("=")


def _verify(credential: str, audience: str) -> dict:
    from google.auth.transport.requests import Request
    from google.oauth2.id_token import verify_oauth2_token

    transport = Request()

    def bounded(*args, **kwargs):
        kwargs["timeout"] = 8
        return transport(*args, **kwargs)

    return verify_oauth2_token(credential, bounded, audience)


class GoogleWeb:
    def __init__(self, settings):
        self.s = settings
        self.flows: dict[str, Flow] = {}

    def redirect(self, hostname: str | None, scheme: str, request_port: int | None = None) -> str:
        # Accept only the server-configured HTTPS redirect on this exact host.
        # Never build a Google URL from a forwarded or user-supplied host.
        callback = self.s.google_web_redirect
        try:
            parts = urlsplit(callback)
            port = parts.port
        except ValueError:
            return ""
        if (not self.s.google_web_client_id or not self.s.google_web_client_secret or not hostname
                or scheme != "https" or parts.scheme != "https" or parts.hostname != hostname
                or parts.username or parts.password or (port or 443) != (request_port or 443)
                or parts.path != CALLBACK or parts.query or parts.fragment):
            return ""
        return callback

    def start(self, redirect: str, *, user_id=None, session_hash="") -> tuple[str, str] | None:
        now = time.monotonic()
        for state, flow in list(self.flows.items()):
            if flow.expires <= now:
                del self.flows[state]
        if len(self.flows) >= MAX_FLOWS:
            return None
        state = PREFIX + secrets.token_urlsafe(32)
        cookie = secrets.token_urlsafe(32)
        flow = Flow(_challenge(cookie), secrets.token_urlsafe(48), secrets.token_urlsafe(24), now + TTL,
                    session_hash, user_id)
        self.flows[state] = flow
        query = urlencode({"client_id": self.s.google_web_client_id, "redirect_uri": redirect,
                           "response_type": "code", "scope": "openid email", "state": state, "nonce": flow.nonce,
                           "code_challenge": _challenge(flow.verifier), "code_challenge_method": "S256",
                           "prompt": "select_account"})
        return f"{AUTH_URL}?{query}", cookie

    def take(self, state: str, cookie: str) -> Flow | None:
        flow = self.flows.get(state)
        if (not flow or not cookie or flow.expires <= time.monotonic()
                or not hmac.compare_digest(flow.browser, _challenge(cookie))):
            return None
        return self.flows.pop(state)

    async def identity(self, code: str, flow: Flow, redirect: str) -> tuple[str, str] | None:
        if not code or len(code) > 4096:
            return None
        try:
            async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
                response = await client.post(TOKEN_URL, data={"client_id": self.s.google_web_client_id,
                    "client_secret": self.s.google_web_client_secret, "code": code,
                    "grant_type": "authorization_code", "redirect_uri": redirect, "code_verifier": flow.verifier})
                response.raise_for_status()
                credential = response.json().get("id_token")
            if not isinstance(credential, str) or len(credential) > 16384:
                return None
            claims = await run_in_threadpool(_verify, credential, self.s.google_web_client_id)
        except (ValueError, TypeError, AttributeError, httpx.HTTPError):
            return None
        except Exception:
            # Never include provider responses, credentials or codes in logs.
            return None
        if claims.get("azp", self.s.google_web_client_id) != self.s.google_web_client_id:
            return None
        sub, email, nonce = (claims.get(k) for k in ("sub", "email", "nonce"))
        if (not isinstance(nonce, str) or nonce != flow.nonce or claims.get("email_verified") is not True
                or not isinstance(sub, str) or not re.fullmatch(r"[\x21-\x7E]{1,255}", sub)
                or not isinstance(email, str) or not re.fullmatch(r"[^\s\x00-\x1f@]+@[^\s\x00-\x1f@]+", email)
                or len(email) > 254):
            return None
        return sub, email
