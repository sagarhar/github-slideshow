"""Outgoing messages + message log.

Channels register a sender:  register_sender("whatsapp", async fn(peer, text, buttons, file_path) -> bool)
`notify_owner()` stores the message for the web app (channel 'web') and pushes it to every owner on every
enabled channel. Every in/out message is logged in the `messages` table via `log_message`.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable

from core.config import cfg
from core.db import execute, now_iso, q1

log = logging.getLogger("notify")

Sender = Callable[[str, str, "list[dict] | None", "str | None"], Awaitable[Any]]
_senders: dict[str, Sender] = {}


def register_sender(channel: str, fn: Sender) -> None:
    _senders[channel] = fn


def unregister_sender(channel: str) -> None:
    _senders.pop(channel, None)


def senders() -> dict[str, Sender]:
    return dict(_senders)


def log_message(channel: str, direction: str, peer: str | None, text: str | None, meta: dict | None = None) -> int:
    return execute(
        "INSERT INTO messages(channel,direction,peer,text,meta,created_at) VALUES(?,?,?,?,?,?)",
        (channel, direction, str(peer or ""), text or "",
         json.dumps(meta or {}, ensure_ascii=False, default=str), now_iso()))


def draft_buttons(draft_id: int) -> list[dict]:
    """Approve/Reject/Edit buttons; no Approve for checker_failed drafts (owner cannot approve those)."""
    status = None
    try:
        row = q1("SELECT status FROM drafts WHERE id=?", (draft_id,))
        status = row["status"] if row else None
    except Exception:  # noqa: BLE001
        pass
    if status in ("posted", "rejected", "expired", "undone"):
        return []
    btns = []
    if status != "checker_failed":
        btns.append({"id": f"approve:{draft_id}", "title": "✅ Approve"})
    btns.append({"id": f"reject:{draft_id}", "title": "❌ Reject"})
    btns.append({"id": f"edit:{draft_id}", "title": "✏️ Edit"})
    return btns


async def send(channel: str, peer: str, text: str, buttons: list[dict] | None = None,
               file_path: str | None = None, *, log: bool = True) -> bool:
    """Send via a registered channel sender. 'web' (or no sender) just logs. Never raises."""
    meta: dict[str, Any] = {}
    if buttons:
        meta["buttons"] = buttons
    if file_path:
        meta["file"] = str(file_path)
    ok = channel == "web"
    fn = _senders.get(channel)
    if fn is not None and channel != "web":
        try:
            res = await fn(peer, text, buttons, file_path)
            ok = res is not False
        except Exception as e:  # noqa: BLE001
            logging.getLogger("notify").warning("send %s -> %s failed: %s", channel, peer, e)
            meta["error"] = str(e)[:200]
            ok = False
    if log:
        log_message(channel, "out", peer, text, meta)
    return ok


def owner_peers() -> list[tuple[str, str]]:
    """[(channel, peer)] for every owner on enabled channels with a registered sender."""
    out: list[tuple[str, str]] = []
    if cfg("whatsapp.enabled", False) and "whatsapp" in _senders:
        for n in cfg("whatsapp.owner_numbers", []) or []:
            n = str(n)
            if n and "X" not in n.upper():
                out.append(("whatsapp", n))
    if cfg("telegram.enabled", False) and "telegram" in _senders:
        for uid in cfg("telegram.allowed_user_ids", []) or []:
            out.append(("telegram", str(uid)))
    return out


async def notify_owner(text: str, *, draft_id: int | None = None, file_path: str | None = None) -> int:
    """Store for web app + push to all owners. Returns messages.id of the web copy."""
    buttons = draft_buttons(draft_id) if draft_id else None
    meta: dict[str, Any] = {}
    if draft_id:
        meta["draft_id"] = draft_id
    if buttons:
        meta["buttons"] = buttons
    if file_path:
        meta["file"] = str(file_path)
    mid = log_message("web", "out", "owner", text, meta)
    for channel, peer in owner_peers():
        await send(channel, peer, text, buttons, file_path)
    return mid
