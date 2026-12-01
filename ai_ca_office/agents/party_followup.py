"""Party Follow-up — parties (non-owner numbers) send bills / ask things on WhatsApp.

Files -> pipeline.process_document (ctx.is_owner=False) and pending_docs marked received.
Text -> classified (AI if available, else keywords) and owner is told "party ko kya chahiye".
Reminders to parties are only *drafted* from owner-approved templates (templates.approved=1); never auto-sent.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from agents.base import AgentResult, Context
from core.config import cfg
from core.db import audit, execute, now_iso, q, q1

DEFAULT_TEMPLATES = {
    "monthly_docs": "Namaste {party} ji, {month} ke liye kripya ye documents bhej dein: {docs}. Dhanyavaad – {firm}",
    "pending_reminder": ("Namaste {party} ji, {month} ke {docs} abhi tak nahi mile. Kripya jaldi bhej dein taaki "
                         "return time par file ho sake. Dhanyavaad – {firm}"),
}

_INTENTS: list[tuple[str, list[str], str]] = [
    ("ledger_request", ["ledger", "khata", "statement of account", "account statement", "hisab", "hisaab"],
     "ledger / hisaab statement maang rahe hain"),
    ("balance_query", ["balance", "outstanding", "kitna baki", "kitna baaki", "baki", "baaki", "dues"],
     "balance / outstanding pooch rahe hain"),
    ("payment_info", ["payment", "paisa", "paise", "transfer", "neft", "rtgs", "upi", "cheque"],
     "payment ke baare mein bata/pooch rahe hain"),
    ("invoice_copy", ["invoice copy", "bill copy", "copy of invoice", "bill bhejo", "invoice bhejo"],
     "invoice / bill copy maang rahe hain"),
    ("gst_query", ["gst", "gstr", "2b", "itc", "return"], "GST / return ke baare mein pooch rahe hain"),
    ("tds_query", ["tds", "form 16", "16a", "26as"], "TDS / Form 16A ke baare mein pooch rahe hain"),
    ("docs_sent", ["bhej diya", "bhej di", "sent", "send kar", "attached", "upload"],
     "bata rahe hain ki documents bhej diye"),
]


def norm_phone(p: Any) -> str:
    d = re.sub(r"\D", "", str(p or ""))
    if len(d) == 10:
        d = "91" + d
    return d


def seed_templates() -> int:
    """Insert default (UNAPPROVED) templates. Owner must approve before any reminder is drafted."""
    n = 0
    for name, body in DEFAULT_TEMPLATES.items():
        if not q1("SELECT id FROM templates WHERE name=?", (name,)):
            execute("INSERT OR IGNORE INTO templates(name, body, approved) VALUES(?,?,0)", (name, body))
            n += 1
    return n


def find_party(phone: str) -> dict | None:
    ph = norm_phone(phone)
    if not ph:
        return None
    for p in q("SELECT * FROM parties WHERE phone IS NOT NULL ORDER BY id"):
        if norm_phone(p["phone"]) == ph:
            return p
    return None


def _client_by_phone(phone: str) -> dict | None:
    ph = norm_phone(phone)
    for c in q("SELECT * FROM clients WHERE whatsapp IS NOT NULL"):
        if norm_phone(c["whatsapp"]) == ph:
            return c
    return None


def add_pending(client_id: int, party_id: int | None, month: str, doc_type: str) -> int:
    row = q1("SELECT id FROM pending_docs WHERE client_id=? AND COALESCE(party_id,0)=COALESCE(?,0) AND month=? "
             "AND doc_type=? AND status='awaited'", (client_id, party_id, month, doc_type))
    if row:
        return row["id"]
    return execute("INSERT INTO pending_docs(client_id, party_id, month, doc_type, status, created_at) "
                   "VALUES(?,?,?,?, 'awaited', ?)", (client_id, party_id, month, doc_type, now_iso()))


def pending_list(client_id: int | None = None) -> list[dict]:
    sql = ("SELECT p.*, pt.name AS party_name, pt.phone AS party_phone, c.name AS client_name FROM pending_docs p "
           "LEFT JOIN parties pt ON pt.id=p.party_id LEFT JOIN clients c ON c.id=p.client_id WHERE p.status='awaited'")
    params: list = []
    if client_id is not None:
        sql += " AND p.client_id=?"
        params.append(client_id)
    return q(sql + " ORDER BY p.month, c.name, pt.name", params)


def _mark_received(party: dict | None, client_id: int | None, kind: str | None = None) -> int:
    if not party and not client_id:
        return 0
    if party:
        rows = q("SELECT * FROM pending_docs WHERE party_id=? AND status='awaited' ORDER BY month", (party["id"],))
    else:
        rows = q("SELECT * FROM pending_docs WHERE client_id=? AND party_id IS NULL AND status='awaited' ORDER BY month",
                 (client_id,))
    if kind:
        k = kind.lower()
        key = "bank" if "bank" in k else ("bill" if "bill" in k or "purchase" in k or "sales" in k or "invoice" in k else None)
        if key:
            same = [r for r in rows if key in (r["doc_type"] or "").lower()]
            rows = same or rows
    for r in rows:
        execute("UPDATE pending_docs SET status='received' WHERE id=?", (r["id"],))
    return len(rows)


def classify(text: str) -> tuple[str, str]:
    t = (text or "").lower()
    for intent, kws, desc in _INTENTS:
        if any(re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", t) for k in kws):
            return intent, desc
    return "other", "kuch pooch rahe hain"


async def _notify_owner(text: str) -> None:
    try:
        from core import notify

        await notify.notify_owner(text)
    except Exception:  # noqa: BLE001 — notify missing / channel down: message still logged in result
        pass


async def on_incoming(phone: str, text: str | None, file_path: str | None, mime: str | None) -> AgentResult:
    party = find_party(phone)
    client = None
    if party and party.get("client_id"):
        client = q1("SELECT * FROM clients WHERE id=?", (party["client_id"],))
    if not client:
        client = _client_by_phone(phone)
    who = (party or {}).get("name") or (client or {}).get("name") or f"+{norm_phone(phone)}"
    cid = (client or {}).get("id")
    ctx = Context(actor=norm_phone(phone), channel="whatsapp", client_id=cid, is_owner=False,
                  extra={"party_id": (party or {}).get("id")})

    if file_path:
        if not cid:
            owner_text = f"📥 Unknown number {who} ne file bheji ({mime or 'file'}). Kis client ki hai? File: {file_path}"
            await _notify_owner(owner_text)
            audit("info", actor=ctx.actor, detail={"party_file_unknown": file_path})
            return AgentResult(ok=True, agent="party_followup",
                               text="Dhanyavaad, document mil gaya. CA office jald sampark karega.",
                               data={"owner_text": owner_text, "received": 0})
        try:
            from core import pipeline

            res = await pipeline.process_document(ctx, file_path, mime or "", source="whatsapp", sender=ctx.actor)
        except Exception as e:  # noqa: BLE001
            res = AgentResult(ok=False, text=f"processing error: {e}", agent="pipeline")
        kind = (res.data or {}).get("kind") if isinstance(res.data, dict) else None
        n = _mark_received(party, cid, kind)
        owner_text = (f"📥 {who} ({client['name']}) ne document bheja. {res.text}".strip()
                      + (f" Drafts: {', '.join('#' + str(i) for i in res.draft_ids)}" if res.draft_ids else ""))
        await _notify_owner(owner_text)
        audit("info", client_id=cid, actor=ctx.actor, detail={"party_file": file_path, "pending_received": n})
        return AgentResult(ok=True, agent="party_followup", draft_ids=list(res.draft_ids or []),
                           text="Dhanyavaad 🙏 document mil gaya, CA office check karke entry karega.",
                           data={"owner_text": owner_text, "received": n, "pipeline": res.to_dict()})

    msg = (text or "").strip()
    if not msg:
        return AgentResult(ok=True, agent="party_followup", text="", data={})
    intent, desc = classify(msg)
    model = None
    if intent == "other":
        try:
            from core import ai_router

            r = await ai_router.ask("party_followup", f"Party message: {msg}\nReturn JSON {{\"intent\": one of "
                                    "ledger_request|balance_query|payment_info|invoice_copy|gst_query|tds_query|docs_sent|other,"
                                    " \"summary\": short Hinglish summary}}", json_mode=True)
            if isinstance(r.data, dict):
                intent = r.data.get("intent") or intent
                desc = r.data.get("summary") or desc
                model = r.model
        except Exception:  # noqa: BLE001
            pass
    owner_text = f"💬 {who}{' (' + client['name'] + ')' if client else ''}: party ko kya chahiye — {desc}.\n\"{msg[:300]}\""
    await _notify_owner(owner_text)
    audit("info", client_id=cid, actor=ctx.actor, detail={"party_msg": msg[:500], "intent": intent})
    return AgentResult(ok=True, agent="party_followup", model=model,
                       text="Namaste 🙏 aapka message CA office tak pahunch gaya hai, jald jawab milega.",
                       data={"intent": intent, "owner_text": owner_text, "party_id": (party or {}).get("id"),
                             "client_id": cid})


def _month_label(m: str) -> str:
    try:
        y, mm = int(m[:4]), int(m[5:7])
        return date(y, mm, 1).strftime("%B %Y")
    except (ValueError, TypeError):
        return str(m)


def reminder_drafts() -> list[dict]:
    """Reminder texts for awaited docs — ONLY from approved templates. Owner approves sending."""
    tmpls = q("SELECT * FROM templates WHERE approved=1 ORDER BY CASE name WHEN 'monthly_docs' THEN 0 ELSE 1 END, id")
    if not tmpls:
        return []
    tmpl = tmpls[0]
    firm = cfg("app.firm_name", None) or cfg("app.office_name", None) or "CA Office"
    groups: dict[tuple, dict] = {}
    for r in pending_list():
        key = (r["party_id"], r["client_id"], r["month"])
        g = groups.setdefault(key, {"party_id": r["party_id"], "client_id": r["client_id"], "month": r["month"],
                                    "party": r["party_name"] or r["client_name"], "phone": r["party_phone"],
                                    "docs": [], "pending_ids": []})
        g["docs"].append(r["doc_type"])
        g["pending_ids"].append(r["id"])
    out = []
    for g in groups.values():
        if not g["phone"] and g["client_id"]:
            c = q1("SELECT whatsapp FROM clients WHERE id=?", (g["client_id"],))
            g["phone"] = (c or {}).get("whatsapp")
        vals = {"party": g["party"] or "", "month": _month_label(g["month"]), "docs": ", ".join(g["docs"]),
                "firm": firm, "client": g["party"] or ""}
        try:
            body = tmpl["body"].format(**vals)
        except (KeyError, IndexError, ValueError):
            body = tmpl["body"]
        out.append({"party_id": g["party_id"], "client_id": g["client_id"], "party": g["party"], "phone": g["phone"],
                    "month": g["month"], "docs": g["docs"], "pending_ids": g["pending_ids"], "template": tmpl["name"],
                    "text": body})
    return out
