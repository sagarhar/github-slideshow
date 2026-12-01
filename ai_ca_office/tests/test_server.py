"""Server / office_manager / WhatsApp webhook tests (demo mode, no network)."""
from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import sys
import types

import pytest
import yaml
from fastapi.testclient import TestClient

from agents.base import AgentResult
from core import notify

OWNER = "919999999999"


def ensure_module(monkeypatch, name: str, **attrs):
    """Real module if importable, else a stub in sys.modules; then monkeypatch the given attrs."""
    try:
        mod = importlib.import_module(name)
    except ImportError:
        mod = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, mod)
        parent, _, child = name.rpartition(".")
        if parent:
            monkeypatch.setattr(importlib.import_module(parent), child, mod, raising=False)
    for k, v in attrs.items():
        monkeypatch.setattr(mod, k, v, raising=False)
    return mod


@pytest.fixture
def wa(office, monkeypatch):
    """WhatsApp configured; outgoing Graph calls recorded instead of sent."""
    office["whatsapp"].update({"enabled": True, "access_token": "TEST", "phone_number_id": "PNID",
                               "verify_token": "vtok", "app_secret": ""})
    from channels import whatsapp
    calls: list[tuple[str, str, dict | None]] = []

    async def fake_graph(method, path_or_url, *, json_body=None, files=None, data=None, raw=False, timeout=30):
        calls.append((method, path_or_url, json_body))
        if raw:
            return b"%PDF-fake"
        if method == "GET" and not str(path_or_url).startswith("http"):
            return {"url": "https://lookaside.example/media", "mime_type": "application/pdf"}
        return {"messages": [{"id": "wamid.out"}], "id": "MEDIA1"}

    monkeypatch.setattr(whatsapp, "_graph", fake_graph)
    whatsapp._seen.clear()
    whatsapp.register()
    return calls


@pytest.fixture
def client(office):
    import server
    with TestClient(server.app) as c:
        yield c


@pytest.fixture
def authed(client):
    r = client.post("/api/login", json={"pin": "1234"})
    assert r.status_code == 200
    client.headers.update({"X-Auth-Token": r.json()["token"]})
    return client


def _sent_texts(calls):
    out = []
    for _m, path, body in calls:
        if body and body.get("type") == "text":
            out.append(body["text"]["body"])
        elif body and body.get("type") == "interactive":
            out.append(body["interactive"]["body"]["text"])
    return out


def _wa_payload(msg: dict, name="Test") -> dict:
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "PNID"},
        "contacts": [{"wa_id": msg["from"], "profile": {"name": name}}], "messages": [msg]}}]}]}


# ------------------------------------------------------------------ basics / auth
def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["demo_mode"] is True and "version" in j


def test_login_wrong_and_right(client):
    assert client.post("/api/login", json={"pin": "0000"}).status_code == 401
    r = client.post("/api/login", json={"pin": "1234"})
    assert r.status_code == 200 and r.json()["token"]


def test_auth_required(client):
    assert client.get("/api/clients").status_code == 401
    assert client.get("/api/clients", headers={"X-Auth-Token": "nope"}).status_code == 401
    tok = client.post("/api/login", json={"pin": "1234"}).json()["token"]
    assert client.get(f"/api/clients?token={tok}").status_code == 200


# ------------------------------------------------------------------ clients
def test_clients_crud_and_activate(authed):
    r = authed.post("/api/clients", json={"name": "ABC Traders", "gstin": "06abcde1234f1z5", "tally_company": "ABC Traders",
                                          "state": "Haryana", "fy": "2026-27", "whatsapp": "98123 45678"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["gstin"] == "06ABCDE1234F1Z5" and c["whatsapp"] == "919812345678"
    assert authed.post("/api/clients", json={"name": "abc traders"}).status_code == 409
    r = authed.put(f"/api/clients/{c['id']}", json={"state": "Delhi"})
    assert r.json()["state"] == "Delhi"
    assert len(authed.get("/api/clients").json()) == 1
    assert authed.post(f"/api/clients/{c['id']}/activate").json() == {"ok": True}
    assert authed.post("/api/clients/999/activate").status_code == 404
    # parties
    p = authed.post("/api/parties", json={"client_id": c["id"], "name": "XYZ Steel", "phone": "+91 98765 43210"}).json()
    assert p["phone"] == "919876543210"
    assert len(authed.get(f"/api/parties?client_id={c['id']}").json()) == 1
    assert authed.delete(f"/api/parties/{p['id']}").json() == {"ok": True}
    dash = authed.get("/api/dashboard").json()
    assert dash["active_client"]["id"] == c["id"]
    for k in ("pending_drafts", "checker_failed", "due_week", "open_tasks", "docs_today", "tally", "ai", "backup_reminder"):
        assert k in dash


# ------------------------------------------------------------------ chat / office manager
def test_chat_help(authed):
    r = authed.post("/api/chat", json={"text": "/help"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] and "/client" in j["text"] and "approve" in j["text"]
    msgs = authed.get("/api/messages").json()
    assert [m["direction"] for m in msgs[-2:]] == ["in", "out"]


def test_chat_client_unclear_then_switch(authed):
    authed.post("/api/clients", json={"name": "Alpha Co", "tally_company": "Alpha Co"})
    authed.post("/api/clients", json={"name": "Beta Ltd", "tally_company": "Beta Ltd"})
    j = authed.post("/api/chat", json={"text": "HDFC se rent 12000 diya"}).json()
    assert j["needs_input"] and "Kaunse client" in j["needs_input"]
    j = authed.post("/api/chat", json={"text": "/client beta"}).json()
    assert j["ok"] and "Beta Ltd" in j["text"]


def test_office_manager_keyword_intents(office):
    from agents import office_manager as om
    assert om.keyword_intent("HDFC se rent 12000 diya")["intent"] == "entry_command"
    assert om.keyword_intent("GSTR-3B due kab hai")["intent"] == "due"
    assert om.keyword_intent("194J ka TDS rate kya hai")["intent"] == "tds_question"
    assert om.keyword_intent("cash balance batao")["intent"] == "report"


def test_chat_entry_command_routes_to_pipeline(authed, monkeypatch):
    authed.post("/api/clients", json={"name": "Solo Co", "tally_company": "Solo Co"})
    seen = {}

    async def fake_cmd(ctx, text):
        seen["ctx"], seen["text"] = ctx, text
        return AgentResult(text="⏳ Draft #1 ready", draft_ids=[1], agent="pipeline")

    ensure_module(monkeypatch, "core.pipeline", process_command_draft=fake_cmd)
    j = authed.post("/api/chat", json={"text": "HDFC se rent 12000 diya"}).json()
    assert j["draft_ids"] == [1]
    assert seen["text"] == "HDFC se rent 12000 diya" and seen["ctx"].client_id is not None


# ------------------------------------------------------------------ upload
def test_upload_bank_statement(authed, monkeypatch, office):
    c = authed.post("/api/clients", json={"name": "Up Co", "tally_company": "Up Co"}).json()
    seen = {}

    async def fake_process(ctx, path, mime, *, source, sender, kind_hint=None):
        seen.update(path=path, kind=kind_hint, source=source, client=ctx.client_id)
        return AgentResult(text="✅ 2 entries drafted", draft_ids=[], agent="pipeline")

    ensure_module(monkeypatch, "core.pipeline", process_document=fake_process)
    csv = b"Date,Narration,Debit,Credit,Balance\n01-11-2026,RENT NOV,12000,,88000\n"
    r = authed.post("/api/upload", files={"file": ("hdfc.csv", csv, "text/csv")},
                    data={"client_id": str(c["id"]), "kind": "bank_statement"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"]
    assert seen["kind"] == "bank_statement" and seen["source"] == "web" and seen["client"] == c["id"]
    assert "Up Co" in seen["path"] and seen["path"].startswith(office["app"]["data_dir"])


# ------------------------------------------------------------------ drafts
def _make_draft(office_client_id: int, amount: float = 5000.0, passed: bool = True) -> int:
    approval = pytest.importorskip("core.approval")
    from agents.base import Context
    v = {"voucher_type": "Payment", "date": "2026-11-28", "party": None, "narration": "Being rent paid",
         "lines": [{"ledger": "Rent", "dr": amount, "cr": 0.0}, {"ledger": "HDFC Bank", "dr": 0.0, "cr": amount}]}
    did = approval.create_draft(Context(client_id=office_client_id), v, command="rent")
    approval.set_checker_result(did, {"passed": passed, "issues": [] if passed else ["Dr != Cr"]}, "test-checker")
    return did


def test_drafts_list_and_approve_flow(authed):
    c = authed.post("/api/clients", json={"name": "Demo Co", "tally_company": "Demo Co"}).json()
    did = _make_draft(c["id"])
    lst = authed.get("/api/drafts?status=awaiting_approval").json()
    assert [d["id"] for d in lst] == [did]
    assert lst[0]["client_name"] == "Demo Co" and isinstance(lst[0]["voucher"], dict)
    one = authed.get(f"/api/drafts/{did}").json()
    assert one["preview_text"] and one["checker_result"]["passed"] is True
    r = authed.post(f"/api/drafts/{did}/approve", json={}).json()
    assert r["ok"], r
    assert authed.get(f"/api/drafts/{did}").json()["status"] == "posted"
    # undo needs confirm
    r = authed.post(f"/api/drafts/{did}/undo", json={"confirm": False}).json()
    assert r["needs_input"]
    did2 = _make_draft(c["id"])
    r = authed.post(f"/api/drafts/{did2}/reject", json={"reason": "galat"}).json()
    assert r["ok"]
    assert authed.get(f"/api/drafts/{did2}").json()["status"] == "rejected"
    log = authed.get("/api/log").json()
    assert any(x["action"] == "posted" for x in log)
    x = authed.get("/api/log/export")
    assert x.status_code == 200 and x.content[:2] == b"PK"


# ------------------------------------------------------------------ WhatsApp
def test_whatsapp_verify(client, wa):
    r = client.get("/webhook/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "vtok",
                                                 "hub.challenge": "12345"})
    assert r.status_code == 200 and r.text == "12345"
    r = client.get("/webhook/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "bad",
                                                 "hub.challenge": "1"})
    assert r.status_code == 403


def test_whatsapp_owner_text(client, wa):
    msg = {"from": OWNER, "id": "wamid.1", "timestamp": "1", "type": "text", "text": {"body": "/help"}}
    r = client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert r.status_code == 200 and r.json()["received"] == 1
    texts = _sent_texts(wa)
    assert any("/client" in t for t in texts)
    # duplicate delivery ignored
    r = client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert r.json()["received"] == 0
    from core.db import q
    dirs = [m["direction"] for m in q("SELECT * FROM messages WHERE channel='whatsapp' ORDER BY id")]
    assert "in" in dirs and "out" in dirs


def test_whatsapp_unknown_party(client, wa, monkeypatch):
    got = {}

    async def fake_incoming(phone, text, file_path, mime):
        got.update(phone=phone, text=text, file_path=file_path)
        return AgentResult(text="🙏 Bill mil gaya, dhanyavaad")

    ensure_module(monkeypatch, "agents.party_followup", on_incoming=fake_incoming)
    msg = {"from": "918888888888", "id": "wamid.p1", "type": "text", "text": {"body": "GST bill chahiye"}}
    client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert got == {"phone": "918888888888", "text": "GST bill chahiye", "file_path": None}
    assert any("Bill mil gaya" in t for t in _sent_texts(wa))
    # party document -> downloaded + saved under _inbox
    msg = {"from": "918888888888", "id": "wamid.p2", "type": "document",
           "document": {"id": "MID9", "filename": "bill.pdf", "mime_type": "application/pdf"}}
    client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert got["file_path"] and "_inbox" in got["file_path"] and got["file_path"].endswith("bill.pdf")
    with open(got["file_path"], "rb") as f:
        assert f.read() == b"%PDF-fake"


def test_whatsapp_interactive_approve(client, wa, monkeypatch):
    approval = pytest.importorskip("core.approval")
    seen = {}

    async def fake_approve(draft_id, actor, confirm=None):
        seen.update(id=draft_id, actor=actor, confirm=confirm)
        return AgentResult(text=f"✅ Draft #{draft_id} posted")

    monkeypatch.setattr(approval, "approve", fake_approve)
    msg = {"from": OWNER, "id": "wamid.b1", "type": "interactive",
           "interactive": {"type": "button_reply", "button_reply": {"id": "approve:12", "title": "✅ Approve"}}}
    client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert seen == {"id": 12, "actor": OWNER, "confirm": None}
    assert any("posted" in t for t in _sent_texts(wa))
    # "YES 12" text -> big confirm
    msg = {"from": OWNER, "id": "wamid.b2", "type": "text", "text": {"body": "YES 12"}}
    client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert seen["confirm"] == "YES"


def test_whatsapp_party_cannot_approve(client, wa, monkeypatch):
    approval = pytest.importorskip("core.approval")
    called = []

    async def fake_approve(*a, **k):
        called.append(a)
        return AgentResult()

    async def fake_incoming(phone, text, file_path, mime):
        return AgentResult(text="")

    monkeypatch.setattr(approval, "approve", fake_approve)
    ensure_module(monkeypatch, "agents.party_followup", on_incoming=fake_incoming)
    msg = {"from": "917777777777", "id": "wamid.x1", "type": "interactive",
           "interactive": {"type": "button_reply", "button_reply": {"id": "approve:3", "title": "Approve"}}}
    client.post("/webhook/whatsapp", json=_wa_payload(msg))
    assert called == []


def test_whatsapp_signature(client, wa, office):
    office["whatsapp"]["app_secret"] = "s3cret"
    body = json.dumps(_wa_payload({"from": OWNER, "id": "wamid.s1", "type": "text", "text": {"body": "/help"}})).encode()
    r = client.post("/webhook/whatsapp", content=body, headers={"Content-Type": "application/json",
                                                                 "X-Hub-Signature-256": "sha256=deadbeef"})
    assert r.status_code == 403
    r = client.post("/webhook/whatsapp", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 403
    sig = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    r = client.post("/webhook/whatsapp", content=body, headers={"Content-Type": "application/json",
                                                                 "X-Hub-Signature-256": f"sha256={sig}"})
    assert r.status_code == 200


def test_normalize_phone(office):
    from channels.whatsapp import normalize_phone
    assert normalize_phone("+91 98123-45678") == "919812345678"
    assert normalize_phone("9812345678") == "919812345678"
    assert normalize_phone("09812345678") == "919812345678"


def test_notify_owner_buttons(office, wa):
    import asyncio
    asyncio.run(notify.notify_owner("Draft ready", draft_id=7))
    inter = [b for _m, _p, b in wa if b and b.get("type") == "interactive"]
    assert inter and inter[0]["to"] == OWNER
    ids = [x["reply"]["id"] for x in inter[0]["interactive"]["action"]["buttons"]]
    assert ids == ["approve:7", "reject:7", "edit:7"]
    assert all(len(x["reply"]["title"]) <= 20 for x in inter[0]["interactive"]["action"]["buttons"])


# ------------------------------------------------------------------ settings / files / static
def test_settings_masks_secrets_and_put(authed, office, tmp_path, monkeypatch):
    office["ai"]["keys"]["groq"] = "gsk_secret_value"
    office["whatsapp"]["access_token"] = "EAAG-secret"
    s = authed.get("/api/settings").json()
    assert s["ai"]["keys"]["groq"] is True and s["ai"]["keys"]["gemini"] is False
    assert s["whatsapp"]["access_token"] is True
    assert "gsk_secret_value" not in json.dumps(s) and "EAAG-secret" not in json.dumps(s)
    assert s["app"]["app_pin"] is True  # pin itself never shown
    # PUT merges into config.yaml and reloads
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(office), encoding="utf-8")
    monkeypatch.setenv("AICA_CONFIG", str(cfg_file))
    r = authed.put("/api/settings", json={"app": {"big_amount_limit": 50000}, "ai": {"keys": {"groq": True}}})
    assert r.status_code == 200, r.text
    saved = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved["app"]["big_amount_limit"] == 50000
    assert saved["ai"]["keys"]["groq"] == "gsk_secret_value"   # bool round-trip = unchanged
    from core.config import cfg
    assert cfg("app.big_amount_limit") == 50000


def test_files_path_traversal_blocked(authed, office):
    from core.config import data_dir
    f = data_dir() / "reports" / "x.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hello")
    assert authed.get("/api/files", params={"path": str(f)}).text == "hello"
    assert authed.get("/api/files", params={"path": "reports/x.txt"}).status_code == 200
    assert authed.get("/api/files", params={"path": "../../../etc/passwd"}).status_code == 403
    assert authed.get("/api/files", params={"path": "/etc/passwd"}).status_code == 403
    assert authed.get("/api/files", params={"path": str(data_dir() / "nope.txt")}).status_code == 404


def test_static_and_pwa(client):
    r = client.get("/")
    assert r.status_code in (200, 404)
    if r.status_code == 200:
        assert "html" in r.text.lower()
    r = client.get("/sw.js")
    if r.status_code == 200:
        assert "no-cache" in r.headers["cache-control"] and r.headers["service-worker-allowed"] == "/"
    r = client.get("/manifest.webmanifest")
    if r.status_code == 200:
        assert r.headers["content-type"].startswith("application/manifest+json")


def test_scheduler_tick(office, monkeypatch):
    import asyncio
    from datetime import datetime
    from core import scheduler
    scheduler._last_15 = None
    ran = asyncio.run(scheduler.tick(datetime(2026, 12, 1, 9, 5)))
    assert "15min" in ran and "morning" in ran
    ran = asyncio.run(scheduler.tick(datetime(2026, 12, 1, 9, 10)))
    assert "morning" not in ran
    from core.db import q
    assert any("Good morning" in m["text"] for m in q("SELECT * FROM messages WHERE channel='web'"))


def test_edit_draft_rechecks(authed):
    c = authed.post("/api/clients", json={"name": "Edit Co", "tally_company": "Edit Co", "fy": "2026-27"}).json()
    did = _make_draft(c["id"])
    d = authed.get(f"/api/drafts/{did}").json()
    v = d["voucher"]
    v["lines"][0]["dr"] = 4000.0   # Dr != Cr -> checker must fail
    r = authed.put(f"/api/drafts/{did}", json={"voucher": v}).json()
    assert r["ok"] is False
    assert authed.get(f"/api/drafts/{did}").json()["status"] == "checker_failed"
    v["lines"][1]["cr"] = 4000.0
    r = authed.put(f"/api/drafts/{did}", json={"voucher": v}).json()
    assert "ok" in r and "text" in r


def test_voice_endpoint(authed, monkeypatch):
    async def fake_tr(audio, mime):
        return AgentResult(text="/help", agent="voice")

    ensure_module(monkeypatch, "agents.voice", transcribe=fake_tr)
    r = authed.post("/api/voice", files={"audio": ("v.webm", b"\x1a\x45\xdf\xa3", "audio/webm")}).json()
    assert r["text"] == "/help" and "/client" in r["data"]["reply"]["text"]


def test_misc_endpoints_smoke(authed):
    c = authed.post("/api/clients", json={"name": "Smoke Co", "tally_company": "Smoke Co", "fy": "2026-27"}).json()
    authed.post(f"/api/clients/{c['id']}/activate")
    for path in ("/api/due?days=400", "/api/tasks", "/api/pending-docs", "/api/templates", "/api/reminders",
                 "/api/ai/status", "/api/documents", "/api/ledger-map", f"/api/ledgers?client_id={c['id']}",
                 "/api/reports/balances", "/api/log?date=2026-12-01"):
        r = authed.get(path)
        assert r.status_code == 200, (path, r.text)
    assert authed.post("/api/due/generate", json={"client_id": c["id"], "fy": "2026-27"}).status_code == 200
    t = authed.post("/api/tasks", json={"title": "GSTR-1 file", "assignee": "Ramesh", "deadline": "2026-12-11"}).json()
    assert authed.post(f"/api/tasks/{t['id']}/done").json() == {"ok": True}
    m = authed.post("/api/ledger-map", json={"client_id": c["id"], "pattern": "Rent", "ledger": "Rent"}).json()
    assert m["pattern"] == "rent"
    assert authed.delete(f"/api/ledger-map/{m['id']}").json() == {"ok": True}
    assert authed.post("/api/templates", json={"name": "t1", "body": "Hi {party}", "approved": True}).json()["approved"] == 1
    led = authed.get(f"/api/ledgers?client_id={c['id']}").json()
    assert led["company"] == "Smoke Co" and isinstance(led["ledgers"], list)


def test_telegram_callback_and_unauthorized(office, monkeypatch):
    import asyncio
    from channels import telegram
    office["telegram"].update({"enabled": True, "bot_token": "x", "allowed_user_ids": [555]})
    sent = []

    async def fake_api(method, *, data=None, files=None, timeout=40):
        sent.append((method, data))
        return {}

    monkeypatch.setattr(telegram, "_api", fake_api)
    telegram.register()
    asyncio.run(telegram.handle_update({"message": {"from": {"id": 555}, "chat": {"id": 555}, "text": "/help"}}))
    assert any(m == "sendMessage" and "/client" in d["text"] for m, d in sent)
    seen = {}

    async def fake_incoming(phone, text, file_path, mime):
        seen["phone"] = phone
        return AgentResult(text="")

    ensure_module(monkeypatch, "agents.party_followup", on_incoming=fake_incoming)
    asyncio.run(telegram.handle_update({"callback_query": {"id": "c1", "from": {"id": 999}, "data": "approve:1",
                                                           "message": {"chat": {"id": 999}}}}))
    asyncio.run(telegram.handle_update({"message": {"from": {"id": 999}, "chat": {"id": 999}, "text": "hi"}}))
    assert seen["phone"] == "tg:999"
    notify.unregister_sender("telegram")
