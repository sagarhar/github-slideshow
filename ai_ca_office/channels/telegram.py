"""Telegram channel (optional) — long polling with httpx. Started only if telegram.enabled.

allowed_user_ids = owner (commands/approve); everyone else is treated like a party (party_followup).
Inline keyboard buttons approve:<id> / reject:<id> / edit:<id>.
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
from pathlib import Path
from typing import Any

import httpx

from agents.base import AgentResult, Context
from core import notify
from core.config import cfg

log = logging.getLogger("telegram")
CHANNEL = "telegram"
API = "https://api.telegram.org"


def _token() -> str:
    return str(cfg("telegram.bot_token", "") or "")


def allowed(user_id: Any) -> bool:
    return str(user_id) in {str(x) for x in (cfg("telegram.allowed_user_ids", []) or [])}


async def _api(method: str, *, data: dict | None = None, files: dict | None = None, timeout: float = 40) -> Any:
    """Single mock point for tests."""
    async with httpx.AsyncClient(timeout=timeout) as c:
        if files:
            r = await c.post(f"{API}/bot{_token()}/{method}", data=data, files=files)
        else:
            r = await c.post(f"{API}/bot{_token()}/{method}", json=data or {})
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"telegram {method}: {j.get('description')}")
    return j.get("result")


async def _download(file_id: str) -> tuple[bytes, str]:
    info = await _api("getFile", data={"file_id": file_id})
    fp = info["file_path"]
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.get(f"{API}/file/bot{_token()}/{fp}")
        r.raise_for_status()
    return r.content, fp


def _keyboard(buttons: list[dict] | None) -> dict | None:
    if not buttons:
        return None
    return {"inline_keyboard": [[{"text": b.get("title") or b["id"], "callback_data": str(b["id"])[:64]}
                                 for b in buttons]]}


async def sender(peer: str, text: str, buttons: list[dict] | None = None, file_path: str | None = None) -> bool:
    if not _token():
        return False
    if file_path and Path(file_path).exists():
        p = Path(file_path)
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        await _api("sendDocument", data={"chat_id": peer, "caption": (text or "")[:1000]},
                   files={"document": (p.name, p.read_bytes(), mime)}, timeout=120)
        if not buttons:
            return True
    data: dict[str, Any] = {"chat_id": peer, "text": (text or "…")[:4000]}
    kb = _keyboard(buttons)
    if kb:
        data["reply_markup"] = kb
    await _api("sendMessage", data=data)
    return True


def register() -> None:
    notify.register_sender(CHANNEL, sender)


async def reply_result(peer: str, res: AgentResult) -> None:
    text = res.text or ""
    if res.needs_input and res.needs_input not in text:
        text = (text + "\n" + res.needs_input).strip()
    pushed = (CHANNEL, str(peer)) in notify.owner_peers() and not (res.data or {}).get("resend_buttons")
    if text:
        await notify.send(CHANNEL, peer, text)
    if res.draft_ids and not pushed:  # else pipeline already pushed drafts with buttons via notify_owner
        try:
            from core import approval
            for did in res.draft_ids[:5]:
                d = approval.get_draft(did)
                if d:
                    await notify.send(CHANNEL, peer, approval.preview_text(d), notify.draft_buttons(did))
        except Exception as e:  # noqa: BLE001
            log.warning("preview failed: %s", e)
    for f in res.files[:3]:
        await notify.send(CHANNEL, peer, Path(f).name, None, f)


async def handle_update(upd: dict) -> None:
    from channels.whatsapp import inbox_dir, _safe  # shared folder logic
    cb = upd.get("callback_query")
    if cb:
        uid = str(cb["from"]["id"])
        chat = str((cb.get("message") or {}).get("chat", {}).get("id", uid))
        try:
            await _api("answerCallbackQuery", data={"callback_query_id": cb["id"]})
        except Exception:  # noqa: BLE001
            pass
        if not allowed(uid):
            return
        data = str(cb.get("data") or "")
        notify.log_message(CHANNEL, "in", chat, data, {"button": data})
        text = data.replace(":", " ", 1)
        from agents import office_manager
        res = await office_manager.handle(Context(actor=f"tg:{uid}", channel=CHANNEL, is_owner=True), text=text)
        await reply_result(chat, res)
        return

    msg = upd.get("message") or upd.get("edited_message")
    if not msg:
        return
    uid = str((msg.get("from") or {}).get("id"))
    chat = str(msg["chat"]["id"])
    owner = allowed(uid)
    text = msg.get("text") or msg.get("caption")
    file_path = mime = None
    audio = None
    media = None
    if msg.get("document"):
        media = msg["document"]
    elif msg.get("photo"):
        media = msg["photo"][-1]
        media = {**media, "mime_type": "image/jpeg", "file_name": f"photo_{media['file_unique_id']}.jpg"}
    elif msg.get("voice") or msg.get("audio"):
        media = msg.get("voice") or msg.get("audio")
    if media:
        content, fp = await _download(media["file_id"])
        mime = media.get("mime_type") or mimetypes.guess_type(fp)[0] or "application/octet-stream"
        name = _safe(media.get("file_name") or Path(fp).name)
        client_name = None
        if owner:
            from agents import office_manager
            cid = office_manager.get_active_client(f"tg:{uid}")
            c = next((x for x in office_manager.clients() if x["id"] == cid), None)
            client_name = c["name"] if c else None
        path = inbox_dir(client_name) / name
        path.write_bytes(content)
        file_path = str(path)
        if msg.get("voice") or msg.get("audio"):
            audio = (content, mime)
    notify.log_message(CHANNEL, "in", chat, text or "[file]", {"file": file_path} if file_path else {})
    try:
        if owner:
            from agents import office_manager
            ctx = Context(actor=f"tg:{uid}", channel=CHANNEL, is_owner=True)
            if audio:
                res = await office_manager.handle(ctx, audio=audio)
            else:
                res = await office_manager.handle(ctx, text=text, file_path=file_path, mime=mime)
            await reply_result(chat, res)
        else:
            from agents import party_followup
            res = await party_followup.on_incoming(f"tg:{uid}", text, file_path, mime)
            if res and res.text:
                await notify.send(CHANNEL, chat, res.text)
    except Exception as e:  # noqa: BLE001
        log.exception("telegram update failed")
        await notify.send(CHANNEL, chat, f"❌ Error: {str(e)[:150]}")


async def run_polling(stop: asyncio.Event | None = None) -> None:
    if not cfg("telegram.enabled", False) or not _token():
        return
    register()
    offset = 0
    log.info("telegram polling started")
    while not (stop and stop.is_set()):
        try:
            updates = await _api("getUpdates", data={"offset": offset, "timeout": 25,
                                                     "allowed_updates": ["message", "callback_query"]}, timeout=40)
            for u in updates or []:
                offset = max(offset, u["update_id"] + 1)
                asyncio.create_task(handle_update(u))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("telegram poll error: %s", e)
            await asyncio.sleep(5)
