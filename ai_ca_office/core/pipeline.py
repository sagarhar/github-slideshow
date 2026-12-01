"""Pipeline: document / command -> maker (Tally Accountant) -> checker loop -> draft awaiting owner approval.

process_document(ctx, path, mime, source=, sender=, kind_hint=) -> AgentResult (draft_ids)
process_command_draft(ctx, text) -> AgentResult
recheck_draft(draft_id, actor) -> AgentResult  (after an edit)
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Awaitable, Callable

from agents.base import AgentResult, Context
from core import approval
from core.db import audit, execute, now_iso, q1

MAX_RETRIES = 2  # checker fail -> back to maker max 2 times


# ---------------------------------------------------------------- notify (SERVER builds core.notify)
async def _notify(text: str, draft_id: int | None = None) -> None:
    try:
        from core.notify import notify_owner
    except ImportError:
        return
    try:
        await notify_owner(text, draft_id=draft_id)
    except Exception:  # noqa: BLE001 - notification must never break the pipeline
        pass


# ---------------------------------------------------------------- maker -> checker loop
async def _maker_checker(ctx: Context, make: Callable[[], Awaitable[AgentResult]],
                         enrich: Callable[[dict], None] | None = None) -> tuple[AgentResult, dict | None]:
    """Run maker, checker; on fail retry maker with feedback (max 2). Returns (last maker result, check result)."""
    from agents import checker
    prev = None
    mres: AgentResult = AgentResult(ok=False)
    chk: dict | None = None
    ctx.extra.pop("checker_feedback", None)
    for attempt in range(MAX_RETRIES + 1):
        mres = await make()
        if not mres.ok or not mres.data.get("voucher"):
            return mres, None
        v = mres.data["voucher"]
        if enrich:
            enrich(v)
        chk = await checker.check(v, ctx, maker_model=mres.model)
        if chk.get("passed"):
            break
        sig = json.dumps(v.get("lines"), sort_keys=True, default=str)
        if sig == prev:   # deterministic maker gave same voucher -> no point retrying
            break
        prev = sig
        ctx.extra["checker_feedback"] = "; ".join(chk.get("issues") or [])
    ctx.extra.pop("checker_feedback", None)
    return mres, chk


async def _finish(ctx: Context, mres: AgentResult, chk: dict, *, document_id=None, command="") -> int:
    v = mres.data["voucher"]
    did = approval.create_draft(ctx, v, document_id=document_id, command=command, maker_model=mres.model or "rules")
    approval.set_checker_result(did, chk, chk.get("model"))
    d = approval.get_draft(did)
    if chk.get("passed"):
        await _notify(approval.preview_text(d), draft_id=did)
    else:
        await _notify(f"❌ Draft #{did} checker mein fail ({v.get('voucher_type')} ₹{d['amount']:,.2f}): "
                      + "; ".join(chk.get("issues") or [])[:300] + " — edit karein.")
    return did


def _tds_enrich(ctx: Context) -> Callable[[dict], None]:
    def f(v: dict) -> None:
        if v.get("voucher_type") not in ("Payment", "Purchase", "Journal") or v.get("tds"):
            return
        try:
            from agents import tds_agent
        except ImportError:
            return
        try:
            s = tds_agent.suggest(v, ctx.client_id)
            if s:
                v["tds"] = {k: s.get(k) for k in ("section", "rate", "amount", "reason")}
        except Exception:  # noqa: BLE001
            pass
    return f


# ---------------------------------------------------------------- commands
async def process_command_draft(ctx: Context, text: str) -> AgentResult:
    from agents import tally_accountant
    if not ctx.client_id:
        return AgentResult(ok=False, agent="pipeline", needs_input="Kis client ki entry hai? (/client <naam>)")

    async def make() -> AgentResult:
        return await tally_accountant.draft_from_command(ctx, text)

    mres, chk = await _maker_checker(ctx, make, _tds_enrich(ctx))
    if chk is None:
        mres.agent = mres.agent or "tally_accountant"
        return mres
    did = await _finish(ctx, mres, chk, command=text)
    d = approval.get_draft(did)
    ok = bool(chk.get("passed"))
    return AgentResult(ok=ok, agent="pipeline", draft_ids=[did] if ok else [], model=mres.model,
                       text=approval.preview_text(d), data={"draft_id": did, "status": d["status"],
                                                            "checker": chk})


async def recheck_draft(draft_id: int, actor: str = "web") -> AgentResult:
    """After update_voucher(): run checker again -> awaiting_approval / checker_failed."""
    from agents import checker
    d = approval.get_draft(draft_id)
    if not d:
        return AgentResult(ok=False, text=f"Draft #{draft_id} nahi mila.", agent="pipeline")
    ctx = Context(actor=actor, client_id=d["client_id"], extra={"draft_id": draft_id})
    chk = await checker.check(d["voucher"], ctx, maker_model=d.get("maker_model"))
    approval.set_checker_result(draft_id, chk, chk.get("model"))
    d = approval.get_draft(draft_id)
    return AgentResult(ok=bool(chk.get("passed")), agent="pipeline", text=approval.preview_text(d),
                       draft_ids=[draft_id] if chk.get("passed") else [], data={"draft_id": draft_id,
                                                                                "status": d["status"], "checker": chk})


# ---------------------------------------------------------------- documents
BANK_HEADS = ("narration", "withdrawal", "deposit", "balance", "particulars", "debit", "credit", "chq", "cheque",
              "value date", "txn date", "transaction date")


def detect_kind(path: str, mime: str, kind_hint: str | None = None) -> str:
    """-> bank_statement | gstr2b | bill"""
    h = (kind_hint or "").lower()
    if h:
        if "bank" in h or "statement" in h:
            return "bank_statement"
        if "2b" in h or "gstr" in h:
            return "gstr2b"
        if h in ("bill", "invoice", "purchase", "sales", "purchase_bill", "sales_bill"):
            return "bill"
    p = Path(path)
    name = p.name.lower()
    if re.search(r"gstr[-_ ]?2b|\b2b\b", name) or p.suffix.lower() == ".json":
        return "gstr2b"
    if "statement" in name or re.search(r"\bbank\b|_stmt|acct_?stat", name):
        return "bank_statement"
    ext = p.suffix.lower()
    try:
        if ext in (".csv", ".xlsx", ".xlsm"):
            from agents.invoice_reader import read_table
            rows = read_table(str(p), mime)
            head = " ".join(str(c or "").lower() for r in rows[:15] for c in r)
            hits = sum(1 for k in BANK_HEADS if k in head)
            if hits >= 3 and "gstin" not in head:
                return "bank_statement"
        elif ext == ".pdf":
            from agents.invoice_reader import pdf_text
            t = pdf_text(str(p))[:4000].lower()
            if ("statement of account" in t or "account statement" in t or
                    ("opening balance" in t and "closing balance" in t)) and "gstin" not in t[:600]:
                return "bank_statement"
    except Exception:  # noqa: BLE001
        pass
    return "bill"


async def process_document(ctx: Context, path: str, mime: str, *, source: str = "web", sender: str = "",
                           kind_hint: str | None = None) -> AgentResult:
    from agents import invoice_reader, tally_accountant
    month = date.today().strftime("%Y-%m")
    kind = detect_kind(path, mime, kind_hint)
    doc_id = execute("INSERT INTO documents(client_id,month,kind,file_path,source,sender,status,created_at)"
                     " VALUES(?,?,?,?,?,?,?,?)",
                     (ctx.client_id, month, kind if kind != "bill" else "other", str(path), source, sender,
                      "pending", now_iso()))
    audit("info", client_id=ctx.client_id, actor=ctx.actor or sender,
          detail={"document_id": doc_id, "kind": kind, "file": Path(path).name, "source": source})

    if kind == "bank_statement":
        execute("UPDATE documents SET kind='bank_statement' WHERE id=?", (doc_id,))
        if not ctx.client_id:
            execute("UPDATE documents SET note=? WHERE id=?", ("client unclear", doc_id))
            return AgentResult(ok=False, agent="pipeline", data={"document_id": doc_id},
                               needs_input="Bank statement kis client ka hai? (/client <naam>)")
        from agents import bank_statement
        ctx.extra["document_id"] = doc_id
        res = await bank_statement.process(ctx, path, mime)
        execute("UPDATE documents SET status=?, extracted=?, note=? WHERE id=?",
                ("drafted" if res.draft_ids else ("extracted" if res.ok else "error"),
                 json.dumps({"unmatched": res.data.get("unmatched", [])}, ensure_ascii=False, default=str),
                 res.text[:300], doc_id))
        res.data["document_id"] = doc_id
        return res

    if kind == "gstr2b":
        execute("UPDATE documents SET kind='gstr2b', status='extracted' WHERE id=?", (doc_id,))
        return AgentResult(agent="pipeline", data={"document_id": doc_id},
                           text="GSTR-2B file mili. Reco ke liye: /reco <client> <YYYY-MM>")

    ex = await invoice_reader.extract(path, mime, ctx)
    if not ex.ok:
        execute("UPDATE documents SET status='error', note=? WHERE id=?", (ex.text[:300], doc_id))
        await _notify(f"⚠️ Document #{doc_id} ({Path(path).name}) padh nahi paaye: {ex.text}")
        ex.data["document_id"] = doc_id
        return ex
    if not ctx.client_id and ex.data.get("client_id"):
        ctx.client_id = ex.data["client_id"]
        execute("UPDATE documents SET client_id=? WHERE id=?", (ctx.client_id, doc_id))
    invoices = ex.data.get("invoices") or [ex.data["invoice"]]
    first = invoices[0]
    dkind = "sales_bill" if first.get("doc_kind") == "sales" else "purchase_bill"
    inv_month = (first.get("invoice_date") or "")[:7] or month
    execute("UPDATE documents SET kind=?, month=?, extracted=?, status='extracted' WHERE id=?",
            (dkind, inv_month, json.dumps(ex.data, ensure_ascii=False, default=str), doc_id))
    if not ctx.client_id:
        return AgentResult(ok=False, agent="pipeline", data={"document_id": doc_id, **ex.data},
                           text=ex.text, needs_input="Ye bill kis client ka hai? (/client <naam>)")

    draft_ids: list[int] = []
    texts: list[str] = []
    needs: list[str] = []
    failed: list[int] = []
    dup = 0
    for inv in invoices:
        who = inv.get("party_gstin") or inv.get("party_name")
        if invoice_reader.is_duplicate(ctx.client_id, who, inv.get("invoice_no")):
            dup += 1
            texts.append(f"⚠️ Duplicate bill: {inv.get('party_name') or who} Inv {inv.get('invoice_no')} pehle se entered/draft hai.")
            audit("info", client_id=ctx.client_id, actor="system",
                  detail={"duplicate": True, "document_id": doc_id, "invoice_no": inv.get("invoice_no")})
            continue
        itc = None
        if inv.get("doc_kind") != "sales":
            try:
                from agents import gst_agent
                itc = gst_agent.itc_check(inv)
            except ImportError:
                itc = None
            except Exception:  # noqa: BLE001
                itc = None

        def enrich(v: dict, itc=itc) -> None:
            if itc and itc.get("eligible") is False:
                v["itc_blocked"] = f"{itc.get('section') or '17(5)'}: {itc.get('reason') or 'ITC blocked'}"
            _tds_enrich(ctx)(v)

        async def make(inv=inv) -> AgentResult:
            return await tally_accountant.draft_from_invoice(ctx, inv)

        mres, chk = await _maker_checker(ctx, make, enrich)
        if chk is None:
            if mres.needs_input:
                needs.append(mres.needs_input)
            texts.append(mres.text or "Draft nahi ban paaya")
            continue
        did = await _finish(ctx, mres, chk, document_id=doc_id, command=f"document #{doc_id}")
        if chk.get("passed"):
            draft_ids.append(did)
        else:
            failed.append(did)
        texts.append(approval.preview_text(approval.get_draft(did)))

    if dup and dup == len(invoices):
        status = "duplicate"
    elif draft_ids or failed:
        status = "drafted"
    else:
        status = "extracted"
    execute("UPDATE documents SET status=?, note=? WHERE id=?", (status, "\n".join(texts)[:500], doc_id))
    res = AgentResult(ok=bool(draft_ids), agent="pipeline", draft_ids=draft_ids, model=ex.model,
                      text="\n\n".join(texts) or ex.text,
                      data={"document_id": doc_id, "invoice": first, "uncertain": ex.data.get("uncertain", []),
                            "duplicate": dup > 0, "checker_failed": failed})
    if needs:
        res.needs_input = " ".join(dict.fromkeys(needs))
    return res
