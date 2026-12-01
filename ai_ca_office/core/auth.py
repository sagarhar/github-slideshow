"""Web PIN login + token auth for the PWA / REST API.

Login: POST /api/login {pin} -> random token saved in settings["web_tokens"] = {token: created_iso}.
Every /api call (except /api/login, /api/health) needs header `X-Auth-Token: <token>` or `?token=`.
"""
from __future__ import annotations

import hmac
import secrets
import time
from datetime import datetime, timedelta

from fastapi import HTTPException, Request

from core.config import cfg
from core.db import get_setting, now_iso, set_setting

TOKEN_DAYS = 30
MAX_FAILS = 5
LOCK_SECONDS = 60
_fails: dict[str, list[float]] = {}   # ip -> recent failure timestamps


def _tokens() -> dict[str, str]:
    t = get_setting("web_tokens", {}) or {}
    return t if isinstance(t, dict) else {}


def _locked(key: str) -> bool:
    now = time.time()
    recent = [t for t in _fails.get(key, []) if now - t < LOCK_SECONDS]
    _fails[key] = recent
    return len(recent) >= MAX_FAILS


def check_pin(pin: str | None) -> bool:
    expected = str(cfg("app.app_pin", "") or "")
    if not expected:
        return False
    return hmac.compare_digest(str(pin or "").strip().encode(), expected.encode())


def login(pin: str | None, client_key: str = "web") -> str | None:
    """Returns new token or None. Raises 429 after too many wrong PINs."""
    if _locked(client_key):
        raise HTTPException(status_code=429, detail="Bahut galat PIN — 1 minute baad try karein")
    if not check_pin(pin):
        _fails.setdefault(client_key, []).append(time.time())
        return None
    _fails.pop(client_key, None)
    token = secrets.token_urlsafe(32)
    tokens = _tokens()
    cutoff = (datetime.now() - timedelta(days=TOKEN_DAYS)).isoformat()
    tokens = {k: v for k, v in tokens.items() if v >= cutoff}
    tokens[token] = now_iso()
    set_setting("web_tokens", tokens)
    return token


def valid_token(token: str | None) -> bool:
    if not token:
        return False
    created = _tokens().get(token)
    if not created:
        return False
    try:
        return datetime.fromisoformat(created) > datetime.now() - timedelta(days=TOKEN_DAYS)
    except ValueError:
        return False


def logout(token: str | None) -> None:
    tokens = _tokens()
    if token and token in tokens:
        tokens.pop(token)
        set_setting("web_tokens", tokens)


async def require_auth(request: Request) -> str:
    """FastAPI dependency. Returns the token."""
    token = request.headers.get("X-Auth-Token") or request.query_params.get("token")
    if not valid_token(token):
        raise HTTPException(status_code=401, detail="Login required")
    return token
