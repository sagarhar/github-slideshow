"""Approval gate — HARD RULES in code (CONTRACTS.md).

Koi bhi Tally create/alter/delete sirf `approve()` / `undo()` se hota hai:
  * expiry (app.approval_expiry_hours)
  * checker_failed draft approve nahi ho sakta
  * amount > app.big_amount_limit -> confirm="YES" zaroori
  * company lock: client.tally_company Tally mein loaded hona chahiye
  * backup reminder: aaj ki pehli posting se pehle
  * audit log har step ka
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from agents.base import AgentResult, Context, r2
from core.config import cfg
from core.db import audit, execute, get_setting, now_iso, q, q1, set_setting

OPEN_STATUSES = ("draft", "awaiting_approval", "checker_failed")


# ---------------------------------------------------------------- helpers
def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _loads(s: Any) -> Any:
    if s is None or isinstance(s, (dict, list)):
        return s
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return None


def voucher_amount(voucher: dict) -> float:
    return r2(sum(r2(l.get("dr")) for l in (voucher.get("lines") or [])))


def _inr(x: float) -> str:
    """Indian grouping: 1,20,000.50"""
    x = r2(x)
    neg = x < 0
    x = abs(x)
    whole = int(x)
    frac = round((x - whole) * 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        s = head + "," + tail
    out = s + (f".{frac:02d}" if frac else "")
    return ("-" if neg else "") + out


def _client(client_id: int | None) -> dict | None:
    if not client_id:
        return None
    return q1("SELECT * FROM clients WHERE id=?", (client_id,))


def _is_authorised(actor: str) -> bool:
    """Owner numbers / telegram ids / web (PIN session) only."""
    a = str(actor or "").strip().lower()
    if not a:
        return False
    if a in ("web", "owner", "admin") or a.startswith("web"):
        return True
    digits = re.sub(r"\D", "", a)
    if not digits:
        return False
    owners = [re.sub(r"\D", "", str(n)) for n in (cfg("whatsapp.owner_numbers", []) or [])]
    tg = [re.sub(r"\D", "", str(n)) for n in (cfg("telegram.allowed_user_ids", []) or [])]
    return digits in [o for o in owners + tg if o]


def _decode(row: dict | None) -> dict | None:
    if not row:
        return None
    d = dict(row)
    d["voucher"] = _loads(d.get("voucher")) or {}
    d["checker_result"] = _loads(d.get("checker_result"))
    c = _client(d.get("client_id"))
    d["client_name"] = c["name"] if c else None
    return d


def _try_xml(voucher: dict, company: str | None) -> str | None:
    try:
        from core.tally_client import build_voucher_xml
        return build_voucher_xml(voucher, company or "")
    except Exception:  # noqa: BLE001 - xml is cosmetic at draft time
        return None


# ---------------------------------------------------------------- drafts
def create_draft(ctx: Context, voucher: dict, *, document_id=None, command: str = "", maker_model=None) -> int:
    amount = voucher_amount(voucher)
    hours = float(cfg("app.approval_expiry_hours", 24) or 24)
    expires = (datetime.now() + timedelta(hours=hours)).replace(microsecond=0).isoformat()
    big = 1 if amount > float(cfg("app.big_amount_limit", 100000) or 100000) else 0
    c = _client(ctx.client_id)
    ts = now_iso()
    did = execute(
        "INSERT INTO drafts(client_id,document_id,voucher_type,voucher,xml,amount,maker_model,status,command,"
        "requested_by,needs_big_confirm,big_confirmed,expires_at,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
        (ctx.client_id, document_id, voucher.get("voucher_type"), _dumps(voucher),
         _try_xml(voucher, c.get("tally_company") if c else None), amount, maker_model, "draft", command or "",
         ctx.actor, big, expires, ts, ts))
    audit("created", draft_id=did, client_id=ctx.client_id, actor=ctx.actor, model=maker_model,
          detail={"voucher_type": voucher.get("voucher_type"), "amount": amount, "command": command or None,
                  "document_id": document_id})
    return did


def set_checker_result(draft_id, result: dict, checker_model: str | None) -> None:
    d = q1("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not d:
        return
    passed = bool(result.get("passed"))
    status = "awaiting_approval" if passed else "checker_failed"
    execute("UPDATE drafts SET checker_result=?, checker_model=?, status=?, updated_at=? WHERE id=?",
            (_dumps(result), checker_model, status, now_iso(), draft_id))
    audit("checked", draft_id=draft_id, client_id=d["client_id"], actor="checker", model=checker_model,
          detail={"passed": passed, "issues": result.get("issues", [])})


def update_voucher(draft_id, voucher: dict, actor: str) -> None:
    d = q1("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not d:
        raise ValueError(f"Draft #{draft_id} nahi mila")
    if d["status"] in ("posted", "approved", "undone"):
        raise ValueError(f"Draft #{draft_id} already {d['status']} — edit nahi ho sakta")
    amount = voucher_amount(voucher)
    big = 1 if amount > float(cfg("app.big_amount_limit", 100000) or 100000) else 0
    hours = float(cfg("app.approval_expiry_hours", 24) or 24)
    expires = (datetime.now() + timedelta(hours=hours)).replace(microsecond=0).isoformat()
    c = _client(d["client_id"])
    execute("UPDATE drafts SET voucher=?, voucher_type=?, amount=?, xml=?, status='draft', checker_result=NULL,"
            " needs_big_confirm=?, big_confirmed=0, expires_at=?, updated_at=? WHERE id=?",
            (_dumps(voucher), voucher.get("voucher_type"), amount,
             _try_xml(voucher, c.get("tally_company") if c else None), big, expires, now_iso(), draft_id))
    audit("edited", draft_id=draft_id, client_id=d["client_id"], actor=actor,
          detail={"amount": amount, "old_amount": d["amount"]})


def get_draft(draft_id) -> dict | None:
    return _decode(q1("SELECT * FROM drafts WHERE id=?", (draft_id,)))


def list_drafts(status: str | None = None, client_id: int | None = None, limit=100) -> list[dict]:
    sql, params = "SELECT * FROM drafts WHERE 1=1", []
    if status:
        sql += " AND status=?"
        params.append(status)
    if client_id:
        sql += " AND client_id=?"
        params.append(client_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    return [_decode(r) for r in q(sql, params)]


def expire_old() -> int:
    now = now_iso()
    rows = q(f"SELECT id, client_id FROM drafts WHERE status IN ({','.join('?' * len(OPEN_STATUSES))})"
             " AND expires_at IS NOT NULL AND expires_at < ?", (*OPEN_STATUSES, now))
    for r in rows:
        execute("UPDATE drafts SET status='expired', updated_at=? WHERE id=?", (now, r["id"]))
        audit("expired", draft_id=r["id"], client_id=r["client_id"], actor="system")
    return len(rows)


def backup_reminder_due() -> bool:
    """True if aaj abhi tak koi posting nahi hui aur reminder aaj nahi dikhaya (marks shown)."""
    today = date.today().isoformat()
    if get_setting("backup_reminder_shown") == today:
        return False
    posted = q1("SELECT id FROM audit_log WHERE action='posted' AND substr(created_at,1,10)=? LIMIT 1", (today,))
    if posted:
        return False
    set_setting("backup_reminder_shown", today)
    return True


# ---------------------------------------------------------------- preview
def preview_text(draft: dict) -> str:
    v = draft.get("voucher") or {}
    if isinstance(v, str):
        v = _loads(v) or {}
    client = draft.get("client_name") or (_client(draft.get("client_id")) or {}).get("name") or "-"
    lines = [f"📝 Draft #{draft.get('id')} — {client}",
             f"{v.get('voucher_type') or draft.get('voucher_type')} | {v.get('date', '')}"
             + (f" | Ref {v['voucher_no']}" if v.get("voucher_no") else "")]
    if v.get("party"):
        lines.append(f"Party: {v['party']}")
    for l in v.get("lines") or []:
        if r2(l.get("dr")):
            lines.append(f"  Dr {l.get('ledger')}  ₹{_inr(l.get('dr'))}")
    for l in v.get("lines") or []:
        if r2(l.get("cr")):
            lines.append(f"  Cr {l.get('ledger')}  ₹{_inr(l.get('cr'))}")
    amount = draft.get("amount") if draft.get("amount") is not None else voucher_amount(v)
    lines.append(f"Total: ₹{_inr(amount or 0)}")
    if v.get("narration"):
        lines.append(f"Narration: {v['narration'][:120]}")
    tds = v.get("tds")
    if isinstance(tds, dict) and tds.get("section"):
        lines.append(f"⚠️ TDS {tds.get('section')} @{tds.get('rate')}% ₹{_inr(tds.get('amount') or 0)} check karein")
    if v.get("itc_blocked"):
        lines.append(f"⚠️ ITC: {v['itc_blocked']}")
    cr = draft.get("checker_result")
    if isinstance(cr, str):
        cr = _loads(cr)
    if isinstance(cr, dict):
        if cr.get("passed"):
            lines.append("Checker: ✅ OK")
        else:
            lines.append("Checker: ❌ " + "; ".join(cr.get("issues") or [])[:300])
        warns = cr.get("warnings") or []
        if warns:
            lines.append("Note: " + "; ".join(warns)[:300])
    if draft.get("needs_big_confirm") and not draft.get("big_confirmed"):
        lines.append(f"⚠️ Bada amount — approve ke saath YES likhein (YES {draft.get('id')})")
    return "\n".join(lines)


# ---------------------------------------------------------------- company lock
async def _company_lock(tally, client: dict | None) -> tuple[str | None, str | None]:
    """Returns (exact_company_name, error_text)."""
    if not client:
        return None, "Client set nahi hai — posting block."
    want = (client.get("tally_company") or "").strip()
    if not want:
        return None, f"Client '{client['name']}' ka Tally company naam set nahi — posting block."
    try:
        companies = await tally.companies()
    except Exception as e:  # noqa: BLE001
        return None, f"Tally se company list nahi mili ({e}) — posting block."
    for c in companies or []:
        if str(c).strip().lower() == want.lower():
            return str(c), None
    try:
        active = await tally.active_company()
    except Exception:  # noqa: BLE001
        active = None
    return None, (f"🔒 Company lock: Tally mein '{want}' open nahi hai (active: {active or '-'}). "
                  f"Sahi company kholein, phir approve karein.")


# ---------------------------------------------------------------- approve / reject / undo
async def approve(draft_id: int, actor: str, confirm: str | None = None) -> AgentResult:
    res = AgentResult(agent="approval")
    d = get_draft(draft_id)
    if not d:
        return AgentResult(ok=False, text=f"Draft #{draft_id} nahi mila.", agent="approval")
    cid = d["client_id"]
    if not _is_authorised(actor):
        audit("info", draft_id=draft_id, client_id=cid, actor=actor, detail="unauthorised approve attempt")
        return AgentResult(ok=False, text="Sirf owner approve kar sakte hain.", agent="approval")
    st = d["status"]
    if st == "checker_failed":
        return AgentResult(ok=False, text=f"Draft #{draft_id} checker mein fail hai — pehle edit karein, approve nahi ho sakta.",
                           agent="approval")
    if st != "awaiting_approval":
        return AgentResult(ok=False, text=f"Draft #{draft_id} ka status '{st}' hai — approve nahi ho sakta.",
                           agent="approval")
    if d.get("expires_at") and d["expires_at"] < now_iso():
        execute("UPDATE drafts SET status='expired', updated_at=? WHERE id=?", (now_iso(), draft_id))
        audit("expired", draft_id=draft_id, client_id=cid, actor="system")
        return AgentResult(ok=False, text=f"Draft #{draft_id} expire ho gaya (24 ghante). Dobara bhejein.",
                           agent="approval")
    if d["needs_big_confirm"] and not d["big_confirmed"]:
        if str(confirm or "").strip().upper() != "YES":
            return AgentResult(ok=False, agent="approval", data={"draft_id": draft_id},
                               text=f"₹{_inr(d['amount'])} bada amount hai.",
                               needs_input=f"Draft #{draft_id}: ₹{_inr(d['amount'])} confirm karne ke liye 'YES {draft_id}' bhejein.")
        execute("UPDATE drafts SET big_confirmed=1, updated_at=? WHERE id=?", (now_iso(), draft_id))
        audit("info", draft_id=draft_id, client_id=cid, actor=actor, detail="big amount confirmed YES")

    from core import tally_client
    tally = tally_client.get_tally()
    client = _client(cid)
    company, err = await _company_lock(tally, client)
    if err:
        audit("info", draft_id=draft_id, client_id=cid, actor=actor, detail=f"company lock: {err}")
        return AgentResult(ok=False, text=err, agent="approval")

    prefix = ""
    if backup_reminder_due():
        prefix = "💾 Aaj ki pehli posting — Tally ka backup le liya? (Gateway > Data > Backup)\n"

    execute("UPDATE drafts SET status='approved', updated_at=? WHERE id=?", (now_iso(), draft_id))
    audit("approved", draft_id=draft_id, client_id=cid, actor=actor, detail={"amount": d["amount"]})
    voucher = d["voucher"]
    try:
        out = await tally.post_voucher(voucher, company)
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "message": str(e)}
    if not out or not out.get("ok"):
        msg = (out or {}).get("message") or "unknown error"
        execute("UPDATE drafts SET status='post_failed', updated_at=? WHERE id=?", (now_iso(), draft_id))
        audit("post_failed", draft_id=draft_id, client_id=cid, actor=actor, detail=msg)
        return AgentResult(ok=False, text=prefix + f"❌ Tally posting fail: {msg}", agent="approval",
                           data={"draft_id": draft_id, "tally": out})
    guid, vno = out.get("guid"), out.get("voucher_no")
    voucher = dict(voucher)
    voucher["_tally"] = {"guid": guid, "voucher_no": vno, "company": company, "posted_at": now_iso()}
    execute("UPDATE drafts SET status='posted', voucher=?, xml=COALESCE(?, xml), updated_at=? WHERE id=?",
            (_dumps(voucher), _try_xml(d["voucher"], company), now_iso(), draft_id))
    audit("posted", draft_id=draft_id, client_id=cid, actor=actor, voucher_no=vno, guid=guid,
          detail={"company": company, "amount": d["amount"]})
    if d.get("document_id"):
        execute("UPDATE documents SET status='entered' WHERE id=?", (d["document_id"],))
    res.text = prefix + f"✅ Draft #{draft_id} Tally ({company}) mein post ho gaya. Voucher no: {vno or '-'}"
    res.data = {"draft_id": draft_id, "guid": guid, "voucher_no": vno, "company": company}
    return res


def reject(draft_id: int, actor: str, reason: str = "") -> AgentResult:
    d = q1("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not d:
        return AgentResult(ok=False, text=f"Draft #{draft_id} nahi mila.", agent="approval")
    if d["status"] not in OPEN_STATUSES + ("post_failed",):
        return AgentResult(ok=False, text=f"Draft #{draft_id} ka status '{d['status']}' — reject nahi ho sakta.",
                           agent="approval")
    execute("UPDATE drafts SET status='rejected', updated_at=? WHERE id=?", (now_iso(), draft_id))
    audit("rejected", draft_id=draft_id, client_id=d["client_id"], actor=actor, detail=reason or None)
    if d.get("document_id"):
        execute("UPDATE documents SET status='rejected' WHERE id=? AND status!='entered'", (d["document_id"],))
    return AgentResult(text=f"❌ Draft #{draft_id} reject kar diya." + (f" ({reason})" if reason else ""),
                       agent="approval", data={"draft_id": draft_id})


async def undo(draft_id: int, actor: str, confirm: bool = False) -> AgentResult:
    d = get_draft(draft_id)
    if not d:
        return AgentResult(ok=False, text=f"Draft #{draft_id} nahi mila.", agent="approval")
    if not _is_authorised(actor):
        return AgentResult(ok=False, text="Sirf owner undo kar sakte hain.", agent="approval")
    if d["status"] != "posted":
        return AgentResult(ok=False, text=f"Draft #{draft_id} posted nahi hai (status '{d['status']}').",
                           agent="approval")
    v = d["voucher"]
    info = v.get("_tally") or {}
    guid = info.get("guid")
    if not guid:
        row = q1("SELECT tally_guid FROM audit_log WHERE draft_id=? AND action='posted' ORDER BY id DESC LIMIT 1",
                 (draft_id,))
        guid = row and row["tally_guid"]
    if not guid:
        return AgentResult(ok=False, text=f"Draft #{draft_id} ka Tally GUID nahi mila — Tally mein manually delete karein.",
                           agent="approval")
    if not confirm:
        return AgentResult(ok=True, agent="approval", data={"draft_id": draft_id},
                           text=f"Undo: {v.get('voucher_type')} ₹{_inr(d['amount'])} ({v.get('date')}) Tally se delete hoga.",
                           needs_input=f"Pakka Draft #{draft_id} ka voucher Tally se delete karein? Confirm karein.")
    from core import tally_client
    tally = tally_client.get_tally()
    company, err = await _company_lock(tally, _client(d["client_id"]))
    if err:
        return AgentResult(ok=False, text=err, agent="approval")
    try:
        out = await tally.delete_voucher(guid, company, v.get("voucher_type") or d["voucher_type"], v.get("date") or "")
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "message": str(e)}
    if not out or not out.get("ok"):
        msg = (out or {}).get("message") or "unknown error"
        audit("info", draft_id=draft_id, client_id=d["client_id"], actor=actor, guid=guid, detail=f"undo failed: {msg}")
        return AgentResult(ok=False, text=f"Undo fail: {msg}", agent="approval")
    execute("UPDATE drafts SET status='undone', updated_at=? WHERE id=?", (now_iso(), draft_id))
    audit("undo", draft_id=draft_id, client_id=d["client_id"], actor=actor, guid=guid,
          voucher_no=info.get("voucher_no"), detail={"company": company})
    if d.get("document_id"):
        execute("UPDATE documents SET status='drafted' WHERE id=?", (d["document_id"],))
    return AgentResult(text=f"↩️ Draft #{draft_id} ka voucher Tally se hata diya.", agent="approval",
                       data={"draft_id": draft_id})
