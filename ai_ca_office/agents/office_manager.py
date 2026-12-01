"""Office Manager — the single front door for owner commands (WhatsApp / Telegram / web chat).

Slash commands + approve/reject/YES are parsed in code. Free text -> AI intent JSON (keyword fallback when no AI).
Client unclear -> ask, never guess. Active client per actor = setting f"active_client:{actor}".
"""
from __future__ import annotations

import difflib
import importlib
import logging
import re
from datetime import date
from typing import Any

from agents.base import AgentResult, Context
from core.db import audit, get_setting, q, q1, set_setting

log = logging.getLogger("office_manager")
AGENT = "office_manager"

HELP = """🤖 *AI CA Office — commands*
/client <naam> — client select karein (/clients = list)
/ledgers [search] — Tally ledgers
/pending — approval waale drafts + awaited docs
approve <id> | reject <id> [reason] | YES <id> (bade amount ke liye)
edit <id> — draft dekhein / app mein edit
/undo <id> — posted entry wapas (confirm maangega)
/reco <client> <YYYY-MM> — GSTR-2B reco (2B file pehle bhejein)
/docs [client] — documents status
/due — agle 30 din ke due dates
/tasks — staff tasks (/task <kaam> <staff> <date>)
/report balances|outstanding|ledgers|monthly
/ai — AI providers status
/log — aaj ka audit log
Seedha likhein: "HDFC se rent 12000 diya" ya bill/photo/voice note bhejein 📎"""

INTENTS = ["entry_command", "report", "gst_question", "tds_question", "task", "due", "docs", "reco",
           "ledgers", "chitchat", "client_switch"]

INTENT_SYSTEM = (
    "You are the office manager of an Indian CA office. Classify the owner's message (Hinglish/English/Hindi). "
    "Reply ONLY JSON: {\"intent\": one of " + ", ".join(INTENTS) + ", \"client\": client name mentioned or null, "
    "\"report_kind\": balances|outstanding|ledger|ledgers|monthly|null, \"ledger\": ledger name or null, "
    "\"reply\": short Hinglish reply only for chitchat}. entry_command = any accounting entry to be made "
    "(payment, receipt, purchase, sale, journal, contra) with an amount."
)


# ------------------------------------------------------------------ helpers
def _mod(name: str):
    return importlib.import_module(name)


def _res(text: str, ok: bool = True, **kw: Any) -> AgentResult:
    return AgentResult(ok=ok, text=text, agent=AGENT, **kw)


def clients() -> list[dict]:
    return q("SELECT * FROM clients ORDER BY name")


def find_client(name: str | None) -> dict | None:
    if not name:
        return None
    name = name.strip().lower()
    if not name:
        return None
    rows = clients()
    for c in rows:
        if c["name"].lower() == name:
            return c
    subs = [c for c in rows if name in c["name"].lower() or c["name"].lower() in name]
    if len(subs) == 1:
        return subs[0]
    names = {c["name"].lower(): c for c in rows}
    m = difflib.get_close_matches(name, list(names), n=1, cutoff=0.75)
    return names[m[0]] if m else None


def get_active_client(actor: str) -> int | None:
    cid = get_setting(f"active_client:{actor}")
    if cid and q1("SELECT id FROM clients WHERE id=?", (cid,)):
        return int(cid)
    return None


def set_active_client(actor: str, client_id: int | None) -> None:
    set_setting(f"active_client:{actor}", client_id)


def resolve_client(ctx: Context) -> int | None:
    """ctx.client_id -> actor's active client -> the only client. None = unclear (ask)."""
    if ctx.client_id and q1("SELECT id FROM clients WHERE id=?", (ctx.client_id,)):
        return ctx.client_id
    cid = get_active_client(ctx.actor)
    if cid is None:
        rows = clients()
        if len(rows) == 1:
            cid = rows[0]["id"]
    ctx.client_id = cid
    return cid


def client_question() -> AgentResult:
    rows = clients()
    if not rows:
        return _res("⏳ Pehle client add karein (App → Clients).", ok=False,
                    needs_input="Koi client nahi hai — app mein client add karein")
    names = ", ".join(c["name"] for c in rows[:10])
    return _res(f"⏳ Kaunse client ke liye? /client <naam>\nClients: {names}", ok=False,
                needs_input="Kaunse client ke liye? /client <naam>")


def _client_name(cid: int | None) -> str:
    r = q1("SELECT name FROM clients WHERE id=?", (cid,)) if cid else None
    return r["name"] if r else "-"


def _int(s: str) -> int | None:
    m = re.search(r"\d+", s or "")
    return int(m.group()) if m else None


def _inr(x: Any) -> str:
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return str(x)
    neg = v < 0
    v = abs(v)
    s = f"{v:.2f}"
    whole, dec = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts) + "," + tail
    out = "₹" + whole + ("" if dec == "00" else "." + dec)
    return "-" + out if neg else out


def _tag(r: AgentResult) -> AgentResult:
    if not r.agent:
        r.agent = AGENT
    return r


# ------------------------------------------------------------------ main entry
async def handle(ctx: Context, text: str | None = None, file_path: str | None = None, mime: str | None = None,
                 audio: tuple[bytes, str] | None = None) -> AgentResult:
    try:
        return await _handle(ctx, text, file_path, mime, audio)
    except Exception as e:  # noqa: BLE001 — never crash the channel
        log.exception("office_manager failed")
        return _res(f"❌ Kuch gadbad hui: {str(e)[:150]}", ok=False)


async def _handle(ctx, text, file_path, mime, audio) -> AgentResult:
    if audio is not None:
        return await _handle_audio(ctx, audio)
    if not ctx.is_owner:
        if file_path or text:
            pf = _mod("agents.party_followup")
            return _tag(await pf.on_incoming(ctx.actor, text, file_path, mime))
        return _res("Sirf owner command de sakta hai.", ok=False)
    if file_path:
        return await _handle_file(ctx, file_path, mime, text)
    text = (text or "").strip()
    if not text:
        return _res("🙂 Kya karna hai? /help likhein.")
    return await _handle_text(ctx, text)


async def _handle_audio(ctx: Context, audio: tuple[bytes, str]) -> AgentResult:
    voice = _mod("agents.voice")
    tr = await voice.transcribe(audio[0], audio[1])
    transcript = (tr.text or "").strip()
    if not tr.ok or not transcript:
        return _res("❌ Voice samajh nahi aaya — dobara bolein ya likh kar bhejein.", ok=False,
                    data={"transcript": transcript})
    inner = await _handle(ctx, transcript, None, None, None)
    inner.data = dict(inner.data or {})
    inner.data["transcript"] = transcript
    confirm = (tr.data or {}).get("confirm")
    if confirm:
        inner.data["confirm"] = confirm
        inner.needs_input = inner.needs_input or confirm
    inner.text = f"🎤 \"{transcript}\"\n{inner.text}"
    if confirm:
        inner.text += f"\n⏳ Confirm: {confirm}"
    return inner


async def _handle_file(ctx: Context, file_path: str, mime: str | None, caption: str | None) -> AgentResult:
    if caption:
        c = find_client(caption)
        if c:
            ctx.client_id = c["id"]
    if resolve_client(ctx) is None:
        r = client_question()
        r.data = {"file_path": file_path}
        return r
    pipeline = _mod("core.pipeline")
    kind_hint = (ctx.extra or {}).get("kind_hint")
    res = await pipeline.process_document(ctx, file_path, mime or "", source=ctx.channel, sender=ctx.actor,
                                          kind_hint=kind_hint)
    return _tag(res)


# ------------------------------------------------------------------ text
_APPROVE_RE = re.compile(r"^/?(approve|yes|reject|edit|undo)\s*#?\s*(\d+)\b\s*(.*)$", re.I)


async def _handle_text(ctx: Context, text: str) -> AgentResult:
    low = text.lower().strip()
    m = _APPROVE_RE.match(text.strip())
    if m:
        word, did, rest = m.group(1).lower(), int(m.group(2)), m.group(3).strip()
        if word == "approve":
            return await _approve(ctx, did, None)
        if word == "yes":
            return await _approve(ctx, did, "YES")
        if word == "reject":
            return _reject(ctx, did, rest)
        if word == "edit":
            return _edit(did)
        if word == "undo":
            return await _undo(ctx, did, rest)
    if low.startswith("/"):
        return await _slash(ctx, text)
    return await _free_text(ctx, text)


async def _slash(ctx: Context, text: str) -> AgentResult:
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower().lstrip("/").split("@")[0]
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd in ("help", "start", "h"):
        return _res(HELP)
    if cmd == "client":
        return _switch_client(ctx, arg)
    if cmd == "clients":
        return _list_clients(ctx)
    if cmd == "ledgers":
        return await _ledgers(ctx, arg)
    if cmd == "pending":
        return _pending(ctx)
    if cmd == "undo":
        did = _int(arg)
        if did is None:
            return _res("⏳ /undo <draft id> likhein", ok=False)
        return await _undo(ctx, did, arg.split(maxsplit=1)[1] if len(arg.split()) > 1 else "")
    if cmd == "reco":
        return await _reco(ctx, arg)
    if cmd == "docs":
        return _docs(ctx, arg)
    if cmd == "due":
        return _due(ctx, _int(arg) or 30)
    if cmd == "tasks":
        return _tasks()
    if cmd == "task":
        if not arg:
            return _tasks()
        st = _mod("agents.staff_task")
        return _tag(await st.from_command(ctx, arg))
    if cmd == "done":
        did = _int(arg)
        if did is None:
            return _res("⏳ /done <task id>", ok=False)
        _mod("agents.staff_task").done(did)
        return _res(f"✅ Task #{did} done")
    if cmd == "ai":
        return _ai_status()
    if cmd == "log":
        return _log_today()
    if cmd == "report":
        return await _report(ctx, arg or "balances", arg)
    if cmd in ("approve", "reject", "yes", "edit"):
        return await _handle_text(ctx, f"{cmd} {arg}")
    return _res(f"❓ '{cmd}' command nahi pata. /help dekhein.", ok=False)


# ------------------------------------------------------------------ approval actions
async def _approve(ctx: Context, did: int, confirm: str | None) -> AgentResult:
    if not ctx.is_owner:
        return _res("❌ Sirf owner approve kar sakta hai.", ok=False)
    approval = _mod("core.approval")
    return _tag(await approval.approve(did, ctx.actor, confirm=confirm))


def _reject(ctx: Context, did: int, reason: str) -> AgentResult:
    if not ctx.is_owner:
        return _res("❌ Sirf owner reject kar sakta hai.", ok=False)
    approval = _mod("core.approval")
    return _tag(approval.reject(did, ctx.actor, reason or ""))


def _edit(did: int) -> AgentResult:
    approval = _mod("core.approval")
    d = approval.get_draft(did)
    if not d:
        return _res(f"❌ Draft #{did} nahi mila", ok=False)
    prev = approval.preview_text(d)
    return _res(f"✏️ Draft #{did} — app mein Drafts → #{did} kholkar edit karein, ya naya command bhejein.\n{prev}",
                data={"draft_id": did})


async def _undo(ctx: Context, did: int, rest: str) -> AgentResult:
    if not ctx.is_owner:
        return _res("❌ Sirf owner undo kar sakta hai.", ok=False)
    approval = _mod("core.approval")
    confirm = rest.strip().lower() in ("yes", "confirm", "haan", "y")
    r = await approval.undo(did, ctx.actor, confirm=confirm)
    if r.needs_input and not confirm:
        r.text = (r.text or r.needs_input) + f"\nConfirm: /undo {did} YES"
    return _tag(r)


# ------------------------------------------------------------------ clients
def _switch_client(ctx: Context, name: str) -> AgentResult:
    if not name:
        return _list_clients(ctx)
    c = find_client(name)
    if not c:
        names = ", ".join(x["name"] for x in clients()[:10]) or "koi nahi"
        return _res(f"❌ '{name}' client nahi mila. Clients: {names}", ok=False,
                    needs_input="Kaunse client ke liye? /client <naam>")
    set_active_client(ctx.actor, c["id"])
    ctx.client_id = c["id"]
    audit("info", client_id=c["id"], actor=ctx.actor, detail=f"active client -> {c['name']}")
    return _res(f"✅ Active client: {c['name']}" + (f" ({c['tally_company']})" if c.get("tally_company") else ""),
                data={"client": c})


def _list_clients(ctx: Context) -> AgentResult:
    rows = clients()
    if not rows:
        return _res("Koi client nahi. App → Clients mein add karein.")
    active = get_active_client(ctx.actor)
    lines = [("👉 " if c["id"] == active else "• ") + c["name"] for c in rows]
    return _res("Clients:\n" + "\n".join(lines) + "\n/client <naam> se select karein", data={"clients": rows})


# ------------------------------------------------------------------ info commands
async def _ledgers(ctx: Context, search: str) -> AgentResult:
    cid = resolve_client(ctx)
    if cid is None:
        return client_question()
    c = q1("SELECT * FROM clients WHERE id=?", (cid,)) or {}
    tc = _mod("core.tally_client")
    tally = tc.get_tally()
    company = c.get("tally_company") or await tally.active_company() or ""
    ledgers = await tally.ledgers(company)
    if search:
        s = search.lower()
        ledgers = [l for l in ledgers if s in str(l.get("name", "")).lower() or s in str(l.get("parent", "")).lower()]
    lines = [f"• {l.get('name')} ({l.get('parent', '')})" + (f" {_inr(l['closing'])}" if l.get("closing") else "")
             for l in ledgers[:40]]
    more = f"\n…aur {len(ledgers) - 40}" if len(ledgers) > 40 else ""
    return _res(f"📒 {company} — {len(ledgers)} ledgers\n" + "\n".join(lines) + more,
                data={"company": company, "ledgers": ledgers})


def _pending(ctx: Context) -> AgentResult:
    rows = q("SELECT d.id, d.voucher_type, d.amount, d.status, c.name AS client_name FROM drafts d "
             "LEFT JOIN clients c ON c.id=d.client_id WHERE d.status IN ('awaiting_approval','checker_failed','draft') "
             "ORDER BY d.id")
    lines = []
    for d in rows[:30]:
        icon = "⏳" if d["status"] == "awaiting_approval" else ("❌" if d["status"] == "checker_failed" else "📝")
        lines.append(f"{icon} #{d['id']} {d['client_name'] or '-'} {d['voucher_type'] or ''} {_inr(d['amount'])}")
    docs: list[dict] = []
    try:
        docs = _mod("agents.party_followup").pending_list()
    except Exception:  # noqa: BLE001
        pass
    txt = ("⏳ Approval pending:\n" + "\n".join(lines)) if lines else "✅ Koi draft pending nahi."
    if docs:
        txt += f"\n📎 Awaited docs: {len(docs)}"
    if any(d["status"] == "awaiting_approval" for d in rows):
        txt += "\nApprove: approve <id>"
    return _res(txt, data={"drafts": rows, "pending_docs": docs, "resend_buttons": True},
                draft_ids=[d["id"] for d in rows if d["status"] == "awaiting_approval"])


def _docs(ctx: Context, arg: str) -> AgentResult:
    cid = None
    if arg:
        c = find_client(arg)
        if not c:
            return _res(f"❌ '{arg}' client nahi mila", ok=False)
        cid = c["id"]
    else:
        cid = resolve_client(ctx)
        if cid is None:
            return client_question()
    rows = q("SELECT id, kind, status, file_path, created_at FROM documents WHERE client_id=? ORDER BY id DESC LIMIT 15",
             (cid,))
    counts = q("SELECT status, COUNT(*) n FROM documents WHERE client_id=? GROUP BY status", (cid,))
    summary = ", ".join(f"{r['status']}: {r['n']}" for r in counts) or "koi document nahi"
    lines = [f"• #{r['id']} {r['kind'] or ''} — {r['status']}" for r in rows[:10]]
    return _res(f"📂 {_client_name(cid)} docs — {summary}\n" + "\n".join(lines), data={"documents": rows})


def _due(ctx: Context, days: int) -> AgentResult:
    cc = _mod("agents.compliance_calendar")
    rows = cc.upcoming(days=days, client_id=None)
    if not rows:
        return _res(f"✅ Agle {days} din mein koi due date nahi.", data={"due": []})
    lines = []
    for r in rows[:25]:
        nm = r.get("client_name") or _client_name(r.get("client_id"))
        lines.append(f"📅 {r.get('due_date')} {r.get('return_type')} {r.get('period', '')} — {nm} ({r.get('status')})")
    return _res(f"Agle {days} din ke due dates:\n" + "\n".join(lines), data={"due": rows})


def _tasks() -> AgentResult:
    st = _mod("agents.staff_task")
    rows = st.list_tasks("open")
    if not rows:
        return _res("✅ Koi open task nahi.", data={"tasks": []})
    lines = [f"• #{t['id']} {t['title']} → {t.get('assignee') or '-'} ({t.get('deadline') or 'no date'})" for t in rows[:25]]
    return _res("📋 Open tasks:\n" + "\n".join(lines) + "\n/done <id>", data={"tasks": rows})


def _ai_status() -> AgentResult:
    try:
        st = _mod("core.ai_router").providers_status()
    except Exception as e:  # noqa: BLE001
        return _res(f"❌ AI status nahi mila: {e}", ok=False)
    lines = []
    for p in st:
        icon = "✅" if p.get("configured") else "➖"
        if p.get("last_error"):
            icon = "⚠️"
        lines.append(f"{icon} {p.get('provider')}" + (f" — {str(p['last_error'])[:60]}" if p.get("last_error") else ""))
    return _res("🤖 AI providers:\n" + "\n".join(lines), data={"providers": st})


def _log_today() -> AgentResult:
    today = date.today().isoformat()
    rows = q("SELECT * FROM audit_log WHERE created_at LIKE ? ORDER BY id", (today + "%",))
    if not rows:
        return _res("📜 Aaj koi activity nahi.", data={"log": []})
    lines = [f"{r['created_at'][11:16]} {r['action']}" + (f" #{r['draft_id']}" if r["draft_id"] else "")
             + f" ({r['actor']})" for r in rows[-25:]]
    return _res(f"📜 Aaj ka log ({len(rows)}):\n" + "\n".join(lines), data={"log": rows})


async def _reco(ctx: Context, arg: str) -> AgentResult:
    month = None
    m = re.search(r"(20\d\d)[-/](\d{1,2})", arg or "")
    if m:
        month = f"{m.group(1)}-{int(m.group(2)):02d}"
        arg = (arg[:m.start()] + arg[m.end():]).strip()
    if arg:
        c = find_client(arg)
        if not c:
            return _res(f"❌ '{arg}' client nahi mila", ok=False)
        ctx.client_id = c["id"]
    cid = resolve_client(ctx)
    if cid is None:
        return client_question()
    if not month:
        return _res("⏳ Month bhi likhein: /reco <client> YYYY-MM", ok=False, needs_input="Kaunsa month? YYYY-MM")
    doc = q1("SELECT * FROM documents WHERE client_id=? AND kind='gstr2b' AND (month=? OR month IS NULL) "
             "ORDER BY id DESC LIMIT 1", (cid, month))
    if not doc or not doc.get("file_path"):
        return _res(f"📎 {_client_name(cid)} ka {month} GSTR-2B (JSON/Excel) bhejein ya app → Reco mein upload karein.",
                    ok=False, needs_input="GSTR-2B file bhejein")
    gst = _mod("agents.gst_agent")
    return _tag(await gst.reco_2b(cid, month, doc["file_path"]))


async def _report(ctx: Context, kind: str, raw: str = "", ledger: str | None = None) -> AgentResult:
    k = (kind or "").split()[0].lower() if kind else "balances"
    alias = {"balance": "balances", "cash": "balances", "bank": "balances", "outstanding": "outstanding",
             "debtors": "outstanding", "creditors": "outstanding", "ledger": "ledger", "ledgers": "ledgers",
             "monthly": "monthly", "mis": "monthly", "sales": "monthly", "purchase": "monthly"}
    k = alias.get(k, k)
    cid = resolve_client(ctx)
    if cid is None:
        return client_question()
    mis = _mod("agents.mis_reports")
    kw: dict[str, Any] = {}
    if k == "ledger":
        name = ledger or " ".join((raw or "").split()[1:])
        if not name:
            return _res("⏳ Kaunsa ledger? /report ledger <naam>", ok=False, needs_input="Ledger ka naam?")
        kw["name"] = name
    return _tag(await mis.report(ctx, k, **kw))


# ------------------------------------------------------------------ free text / intents
_KW = [
    ("due", r"\b(due|deadline|last date|kab tak|return.*(date|kab))\b"),
    ("reco", r"\b(reco|reconcil|2b)\b"),
    ("tds_question", r"\b(tds|194[a-z]?|206|26as)\b"),
    ("gst_question", r"\b(gst|itc|rcm|hsn|igst|cgst|sgst|gstr|17\(5\)|input tax)\b.*(\?|kya|kaise|kitna|rate|section|eligible|allowed|lagega)"),
    ("task", r"\b(task|kaam do|assign|staff|ko bolo|ko kaho)\b"),
    ("report", r"\b(balance|outstanding|debtors|creditors|report|mis|kitna bacha|bank mein kitna|cash kitna)\b"),
    ("ledgers", r"\b(ledgers|ledger list|khate)\b"),
    ("docs", r"\b(docs|documents|bills aaye|kitne bill)\b"),
]
_ENTRY_RE = re.compile(r"\b(se|ko|paid|pay|payment|received|receive|rent|salary|purchase|sale|sold|bought|entry|diya|"
                       r"liya|mila|bheja|jama|nikala|kharida|becha|bill|cash|bank|hdfc|sbi|icici|axis|contra|journal)\b",
                       re.I)
_AMOUNT_RE = re.compile(r"\d[\d,]*(\.\d+)?\s*(k|lakh|lac|l|cr|hazar|hazaar|thousand)?\b", re.I)


def keyword_intent(text: str) -> dict:
    low = text.lower()
    out: dict[str, Any] = {"intent": "chitchat", "client": None}
    m = re.match(r"^(switch to|client)\s+(.+)$", low)
    if m:
        return {"intent": "client_switch", "client": m.group(2).strip()}
    for intent, pat in _KW:
        if re.search(pat, low):
            out["intent"] = intent
            break
    if out["intent"] in ("chitchat", "report", "docs") and _AMOUNT_RE.search(low) and _ENTRY_RE.search(low) \
            and not re.search(r"\b(report|outstanding|kitna)\b", low):
        out["intent"] = "entry_command"
    if out["intent"] == "report":
        for k in ("outstanding", "debtors", "creditors", "monthly", "ledger"):
            if k in low:
                out["report_kind"] = k
                break
        else:
            out["report_kind"] = "balances"
    # client mentioned by name?
    for c in clients():
        if c["name"].lower() in low:
            out["client"] = c["name"]
            break
    return out


async def classify(text: str) -> dict:
    names = ", ".join(c["name"] for c in clients()[:30])
    try:
        ai = _mod("core.ai_router")
        r = await ai.ask(AGENT, f"Clients: {names or 'none'}\nMessage: {text}", system=INTENT_SYSTEM,
                         json_mode=True, timeout=30)
        data = r.data if isinstance(r.data, dict) else ai.parse_json_loose(r.text)
        if isinstance(data, dict) and data.get("intent") in INTENTS:
            data["_model"] = r.model
            return data
    except Exception as e:  # noqa: BLE001  (AIUnavailable or bad JSON -> rules)
        log.info("intent AI unavailable, keyword fallback: %s", e)
    return keyword_intent(text)


def tds_table_answer(text: str) -> AgentResult | None:
    """Rule answer from skills/tds_rates table (section number or nature keyword)."""
    try:
        tds = _mod("agents.tds_agent")
        rates = tds.load_rates()
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r"\b(19[2-6][a-z]{0,2}|206a[a-z]?)\b", text.lower())
    rows: list[dict] = []
    if m:
        sec = m.group(1)
        rows = [r for r in rates if re.sub(r"[^a-z0-9]", "", str(r.get("section", "")).lower()).startswith(sec)
                and not re.sub(r"[^a-z0-9]", "", str(r.get("section", "")).lower())[len(sec):len(sec) + 1].isdigit()]
    if not rows and hasattr(tds, "detect_nature"):
        row, _kw = tds.detect_nature(text, rates)
        rows = [row] if row else []
    if not rows:
        return None
    parts = []
    for row in rows[:4]:
        lim = []
        if row.get("single"):
            lim.append(f"single {_inr(row['single'])}")
        if row.get("aggregate"):
            lim.append(f"saal mein {_inr(row['aggregate'])}")
        rate = f"{row.get('rate_ind')}%"
        if row.get("rate_other") not in (None, row.get("rate_ind")):
            rate += f" (ind/HUF), {row.get('rate_other')}% (others)"
        parts.append(f"📘 Sec {row['section']} — {row.get('nature', '')}: {rate}"
                     + (f"; threshold {', '.join(lim)}" if lim else ""))
    txt = "\n".join(parts) + "\nPAN nahi to 206AA (20%). ⚠️ Latest notification se verify karein."
    return _res(txt, data={"tds": [{k: v for k, v in r.items() if k != "keywords"} for r in rows]})


async def _free_text(ctx: Context, text: str) -> AgentResult:
    intent = await classify(text)
    kind = intent.get("intent", "chitchat")
    cname = intent.get("client")
    if cname:
        c = find_client(cname)
        if c:
            ctx.client_id = c["id"]
            if kind == "client_switch":
                return _switch_client(ctx, c["name"])
        elif kind == "client_switch":
            return _switch_client(ctx, cname)

    if kind == "entry_command":
        if resolve_client(ctx) is None:
            return client_question()
        pipeline = _mod("core.pipeline")
        return _tag(await pipeline.process_command_draft(ctx, text))
    if kind == "report":
        return await _report(ctx, intent.get("report_kind") or "balances", text, ledger=intent.get("ledger"))
    if kind == "gst_question":
        return _tag(await _mod("agents.gst_agent").answer(ctx, text))
    if kind == "tds_question":
        tds = _mod("agents.tds_agent")
        if hasattr(tds, "answer"):
            return _tag(await tds.answer(ctx, text))
        table = tds_table_answer(text)
        if table:
            return table
        return _tag(await _mod("agents.gst_agent").answer(ctx, text))
    if kind == "task":
        return _tag(await _mod("agents.staff_task").from_command(ctx, text))
    if kind == "due":
        return _due(ctx, 30)
    if kind == "docs":
        return _docs(ctx, "")
    if kind == "reco":
        return await _reco(ctx, text if re.search(r"20\d\d[-/]\d", text) else "")
    if kind == "ledgers":
        return await _ledgers(ctx, intent.get("ledger") or "")
    if kind == "client_switch":
        return _switch_client(ctx, cname or "")
    reply = intent.get("reply") or "🙂 Namaste! Entry ke liye likhein jaise \"HDFC se rent 12000 diya\", ya bill bhejein. /help"
    return _res(reply, model=intent.get("_model"))
