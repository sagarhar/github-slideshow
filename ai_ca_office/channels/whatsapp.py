"""WhatsApp channel — Meta WhatsApp Cloud API (Graph v21.0).

Webhook (mounted at /webhook/whatsapp):
  GET  ?hub.mode=subscribe&hub.verify_token=..&hub.challenge=..  -> challenge
  POST messages (X-Hub-Signature-256 checked when whatsapp.app_secret is set) -> 200 at once, work in background.
Owner numbers -> agents.office_manager.handle(ctx is_owner=True); everyone else -> agents.party_followup.on_incoming.
All network calls go through `_graph()` so tests can monkeypatch it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import re
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import PlainTextResponse

from agents.base import AgentResult, Context
from core import notify
from core.config import cfg, data_dir
from core.db import q1

log = logging.getLogger("whatsapp")
GRAPH = "https://graph.facebook.com/v21.0"
CHANNEL = "whatsapp"
router = APIRouter()
_seen: "OrderedDict[str, None]" = OrderedDict()   # message-id dedupe (Meta retries webhooks)


# ------------------------------------------------------------------ helpers
def normalize_phone(p: Any) -> str:
    s = re.sub(r"\D", "", str(p or ""))
    s = s.lstrip("0") if len(s) == 11 and s.startswith("0") else s
    if len(s) == 10:
        s = "91" + s
    return s


def owner_numbers() -> set[str]:
    return {normalize_phone(n) for n in (cfg("whatsapp.owner_numbers", []) or []) if normalize_phone(n)}


def is_owner(phone: str) -> bool:
    return normalize_phone(phone) in owner_numbers()


def fy_for(d: date | None = None) -> str:
    d = d or date.today()
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{str(start + 1)[2:]}"


def _safe(name: str) -> str:
    name = re.sub(r"[^\w.\- ]+", "_", str(name or "")).strip(" .")
    return name[:80] or "file"


def inbox_dir(client_name: str | None, d: date | None = None) -> Path:
    d = d or date.today()
    p = data_dir() / "clients" / _safe(client_name or "_inbox") / fy_for(d) / d.strftime("%Y-%m")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _client_for_sender(phone: str, owner: bool) -> str | None:
    if owner:
        from agents import office_manager
        cid = office_manager.get_active_client(phone)
        if cid is None:
            rows = office_manager.clients()
            cid = rows[0]["id"] if len(rows) == 1 else None
        c = q1("SELECT name FROM clients WHERE id=?", (cid,)) if cid else None
        return c["name"] if c else None
    row = q1("SELECT c.name FROM parties p JOIN clients c ON c.id=p.client_id WHERE p.phone=? ORDER BY p.id DESC LIMIT 1",
             (phone,))
    if not row:
        row = q1("SELECT name FROM clients WHERE whatsapp=?", (phone,))
    return row["name"] if row else None


def verify_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1].strip())


def _configured() -> bool:
    return bool(cfg("whatsapp.access_token") and cfg("whatsapp.phone_number_id"))


# ------------------------------------------------------------------ graph API (single mock point)
async def _graph(method: str, path_or_url: str, *, json_body: dict | None = None, files: dict | None = None,
                 data: dict | None = None, raw: bool = False, timeout: float = 30) -> Any:
    url = path_or_url if path_or_url.startswith("http") else f"{GRAPH}/{path_or_url.lstrip('/')}"
    headers = {"Authorization": f"Bearer {cfg('whatsapp.access_token', '')}"}
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.request(method, url, headers=headers, json=json_body, files=files, data=data)
    if r.status_code >= 400:
        raise RuntimeError(f"WhatsApp API {r.status_code}: {r.text[:300]}")
    return r.content if raw else r.json()


async def _send_payload(to: str, payload: dict) -> bool:
    if not _configured():
        log.info("whatsapp not configured; would send to %s: %s", to, str(payload)[:200])
        return False
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": normalize_phone(to), **payload}
    await _graph("POST", f"{cfg('whatsapp.phone_number_id')}/messages", json_body=body)
    return True


async def send_text(to: str, text: str) -> bool:
    text = text or "…"
    ok = True
    for i in range(0, len(text), 4000):  # WA text limit 4096
        ok = await _send_payload(to, {"type": "text", "text": {"preview_url": False, "body": text[i:i + 4000]}}) and ok
    return ok


async def send_buttons(to: str, text: str, buttons: list[dict]) -> bool:
    btns = [{"type": "reply", "reply": {"id": str(b["id"])[:256], "title": str(b.get("title") or b["id"])[:20]}}
            for b in (buttons or [])[:3]]
    if not btns:
        return await send_text(to, text)
    body = text or "…"
    if len(body) > 1024:
        await send_text(to, body)
        body = body[:1000].rsplit("\n", 1)[0] + "\n…"
    return await _send_payload(to, {"type": "interactive", "interactive": {
        "type": "button", "body": {"text": body}, "action": {"buttons": btns}}})


async def send_document(to: str, file_path: str, caption: str = "") -> bool:
    p = Path(file_path)
    if not _configured() or not p.exists():
        return False
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    up = await _graph("POST", f"{cfg('whatsapp.phone_number_id')}/media",
                      files={"file": (p.name, p.read_bytes(), mime)},
                      data={"messaging_product": "whatsapp", "type": mime}, timeout=60)
    media_id = up.get("id") if isinstance(up, dict) else None
    if not media_id:
        return False
    doc = {"id": media_id, "filename": p.name}
    if caption:
        doc["caption"] = caption[:1024]
    return await _send_payload(to, {"type": "document", "document": doc})


async def mark_read(message_id: str) -> None:
    if not _configured() or not message_id:
        return
    try:
        await _graph("POST", f"{cfg('whatsapp.phone_number_id')}/messages",
                     json_body={"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
    except Exception as e:  # noqa: BLE001
        log.debug("mark read failed: %s", e)


async def download_media(media_id: str) -> tuple[bytes, str, str | None]:
    """-> (bytes, mime, filename?)"""
    info = await _graph("GET", media_id)
    url = info.get("url")
    if not url:
        raise RuntimeError("media url missing")
    content = await _graph("GET", url, raw=True, timeout=120)
    return content, info.get("mime_type") or "application/octet-stream", None


async def sender(peer: str, text: str, buttons: list[dict] | None = None, file_path: str | None = None) -> bool:
    """notify.register_sender("whatsapp", sender)"""
    ok = True
    if file_path:
        ok = await send_document(peer, file_path, caption="" if (text and len(text) > 200) else text) and ok
        if text and len(text) <= 200 and not buttons:
            return ok
    if buttons:
        return await send_buttons(peer, text, buttons) and ok
    if text:
        ok = await send_text(peer, text) and ok
    return ok


def register() -> None:
    notify.register_sender(CHANNEL, sender)


register()


# ------------------------------------------------------------------ replying
async def reply_result(to: str, res: AgentResult) -> None:
    """Send an AgentResult back: text (+needs_input), draft previews with buttons, files."""
    text = res.text or ""
    if res.needs_input and res.needs_input not in text:
        text = (text + "\n" + res.needs_input).strip()
    previews: list[tuple[int, str]] = []
    if res.draft_ids:
        try:
            from core import approval
            for did in res.draft_ids[:5]:
                d = approval.get_draft(did)
                if d:
                    previews.append((did, approval.preview_text(d)))
        except Exception as e:  # noqa: BLE001
            log.warning("preview failed: %s", e)
    # pipeline already pushed each new draft (with buttons) to every owner via notify_owner -> no duplicates
    if any(ch == CHANNEL and normalize_phone(p) == normalize_phone(to) for ch, p in notify.owner_peers()) and not (res.data or {}).get("resend_buttons"):
        if text and any(text.strip() == p.strip() for _d, p in previews):
            text = ""
        previews = []
    if text:
        await notify.send(CHANNEL, to, text)
    for did, prev in previews:
        await notify.send(CHANNEL, to, prev, notify.draft_buttons(did))
    for f in res.files[:3]:
        await notify.send(CHANNEL, to, Path(f).name, None, f)


# ------------------------------------------------------------------ incoming processing
def _ext_for(mime: str, filename: str | None) -> str:
    if filename and "." in filename:
        return ""
    ext = mimetypes.guess_extension((mime or "").split(";")[0].strip()) or ""
    return {".oga": ".ogg", ".jpe": ".jpg"}.get(ext, ext)


async def _save_media(media: dict, phone: str, owner: bool, kind: str) -> tuple[str, str, bytes]:
    content, mime, _ = await download_media(media["id"])
    mime = media.get("mime_type") or mime
    fname = media.get("filename") or f"{kind}_{media['id']}"
    fname = _safe(fname) + _ext_for(mime, media.get("filename"))
    folder = inbox_dir(_client_for_sender(phone, owner))
    path = folder / fname
    n = 1
    while path.exists():
        path = folder / f"{path.stem.split('__')[0]}__{n}{path.suffix}"
        n += 1
    path.write_bytes(content)
    return str(path), mime, content


async def process_message(msg: dict, contact_name: str | None = None) -> None:
    phone = normalize_phone(msg.get("from"))
    mtype = msg.get("type")
    owner = is_owner(phone)
    text: str | None = None
    file_path = mime = None
    audio: tuple[bytes, str] | None = None
    meta: dict[str, Any] = {"wa_id": msg.get("id"), "type": mtype}
    if contact_name:
        meta["name"] = contact_name
    try:
        if mtype == "text":
            text = (msg.get("text") or {}).get("body", "")
        elif mtype == "interactive":
            inter = msg.get("interactive") or {}
            rep = inter.get("button_reply") or inter.get("list_reply") or {}
            bid = str(rep.get("id") or "")
            meta["button"] = bid
            m = re.match(r"^(approve|reject|edit):(\d+)$", bid)
            text = f"{m.group(1)} {m.group(2)}" if m else (rep.get("title") or bid)
        elif mtype == "button":   # template quick-reply
            text = (msg.get("button") or {}).get("payload") or (msg.get("button") or {}).get("text")
            m = re.match(r"^(approve|reject|edit):(\d+)$", text or "")
            if m:
                text = f"{m.group(1)} {m.group(2)}"
        elif mtype in ("document", "image", "audio", "video", "voice", "sticker"):
            media = msg.get(mtype) or {}
            if mtype == "sticker":
                return
            file_path, mime, content = await _save_media(media, phone, owner, mtype)
            meta["file"] = file_path
            text = media.get("caption")
            if mtype in ("audio", "voice"):
                audio = (content, mime)
        else:
            notify.log_message(CHANNEL, "in", phone, f"[{mtype}]", meta)
            await notify.send(CHANNEL, phone, "🙏 Ye message type abhi support nahi hai — text, bill (PDF/photo) ya voice bhejein.")
            return
        notify.log_message(CHANNEL, "in", phone, text or (f"[{mtype}]"), meta)
        await mark_read(msg.get("id", ""))

        if owner:
            from agents import office_manager
            ctx = Context(actor=phone, channel=CHANNEL, client_id=None, is_owner=True,
                          extra={"name": contact_name} if contact_name else {})
            if audio is not None:
                res = await office_manager.handle(ctx, audio=audio)
            elif file_path:
                res = await office_manager.handle(ctx, text=text, file_path=file_path, mime=mime)
            else:
                res = await office_manager.handle(ctx, text=text)
            await reply_result(phone, res)
        else:
            from agents import party_followup
            res = await party_followup.on_incoming(phone, text, file_path, mime)
            if res and (res.text or res.needs_input):
                await reply_result(phone, AgentResult(ok=res.ok, text=res.text, needs_input=res.needs_input))
    except Exception as e:  # noqa: BLE001
        log.exception("whatsapp message failed")
        try:
            await notify.send(CHANNEL, phone, "❌ Message process nahi hua, thodi der baad try karein." if owner
                              else "🙏 Message mil gaya, team jaldi dekhegi.")
            if owner:
                notify.log_message("web", "out", "owner", f"❌ WhatsApp error: {str(e)[:200]}", {})
        except Exception:  # noqa: BLE001
            pass


def _seen_before(mid: str | None) -> bool:
    if not mid:
        return False
    if mid in _seen:
        return True
    _seen[mid] = None
    while len(_seen) > 500:
        _seen.popitem(last=False)
    return False


# ------------------------------------------------------------------ webhook routes
@router.get("")
@router.get("/")
async def verify(request: Request):
    qp = request.query_params
    if qp.get("hub.mode") == "subscribe" and qp.get("hub.verify_token") \
            and hmac.compare_digest(str(qp.get("hub.verify_token")), str(cfg("whatsapp.verify_token", "") or "")):
        return PlainTextResponse(qp.get("hub.challenge", ""))
    raise HTTPException(status_code=403, detail="verify token mismatch")


@router.post("")
@router.post("/")
async def receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    secret = cfg("whatsapp.app_secret", "") or ""
    if secret and not verify_signature(body, request.headers.get("X-Hub-Signature-256"), secret):
        raise HTTPException(status_code=403, detail="bad signature")
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="bad json")
    count = 0
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value") or {}
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts", []) or []}
            for msg in value.get("messages", []) or []:
                if _seen_before(msg.get("id")):
                    continue
                background.add_task(process_message, msg, names.get(msg.get("from")))
                count += 1
    return {"ok": True, "received": count}
