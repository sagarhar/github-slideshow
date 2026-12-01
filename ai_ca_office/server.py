"""FastAPI app — REST API for the PWA + WhatsApp webhook + static PWA files.

Run via `python main.py` (or `uvicorn server:app`). API contract: CONTRACTS.md -> REST API table.
Other modules are imported lazily inside endpoints so the server boots even if one is missing.
"""
from __future__ import annotations

import copy
import importlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from agents.base import AgentResult, Context
from core import auth, notify
from core.config import BASE_DIR, cfg, data_dir, load_config
from core.db import audit, execute, init_db, now_iso, q, q1

VERSION = "1.0.0"
STATIC_DIR = BASE_DIR / "web" / "static"
log = logging.getLogger("server")

SECRET_PATHS = [
    "app.app_pin", "app.secret_key", "whatsapp.access_token", "whatsapp.app_secret", "whatsapp.verify_token",
    "telegram.bot_token", "ai.keys.groq", "ai.keys.gemini", "ai.keys.openrouter", "ai.keys.huggingface",
]


def _mod(name: str):
    try:
        return importlib.import_module(name)
    except ImportError as e:
        raise HTTPException(status_code=503, detail=f"module {name} not available: {e}")


def _startup() -> None:
    init_db()
    try:
        from channels import whatsapp
        whatsapp.register()
    except Exception as e:  # noqa: BLE001
        log.warning("whatsapp sender not registered: %s", e)
    try:
        pf = importlib.import_module("agents.party_followup")
        if hasattr(pf, "seed_templates"):
            pf.seed_templates()
    except Exception as e:  # noqa: BLE001
        log.info("templates not seeded: %s", e)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _startup()
    yield


app = FastAPI(title="AI CA Office", version=VERSION, lifespan=lifespan)
public = APIRouter(prefix="/api")
api = APIRouter(prefix="/api", dependencies=[Depends(auth.require_auth)])


# ------------------------------------------------------------------ helpers
def _ar(r: Any) -> dict:
    if isinstance(r, AgentResult):
        return r.to_dict()
    if isinstance(r, dict):
        return r
    return AgentResult(ok=False, text=str(r)).to_dict()


def _web_ctx(client_id: int | None = None) -> Context:
    from agents import office_manager
    ctx = Context(actor="web", channel="web", client_id=client_id, is_owner=True)
    if client_id is None:
        office_manager.resolve_client(ctx)
    return ctx


def _client(cid: int) -> dict:
    c = q1("SELECT * FROM clients WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "client not found")
    return c


def _decode(v: Any) -> Any:
    if isinstance(v, (bytes, str)) and v:
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return v
    return v


def _draft_json(d: dict, with_preview: bool = True) -> dict:
    d = dict(d)
    for k in ("voucher", "checker_result"):
        d[k] = _decode(d.get(k)) or ({} if k == "voucher" else None)
    d.pop("xml", None)
    if "client_name" not in d or d.get("client_name") is None:
        c = q1("SELECT name FROM clients WHERE id=?", (d.get("client_id"),)) if d.get("client_id") else None
        d["client_name"] = c["name"] if c else None
    if with_preview and "preview" not in d:
        try:
            d["preview"] = importlib.import_module("core.approval").preview_text(d)
        except Exception:  # noqa: BLE001
            d["preview"] = ""
    return d


def _save_upload(up: UploadFile, client_id: int | None, content: bytes) -> Path:
    from channels.whatsapp import _safe, inbox_dir
    cname = None
    if client_id:
        c = q1("SELECT name FROM clients WHERE id=?", (client_id,))
        cname = c["name"] if c else None
    folder = inbox_dir(cname)
    name = _safe(Path(up.filename or "upload").name)
    path = folder / name
    n = 1
    while path.exists():
        path = folder / f"{Path(name).stem}__{n}{Path(name).suffix}"
        n += 1
    path.write_bytes(content)
    return path


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v) if v not in (None, "", "null") else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ public
@public.get("/health")
async def health():
    return {"ok": True, "version": VERSION, "demo_mode": not bool(cfg("tally.enabled", False))}


@public.post("/login")
async def login(request: Request, body: dict = Body(default={})):
    key = request.client.host if request.client else "web"
    token = auth.login(str(body.get("pin", "")), key)
    if not token:
        raise HTTPException(401, "Galat PIN")
    audit("info", actor="web", detail="web login")
    return {"token": token}


@api.post("/logout")
async def logout(request: Request):
    auth.logout(request.headers.get("X-Auth-Token") or request.query_params.get("token"))
    return {"ok": True}


# ------------------------------------------------------------------ dashboard
@api.get("/dashboard")
async def dashboard():
    from agents import office_manager
    pending = q1("SELECT COUNT(*) n FROM drafts WHERE status='awaiting_approval'")["n"]
    failed = q1("SELECT COUNT(*) n FROM drafts WHERE status='checker_failed'")["n"]
    open_tasks = q1("SELECT COUNT(*) n FROM tasks WHERE status='open'")["n"]
    docs_today = q1("SELECT COUNT(*) n FROM documents WHERE created_at LIKE ?", (date.today().isoformat() + "%",))["n"]
    due_week: list = []
    try:
        due_week = importlib.import_module("agents.compliance_calendar").upcoming(days=7)
    except Exception as e:  # noqa: BLE001
        log.debug("due: %s", e)
    tally = {"ok": False, "company": None, "demo": not bool(cfg("tally.enabled", False))}
    try:
        t = importlib.import_module("core.tally_client").get_tally()
        tally["ok"] = bool(await t.ping())
        if tally["ok"]:
            tally["company"] = await t.active_company()
    except Exception as e:  # noqa: BLE001
        tally["error"] = str(e)[:200]
    ai: list = []
    try:
        ai = importlib.import_module("core.ai_router").providers_status()
    except Exception:  # noqa: BLE001
        pass
    cid = office_manager.get_active_client("web")
    active = q1("SELECT * FROM clients WHERE id=?", (cid,)) if cid else None
    posted_today = q1("SELECT COUNT(*) n FROM audit_log WHERE action='posted' AND created_at LIKE ?",
                      (date.today().isoformat() + "%",))["n"]
    return {"pending_drafts": pending, "checker_failed": failed, "due_week": due_week, "open_tasks": open_tasks,
            "docs_today": docs_today, "tally": tally, "ai": ai, "active_client": active,
            "backup_reminder": posted_today == 0 and pending > 0}


# ------------------------------------------------------------------ clients / parties
CLIENT_FIELDS = ["name", "gstin", "pan", "tally_company", "state", "fy", "whatsapp"]


def _clean_client(body: dict) -> dict:
    out = {k: (str(body[k]).strip() if body.get(k) is not None else None) for k in CLIENT_FIELDS if k in body}
    if out.get("gstin"):
        out["gstin"] = out["gstin"].upper()
    if out.get("pan"):
        out["pan"] = out["pan"].upper()
    if out.get("whatsapp"):
        from channels.whatsapp import normalize_phone
        out["whatsapp"] = normalize_phone(out["whatsapp"])
    return out


@api.get("/clients")
async def list_clients():
    return q("SELECT * FROM clients ORDER BY name")


@api.post("/clients")
async def create_client(body: dict = Body(...)):
    data = _clean_client(body)
    if not data.get("name"):
        raise HTTPException(400, "name required")
    if q1("SELECT id FROM clients WHERE lower(name)=lower(?)", (data["name"],)):
        raise HTTPException(409, "client already exists")
    if not data.get("fy"):
        from channels.whatsapp import fy_for
        data["fy"] = fy_for()
    data["created_at"] = now_iso()
    cols = list(data)
    cid = execute(f"INSERT INTO clients({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [data[c] for c in cols])
    audit("info", client_id=cid, actor="web", detail=f"client created: {data['name']}")
    try:
        importlib.import_module("agents.compliance_calendar").generate(cid, data["fy"])
    except Exception as e:  # noqa: BLE001
        log.debug("calendar generate: %s", e)
    return _client(cid)


@api.put("/clients/{cid}")
async def update_client(cid: int, body: dict = Body(...)):
    _client(cid)
    data = _clean_client(body)
    data.pop("created_at", None)
    if "name" in data and not data["name"]:
        raise HTTPException(400, "name required")
    if data.get("name") and q1("SELECT id FROM clients WHERE lower(name)=lower(?) AND id!=?", (data["name"], cid)):
        raise HTTPException(409, "client name already used")
    if data:
        execute(f"UPDATE clients SET {', '.join(f'{k}=?' for k in data)} WHERE id=?", [*data.values(), cid])
        audit("info", client_id=cid, actor="web", detail={"client_updated": data})
    return _client(cid)


@api.post("/clients/{cid}/activate")
async def activate_client(cid: int):
    from agents import office_manager
    _client(cid)
    office_manager.set_active_client("web", cid)
    return {"ok": True}


@api.get("/parties")
async def list_parties(client_id: int | None = None):
    if client_id:
        return q("SELECT * FROM parties WHERE client_id=? ORDER BY name", (client_id,))
    return q("SELECT * FROM parties ORDER BY name")


@api.post("/parties")
async def create_party(body: dict = Body(...)):
    from channels.whatsapp import normalize_phone
    if not body.get("name"):
        raise HTTPException(400, "name required")
    cid = _int_or_none(body.get("client_id"))
    if cid:
        _client(cid)
    pid = execute("INSERT INTO parties(client_id,name,phone,gstin,pan,role,created_at) VALUES(?,?,?,?,?,?,?)",
                  (cid, str(body["name"]).strip(), normalize_phone(body.get("phone")) or None,
                   (body.get("gstin") or "").upper() or None, (body.get("pan") or "").upper() or None,
                   body.get("role") or "party", now_iso()))
    return q1("SELECT * FROM parties WHERE id=?", (pid,))


@api.delete("/parties/{pid}")
async def delete_party(pid: int):
    if not q1("SELECT id FROM parties WHERE id=?", (pid,)):
        raise HTTPException(404, "party not found")
    execute("UPDATE pending_docs SET party_id=NULL WHERE party_id=?", (pid,))
    execute("DELETE FROM parties WHERE id=?", (pid,))
    return {"ok": True}


# ------------------------------------------------------------------ drafts
@api.get("/drafts")
async def list_drafts(status: str | None = None, client_id: int | None = None, limit: int = 100):
    approval = _mod("core.approval")
    rows = approval.list_drafts(status=status or None, client_id=client_id, limit=limit)
    return [_draft_json(d) for d in rows]


@api.get("/drafts/{did}")
async def get_draft(did: int):
    approval = _mod("core.approval")
    d = approval.get_draft(did)
    if not d:
        raise HTTPException(404, "draft not found")
    out = _draft_json(d, with_preview=False)
    out["preview"] = approval.preview_text(d)
    out["preview_text"] = out["preview"]
    return out


@api.put("/drafts/{did}")
async def edit_draft(did: int, body: dict = Body(...)):
    approval = _mod("core.approval")
    d = approval.get_draft(did)
    if not d:
        raise HTTPException(404, "draft not found")
    voucher = body.get("voucher")
    if not isinstance(voucher, dict):
        raise HTTPException(400, "voucher object required")
    if d.get("status") in ("posted", "approved", "undone"):
        return AgentResult(ok=False, text="❌ Posted entry edit nahi ho sakti — pehle undo karein.",
                           agent="server").to_dict()
    if d.get("status") in ("rejected", "expired"):
        return AgentResult(ok=False, text=f"❌ Draft #{did} {d.get('status')} hai — edit nahi hoga.",
                           agent="server").to_dict()
    approval.update_voucher(did, voucher, "web")
    ctx = Context(actor="web", channel="web", client_id=d.get("client_id"), is_owner=True, extra={"draft_id": did})
    try:
        pipeline = importlib.import_module("core.pipeline")
        if hasattr(pipeline, "recheck_draft"):
            r = await pipeline.recheck_draft(did, actor="web")
            nd = approval.get_draft(did) or {}
            r.data = {**(r.data or {}), "draft": _draft_json(nd), "checker_result": nd.get("checker_result")}
            return r.to_dict()
    except ImportError:
        pass
    try:
        checker = importlib.import_module("agents.checker")
        stored = (approval.get_draft(did) or {}).get("voucher") or voucher
        result = await checker.check(stored, ctx, maker_model=d.get("maker_model"))
        approval.set_checker_result(did, result, result.get("model"))
    except Exception as e:  # noqa: BLE001
        log.warning("re-check failed: %s", e)
        result = {"passed": False, "issues": [f"checker error: {e}"]}
        approval.set_checker_result(did, result, None)
    nd = approval.get_draft(did) or {}
    ok = bool(result.get("passed"))
    text = (f"✅ Draft #{did} update + check pass — approve kar sakte hain" if ok
            else f"❌ Draft #{did} check fail: " + "; ".join(result.get("issues", [])[:5]))
    return AgentResult(ok=ok, text=text, data={"draft": _draft_json(nd), "checker_result": result},
                       draft_ids=[did] if ok else [], agent="server").to_dict()


@api.post("/drafts/{did}/approve")
async def approve_draft(did: int, body: dict = Body(default={})):
    approval = _mod("core.approval")
    confirm = body.get("confirm") if isinstance(body, dict) else None
    return _ar(await approval.approve(did, "web", confirm=confirm))


@api.post("/drafts/{did}/reject")
async def reject_draft(did: int, body: dict = Body(default={})):
    approval = _mod("core.approval")
    return _ar(approval.reject(did, "web", (body or {}).get("reason") or ""))


@api.post("/drafts/{did}/undo")
async def undo_draft(did: int, body: dict = Body(default={})):
    approval = _mod("core.approval")
    return _ar(await approval.undo(did, "web", confirm=bool((body or {}).get("confirm"))))


# ------------------------------------------------------------------ chat / upload / voice
@api.post("/chat")
async def chat(body: dict = Body(...)):
    from agents import office_manager
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "text required")
    notify.log_message("web", "in", "web", text)
    ctx = Context(actor="web", channel="web", is_owner=True)
    res = await office_manager.handle(ctx, text=text)
    out = res.to_dict()
    msg = res.text + (("\n" + res.needs_input) if res.needs_input and res.needs_input not in res.text else "")
    notify.log_message("web", "out", "web", msg, {"draft_ids": res.draft_ids, "files": res.files} if
                       (res.draft_ids or res.files) else None)
    return out


@api.post("/upload")
async def upload(file: UploadFile = File(...), client_id: str | None = Form(None), kind: str | None = Form(None)):
    from agents import office_manager
    content = await file.read()
    if not content:
        raise HTTPException(400, "empty file")
    cid = _int_or_none(client_id)
    if cid:
        _client(cid)
    ctx = Context(actor="web", channel="web", client_id=cid, is_owner=True,
                  extra={"kind_hint": kind} if kind else {})
    cid = office_manager.resolve_client(ctx)
    path = _save_upload(file, cid, content)
    mime = file.content_type or "application/octet-stream"
    notify.log_message("web", "in", "web", f"📎 {file.filename}", {"file": str(path)})
    if cid is None:
        r = office_manager.client_question()
        r.data = {"file_path": str(path)}
        return r.to_dict()
    res = await office_manager.handle(ctx, file_path=str(path), mime=mime)
    notify.log_message("web", "out", "web", res.text, {"draft_ids": res.draft_ids} if res.draft_ids else None)
    return res.to_dict()


@api.post("/voice")
async def voice(audio: UploadFile = File(...)):
    from agents import office_manager
    content = await audio.read()
    if not content:
        raise HTTPException(400, "empty audio")
    mime = audio.content_type or "audio/webm"
    voice_mod = _mod("agents.voice")
    tr = await voice_mod.transcribe(content, mime)
    transcript = (tr.text or "").strip()
    if not tr.ok or not transcript:
        return AgentResult(ok=False, text=transcript, data={"reply": None, **(tr.data or {})},
                           needs_input=tr.needs_input or "Voice samajh nahi aaya — dobara bolein",
                           agent="voice").to_dict()
    notify.log_message("web", "in", "web", f"🎤 {transcript}")
    ctx = Context(actor="web", channel="web", is_owner=True)
    reply = await office_manager.handle(ctx, text=transcript)
    notify.log_message("web", "out", "web", reply.text)
    data = {"reply": reply.to_dict(), "transcript": transcript}
    if (tr.data or {}).get("confirm"):
        data["confirm"] = tr.data["confirm"]
    return AgentResult(ok=reply.ok, text=transcript, data=data, draft_ids=reply.draft_ids, files=reply.files,
                       needs_input=data.get("confirm") or reply.needs_input, model=tr.model, agent="voice").to_dict()


@api.get("/messages")
async def messages(since_id: int = 0, limit: int = 100):
    limit = max(1, min(int(limit or 100), 500))
    rows = q("SELECT * FROM (SELECT * FROM messages WHERE id>? ORDER BY id DESC LIMIT ?) ORDER BY id",
             (since_id or 0, limit))
    for r in rows:
        r["meta"] = _decode(r.get("meta")) or {}
    return rows


@api.get("/documents")
async def documents(client_id: int | None = None, status: str | None = None, limit: int = 200):
    sql, params = "SELECT d.*, c.name AS client_name FROM documents d LEFT JOIN clients c ON c.id=d.client_id WHERE 1=1", []
    if client_id:
        sql += " AND d.client_id=?"
        params.append(client_id)
    if status:
        sql += " AND d.status=?"
        params.append(status)
    sql += " ORDER BY d.id DESC LIMIT ?"
    params.append(limit)
    rows = q(sql, params)
    for r in rows:
        r["extracted"] = _decode(r.get("extracted"))
    return rows


# ------------------------------------------------------------------ ledgers / ledger map
@api.get("/ledgers")
async def ledgers(client_id: int | None = None, refresh: bool = False):
    tc = _mod("core.tally_client")
    tally = tc.get_tally()
    company = None
    if not client_id:
        client_id = _web_ctx().client_id
    if client_id:
        company = _client(client_id).get("tally_company")
    if not company:
        try:
            company = await tally.active_company()
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Tally: {e}")
    try:
        rows = await tally.ledgers(company or "", refresh=bool(refresh))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Tally: {e}")
    return {"company": company, "ledgers": rows}


@api.get("/ledger-map")
async def ledger_map(client_id: int | None = None):
    if client_id:
        return q("SELECT * FROM ledger_map WHERE client_id=? ORDER BY pattern", (client_id,))
    return q("SELECT * FROM ledger_map ORDER BY client_id, pattern")


@api.post("/ledger-map")
async def add_ledger_map(body: dict = Body(...)):
    pattern = str(body.get("pattern") or "").strip().lower()
    ledger = str(body.get("ledger") or "").strip()
    if not pattern or not ledger:
        raise HTTPException(400, "pattern and ledger required")
    cid = _int_or_none(body.get("client_id"))
    kind = body.get("kind") or "party"
    execute("INSERT INTO ledger_map(client_id,pattern,ledger,kind,created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(client_id,pattern,kind) DO UPDATE SET ledger=excluded.ledger",
            (cid, pattern, ledger, kind, now_iso()))
    row = q1("SELECT * FROM ledger_map WHERE client_id IS ? AND pattern=? AND kind=?", (cid, pattern, kind))
    audit("info", client_id=cid, actor="web", detail={"ledger_map": row})
    return row


@api.delete("/ledger-map/{mid}")
async def del_ledger_map(mid: int):
    execute("DELETE FROM ledger_map WHERE id=?", (mid,))
    return {"ok": True}


# ------------------------------------------------------------------ due dates / tasks / pending docs
@api.get("/due")
async def due(days: int = 30, client_id: int | None = None):
    cc = _mod("agents.compliance_calendar")
    return cc.upcoming(days=days, client_id=client_id)


@api.post("/due/generate")
async def due_generate(body: dict = Body(...)):
    cc = _mod("agents.compliance_calendar")
    cid = _int_or_none(body.get("client_id"))
    c = _client(cid) if cid else None
    fy = body.get("fy") or (c or {}).get("fy")
    if not fy:
        from channels.whatsapp import fy_for
        fy = fy_for()
    if cid:
        n = cc.generate(cid, fy)
    else:
        n = sum(cc.generate(x["id"], fy) or 0 for x in q("SELECT id FROM clients"))
    return {"ok": True, "created": n}


@api.post("/due/{due_id}")
async def due_mark(due_id: int, body: dict = Body(...)):
    cc = _mod("agents.compliance_calendar")
    status = body.get("status")
    if status not in ("pending", "filed", "docs_awaited"):
        raise HTTPException(400, "status must be pending|filed|docs_awaited")
    cc.mark(due_id, status)
    return {"ok": True}


@api.get("/tasks")
async def tasks(status: str = "open"):
    return _mod("agents.staff_task").list_tasks(status=status)


@api.post("/tasks")
async def add_task(body: dict = Body(...)):
    st = _mod("agents.staff_task")
    if not body.get("title"):
        raise HTTPException(400, "title required")
    tid = st.assign(body["title"], body.get("assignee") or "", body.get("deadline") or None,
                    client_id=_int_or_none(body.get("client_id")), created_by="web",
                    assignee_phone=body.get("assignee_phone") or None)
    return q1("SELECT * FROM tasks WHERE id=?", (tid,)) or {"id": tid}


@api.post("/tasks/{tid}/done")
async def task_done(tid: int):
    _mod("agents.staff_task").done(tid)
    return {"ok": True}


@api.get("/pending-docs")
async def pending_docs(client_id: int | None = None):
    return _mod("agents.party_followup").pending_list(client_id=client_id)


@api.post("/pending-docs")
async def add_pending_doc(body: dict = Body(...)):
    pf = _mod("agents.party_followup")
    cid = _int_or_none(body.get("client_id"))
    if not cid or not body.get("doc_type"):
        raise HTTPException(400, "client_id and doc_type required")
    rid = pf.add_pending(cid, _int_or_none(body.get("party_id")), body.get("month") or date.today().strftime("%Y-%m"),
                         body["doc_type"])
    return {"ok": True, "id": rid}


@api.get("/reminders")
async def reminders():
    return _mod("agents.party_followup").reminder_drafts()


@api.post("/reminders/send")
async def send_reminder(body: dict = Body(...)):
    """Owner-approved send (owner pressed Send in the app)."""
    pid = _int_or_none(body.get("party_id"))
    text = str(body.get("text") or "").strip()
    party = q1("SELECT * FROM parties WHERE id=?", (pid,)) if pid else None
    phone = (party or {}).get("phone") or body.get("phone")
    if not phone or not text:
        raise HTTPException(400, "party with phone and text required")
    from channels import whatsapp
    ok = await notify.send("whatsapp", whatsapp.normalize_phone(phone), text)
    if ok and pid:
        execute("UPDATE pending_docs SET last_reminder_at=? WHERE party_id=? AND status='awaited'", (now_iso(), pid))
    audit("info", client_id=(party or {}).get("client_id"), actor="web",
          detail={"reminder_sent": ok, "party_id": pid, "text": text[:200]})
    return AgentResult(ok=ok, text="✅ Reminder bheja" if ok else "❌ WhatsApp send nahi hua (setup check karein)",
                       agent="server").to_dict()


@api.get("/templates")
async def templates():
    return q("SELECT * FROM templates ORDER BY name")


@api.post("/templates")
async def save_template(body: dict = Body(...)):
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name required")
    execute("INSERT INTO templates(name,body,approved) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "body=excluded.body, approved=excluded.approved",
            (name, body.get("body") or "", 1 if body.get("approved") else 0))
    return q1("SELECT * FROM templates WHERE name=?", (name,))


# ------------------------------------------------------------------ audit log
def _log_rows(day: str | None) -> list[dict]:
    if day:
        return q("SELECT * FROM audit_log WHERE created_at LIKE ? ORDER BY id", (day + "%",))
    return q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 1000")


@api.get("/log")
async def audit_log(date: str | None = None):  # noqa: A002  (query param name from contract)
    return _log_rows(date)


@api.get("/log/export")
async def audit_export(date: str | None = None):  # noqa: A002
    from openpyxl import Workbook
    from openpyxl.styles import Font
    rows = _log_rows(date)
    wb = Workbook()
    ws = wb.active
    ws.title = "Audit Log"
    cols = ["id", "created_at", "action", "actor", "draft_id", "client_id", "model", "tally_voucher_no", "tally_guid",
            "detail"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r.get(c) for c in cols])
    for col, w in zip("ABCDEFGHIJ", (6, 20, 12, 16, 9, 9, 22, 14, 24, 80)):
        ws.column_dimensions[col].width = w
    out_dir = data_dir() / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"audit_log_{date or datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    wb.save(path)
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------ reports / reco / files
@api.get("/reports/{kind}")
async def report(kind: str, request: Request, client_id: int | None = None):
    mis = _mod("agents.mis_reports")
    ctx = _web_ctx(client_id)
    if ctx.client_id is None:
        from agents import office_manager
        return office_manager.client_question().to_dict()
    qp = request.query_params
    kw: dict[str, Any] = {}
    if qp.get("ledger"):
        kw["name"] = qp["ledger"]
    if qp.get("from"):
        kw["from_date"] = qp["from"]
    if qp.get("to"):
        kw["to_date"] = qp["to"]
    return _ar(await mis.report(ctx, kind, **kw))


@api.post("/reco")
async def reco(file: UploadFile = File(...), client_id: str = Form(...), month: str = Form(...)):
    gst = _mod("agents.gst_agent")
    cid = _int_or_none(client_id)
    if not cid:
        raise HTTPException(400, "client_id required")
    _client(cid)
    content = await file.read()
    if not content:
        raise HTTPException(400, "empty file")
    path = _save_upload(file, cid, content)
    execute("INSERT INTO documents(client_id,month,kind,file_path,source,sender,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (cid, month, "gstr2b", str(path), "web", "web", "extracted", now_iso()))
    return _ar(await gst.reco_2b(cid, month, str(path)))


def safe_data_path(path: str) -> Path:
    base = data_dir().resolve()
    p = Path(path)
    if not p.is_absolute():
        p = base / p
    try:
        rp = p.resolve()
    except (OSError, RuntimeError):
        raise HTTPException(403, "invalid path")
    if rp != base and base not in rp.parents:
        raise HTTPException(403, "path outside data folder")
    return rp


@api.get("/files")
async def files(path: str):
    p = safe_data_path(path)
    if not p.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(p, filename=p.name)


@api.get("/ai/status")
async def ai_status():
    return _mod("core.ai_router").providers_status()


# ------------------------------------------------------------------ settings
def _get_path(d: dict, path: str) -> Any:
    node: Any = d
    for p in path.split("."):
        if not isinstance(node, dict) or p not in node:
            return None
        node = node[p]
    return node


def _set_path(d: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    node = d
    for p in parts[:-1]:
        if not isinstance(node.get(p), dict):
            return
        node = node[p]
    if parts[-1] in node:
        node[parts[-1]] = value


def _del_path(d: dict, path: str) -> None:
    parts = path.split(".")
    node: Any = d
    for p in parts[:-1]:
        if not isinstance(node, dict) or p not in node:
            return
        node = node[p]
    if isinstance(node, dict):
        node.pop(parts[-1], None)


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _config_path() -> Path:
    return Path(os.environ.get("AICA_CONFIG", BASE_DIR / "config.yaml"))


@api.get("/settings")
async def get_settings():
    view = copy.deepcopy(load_config())
    secrets_set: dict[str, bool] = {}
    for p in SECRET_PATHS:
        val = _get_path(view, p)
        is_set = bool(val) and "change-me" not in str(val)
        secrets_set[p] = is_set
        _set_path(view, p, is_set)
    view["secrets_set"] = secrets_set
    return view


@api.put("/settings")
async def put_settings(body: dict = Body(...)):
    if not isinstance(body, dict):
        raise HTTPException(400, "object required")
    patch = copy.deepcopy(body)
    patch.pop("secrets_set", None)
    for p in SECRET_PATHS:  # masked values (bool) / empty strings round-tripped from GET = unchanged
        v = _get_path(patch, p)
        if isinstance(v, bool) or v is None or (isinstance(v, str) and v.strip() in ("", "***")):
            _del_path(patch, p)
    path = _config_path()
    current: dict = {}
    if path.exists():
        current = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    merged = _merge(current, patch)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(merged, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(path)
    conf = load_config(reload=True)
    if os.environ.get("AICA_DEMO") == "1":
        conf.setdefault("tally", {})["enabled"] = False
    changed = sorted(_flat_keys(patch))
    audit("info", actor="web", detail={"settings_changed": [k for k in changed if k not in SECRET_PATHS] +
                                       [f"{k} (secret)" for k in changed if k in SECRET_PATHS]})
    return {"ok": True, "changed": changed}


def _flat_keys(d: dict, prefix: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out += _flat_keys(v, key + ".")
        else:
            out.append(key)
    return out


# ------------------------------------------------------------------ wiring
app.include_router(public)
app.include_router(api)
try:
    from channels.whatsapp import router as wa_router
    app.include_router(wa_router, prefix="/webhook/whatsapp")
except Exception as e:  # noqa: BLE001
    log.warning("whatsapp webhook not mounted: %s", e)


@app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
async def service_worker():
    p = STATIC_DIR / "sw.js"
    if not p.is_file():
        raise HTTPException(404, "sw.js not found")
    return FileResponse(p, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Service-Worker-Allowed": "/"})


@app.api_route("/manifest.webmanifest", methods=["GET", "HEAD"], include_in_schema=False)
async def manifest():
    p = STATIC_DIR / "manifest.webmanifest"
    if not p.is_file():
        raise HTTPException(404, "manifest not found")
    return FileResponse(p, media_type="application/manifest+json")


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException):
    return JSONResponse({"ok": False, "detail": exc.detail, "text": str(exc.detail)}, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
