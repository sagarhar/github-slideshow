"""Bank statement -> Payment / Receipt / Contra drafts.

Rows from CSV/XLSX/PDF; narration -> ledger via ledger_map (kind narration/party) + built-in keyword rules +
party ledger names found inside narration. Unmatched rows returned in data["unmatched"] (owner tells ledger,
remember_ledger() learns it for next time). Never Suspense.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from agents.base import AgentResult, Context, r2
from core.db import q, q1

COLS = {
    "date": ["txn date", "transaction date", "date", "value date", "tran date", "posting date", "value dt"],
    "narration": ["narration", "description", "particulars", "remarks", "details", "transaction details",
                  "transaction remarks"],
    "ref": ["chq/ref no", "chq./ref.no.", "ref no", "cheque no", "chq no", "reference", "ref no./cheque no.", "utr"],
    "withdrawal": ["withdrawal amt", "withdrawal", "withdrawals", "debit", "debit amount", "dr", "withdrawal amount",
                   "paid out", "debits"],
    "deposit": ["deposit amt", "deposit", "deposits", "credit", "credit amount", "cr", "deposit amount", "paid in",
                "credits"],
    "amount": ["amount", "txn amount", "transaction amount"],
    "drcr": ["dr/cr", "cr/dr", "type", "dr / cr", "debit/credit"],
    "balance": ["balance", "closing balance", "running balance", "balance amt"],
}
# built-in narration rules: (regex, ledger candidates, kind)
RULES = [
    (r"\b(atm|cash\s*w(?:dl|ithdrawal)|self|cash\s*withdraw|cwdr|nfs)\b", ["Cash"], "contra"),
    (r"\b(cash\s*dep(?:osit)?|by\s*cash|cdm)\b", ["Cash"], "contra"),
    (r"\b(charges?|chrg|chgs|sms\s*alert|gst\s*on\s*charges|commission|annual\s*fee|amc)\b",
     ["Bank Charges"], "expense"),
    (r"\b(int(?:erest)?\.?\s*(?:pd|paid|cr|credit)?|int\s*coll)\b", ["Bank Interest", "Interest Received",
                                                                     "Interest Income"], "income"),
    (r"\b(salary|sal\b)", ["Salary"], "expense"),
    (r"\b(electricity|bses|uhbvn|dhbvn|msedcl|tneb|bescom|power)\b", ["Electricity Expenses", "Electricity"], "expense"),
    (r"\b(airtel|jio|vodafone|vi\b|bsnl|broadband|internet|telephone|mobile\s*bill)\b",
     ["Telephone & Internet", "Telephone Expenses"], "expense"),
    (r"\b(rent)\b", ["Rent"], "expense"),
    (r"\b(gst\s*(?:pmt|payment|challan)|cbic|gstn)\b", ["GST Payable", "Electronic Cash Ledger"], "tax"),
]


def _norm(h: Any) -> str:
    return re.sub(r"\s+", " ", str(h or "").strip().lower())


def _map(headers: list[Any]) -> dict[str, int]:
    norm = [_norm(h) for h in headers]
    out: dict[str, int] = {}
    for f, syns in COLS.items():
        for i, h in enumerate(norm):
            if h in syns and i not in out.values():
                out[f] = i
                break
    for f, syns in COLS.items():
        if f in out:
            continue
        for i, h in enumerate(norm):
            if i not in out.values() and h and any(len(s) > 3 and s in h for s in syns):
                out[f] = i
                break
    return out


def read_rows(path: str, mime: str = "") -> list[dict]:
    """-> [{date, narration, ref, withdrawal, deposit}]"""
    from agents.invoice_reader import parse_date, read_table, to_num
    p = Path(path)
    if p.suffix.lower() == ".pdf" or mime == "application/pdf":
        table = _pdf_table(str(p))
    else:
        table = read_table(str(p), mime)
    hdr, m = None, {}
    for i, r in enumerate(table[:30]):
        mm = _map(r)
        if "date" in mm and "narration" in mm and ({"withdrawal", "deposit"} <= set(mm) or "amount" in mm):
            hdr, m = i, mm
            break
    if hdr is None:
        return []
    rows = []
    for r in table[hdr + 1:]:
        def cell(f: str) -> Any:
            i = m.get(f)
            return r[i] if i is not None and i < len(r) else None
        d = parse_date(cell("date"))
        if not d:
            continue
        w = to_num(cell("withdrawal")) if "withdrawal" in m else None
        dp = to_num(cell("deposit")) if "deposit" in m else None
        if "amount" in m and not w and not dp:
            a = to_num(cell("amount")) or 0.0
            t = _norm(cell("drcr"))
            if t.startswith("d") or a < 0:
                w = abs(a)
            else:
                dp = abs(a)
        w, dp = r2(abs(w or 0)), r2(abs(dp or 0))
        if not w and not dp:
            continue
        rows.append({"date": d, "narration": str(cell("narration") or "").strip(),
                     "ref": str(cell("ref") or "").strip(), "withdrawal": w, "deposit": dp})
    return rows


def _pdf_table(path: str) -> list[list[Any]]:
    import pdfplumber
    out: list[list[Any]] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for t in page.extract_tables() or []:
                out.extend(t)
            if not out:
                for line in (page.extract_text() or "").splitlines():
                    out.append(re.split(r"\s{2,}|\t", line.strip()))
    return out


def _guess_bank(ctx: Context, ledgers: list[dict], path: str, text_hint: str = "") -> str | None:
    from agents.tally_accountant import resolve_ledger
    want = ctx.extra.get("bank_ledger")
    banks = [l for l in ledgers if "bank" in str(l.get("parent") or "").lower()]
    if want:
        led, _ = resolve_ledger(want, ledgers, ctx.client_id, kind="bank", money=True)
        return led
    hay = (Path(path).name + " " + text_hint).lower()
    hits = []
    for b in banks:
        first = re.split(r"[\s_]+", b["name"].lower())[0]
        if first and re.search(rf"(?<![a-z]){re.escape(first)}(?![a-z])", hay):
            hits.append(b["name"])
    if len(hits) == 1:
        return hits[0]
    if len(banks) == 1:
        return banks[0]["name"]
    return None


def match_narration(narr: str, ledgers: list[dict], client_id: int | None, bank: str) -> tuple[str | None, str]:
    """-> (ledger, kind) kind: contra|party|expense|income|tax|map"""
    low = narr.lower()
    names = {l["name"].lower(): l for l in ledgers}
    for r in q("SELECT pattern, ledger, kind FROM ledger_map WHERE (client_id IS ? OR client_id IS NULL)"
               " ORDER BY length(pattern) DESC", (client_id,)):
        pat = r["pattern"]
        if pat and len(pat) >= 3 and pat in low and (not names or r["ledger"].lower() in names):
            led = names.get(r["ledger"].lower(), {"name": r["ledger"], "parent": ""})
            par = str(led.get("parent") or "").lower()
            k = "contra" if ("cash" in par or "bank" in par) else ("party" if "sundry" in par else "map")
            return led["name"], k
    for rx, cands, kind in RULES:
        if re.search(rx, low):
            for c in cands:
                if c.lower() in names:
                    return names[c.lower()]["name"], kind
    # party ledger name inside narration ("NEFT-ABC TRADERS-HDFC...")
    flat = re.sub(r"[^a-z0-9]+", " ", low)
    best = None
    for l in ledgers:
        par = str(l.get("parent") or "").lower()
        if "sundry" not in par:
            continue
        nm = re.sub(r"[^a-z0-9]+", " ", l["name"].lower()).strip()
        core_nm = re.sub(r"\b(pvt|ltd|private|limited|co|and)\b", " ", nm)
        core_nm = re.sub(r"\s+", " ", core_nm).strip()
        if len(core_nm) >= 4 and re.search(rf"\b{re.escape(core_nm)}\b", flat):
            if not best or len(core_nm) > len(best[1]):
                best = (l["name"], core_nm)
    if best:
        return best[0], "party"
    return None, ""


async def process(ctx: Context, path: str, mime: str) -> AgentResult:
    from agents import checker
    from agents.tally_accountant import get_ledgers
    from core import approval
    res = AgentResult(agent="bank_statement")
    if not ctx.client_id:
        return AgentResult(ok=False, agent="bank_statement", needs_input="Bank statement kis client ka hai?")
    try:
        rows = read_rows(path, mime)
    except Exception as e:  # noqa: BLE001
        return AgentResult(ok=False, agent="bank_statement", text=f"Statement padh nahi paaye: {e}")
    if not rows:
        return AgentResult(ok=False, agent="bank_statement",
                           text="Statement mein Date/Narration/Withdrawal/Deposit columns nahi mile.")
    _, ledgers = await get_ledgers(ctx)
    bank = _guess_bank(ctx, ledgers, path)
    if not bank:
        return AgentResult(ok=False, agent="bank_statement", data={"rows": len(rows)},
                           needs_input="Ye statement kis bank ledger ka hai? (jaise 'HDFC Bank')")
    doc_id = ctx.extra.get("document_id")
    unmatched: list[dict] = []
    failed: list[int] = []
    for row in rows:
        led, kind = match_narration(row["narration"], ledgers, ctx.client_id, bank)
        amt = row["withdrawal"] or row["deposit"]
        out = bool(row["withdrawal"])
        if not led or led == bank:
            unmatched.append({**row, "type": "withdrawal" if out else "deposit", "amount": amt})
            continue
        info = next((l for l in ledgers if l["name"] == led), {})
        par = str(info.get("parent") or "").lower()
        is_money = "cash" in par or "bank" in par
        vt = "Contra" if is_money else ("Payment" if out else "Receipt")
        dr, cr = (led, bank) if out else (bank, led)
        v = {"voucher_type": vt, "date": row["date"], "voucher_no": row["ref"] or None,
             "party": led if "sundry" in par else None,
             "narration": f"Being {row['narration']}"[:250], "gstin": None, "place_of_supply": None,
             "lines": [{"ledger": dr, "dr": amt, "cr": 0.0}, {"ledger": cr, "dr": 0.0, "cr": amt}],
             "items": [], "tds": None, "unmatched_ledgers": [], "source": "bank_statement"}
        chk = await checker.check(v, ctx, maker_model="rules")
        did = approval.create_draft(ctx, v, document_id=doc_id, command=f"bank: {row['narration'][:80]}",
                                    maker_model="rules")
        approval.set_checker_result(did, chk, chk.get("model"))
        if chk.get("passed"):
            res.draft_ids.append(did)
        else:
            failed.append(did)
    res.data = {"unmatched": unmatched, "bank_ledger": bank, "rows": len(rows), "checker_failed": failed}
    res.text = (f"🏦 {bank}: {len(rows)} entries — {len(res.draft_ids)} drafts approval ke liye, "
                f"{len(unmatched)} narration match nahi hue" + (f", {len(failed)} checker fail" if failed else "") + ".")
    if unmatched:
        sample = "; ".join(f"{u['date']} {u['narration'][:30]} ₹{u['amount']:,.0f}" for u in unmatched[:5])
        res.needs_input = f"In entries ka ledger batayein: {sample}"
    res.ok = True
    try:
        from core.notify import notify_owner
        await notify_owner(res.text)
    except Exception:  # noqa: BLE001 - ImportError or send failure
        pass
    return res
