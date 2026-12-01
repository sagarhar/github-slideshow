"""TDS Agent — section/rate suggestion from skills/tds_rates_2026-27.md, Sec 40A(3) cash check, 26AS/AIS match.

Rates live in the markdown table (verify every 1 April) — code only parses it. All amounts computed in Python.
"""
from __future__ import annotations

import csv
import difflib
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agents.base import AgentResult, r2
from core.config import BASE_DIR
from core.db import audit, q, q1

RATES_FILE = BASE_DIR / "skills" / "tds_rates_2026-27.md"
_rates_cache: tuple[float, list[dict]] | None = None

_NON_EXPENSE = re.compile(r"(cgst|sgst|igst|utgst|cess|round\s*off|tds|tcs|cash|bank|hdfc|icici|sbi|axis|kotak)", re.I)


def _num_or_none(s: str) -> float | None:
    s = (s or "").strip().replace(",", "")
    if s in ("", "-", "—", "NA", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_rates(path: str | Path | None = None) -> list[dict]:
    """Parse markdown table -> [{section, nature, single, aggregate, rate_ind, rate_other, keywords}]."""
    global _rates_cache
    p = Path(path) if path else RATES_FILE
    mtime = p.stat().st_mtime
    if path is None and _rates_cache and _rates_cache[0] == mtime:
        return _rates_cache[1]
    rows: list[dict] = []
    header: list[str] | None = None
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        rec = dict(zip(header, cells))
        rows.append({
            "section": rec.get("section", ""),
            "nature": rec.get("nature", ""),
            "single": _num_or_none(rec.get("threshold single", "")),
            "aggregate": _num_or_none(rec.get("threshold aggregate", "")),
            "rate_ind": _num_or_none(rec.get("rate individual/huf", "")) or 0.0,
            "rate_other": _num_or_none(rec.get("rate others", "")) or 0.0,
            "keywords": [k.strip().lower() for k in rec.get("keywords", "").split(",") if k.strip()],
        })
    if path is None:
        _rates_cache = (mtime, rows)
    return rows


def _has(text: str, kw: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None


def _fy_bounds(d: str | None) -> tuple[str, str]:
    try:
        dt = datetime.strptime(str(d)[:10], "%Y-%m-%d").date() if d else date.today()
    except ValueError:
        dt = date.today()
    start = dt.year if dt.month >= 4 else dt.year - 1
    return f"{start}-04-01", f"{start + 1}-03-31"


def detect_nature(text: str, rates: list[dict] | None = None) -> tuple[dict | None, str | None]:
    """Longest keyword match across sections."""
    rates = rates or load_rates()
    best: tuple[int, dict | None, str | None] = (0, None, None)
    t = text.lower()
    for r in rates:
        if r["section"] == "206AA":
            continue
        for kw in r["keywords"]:
            if len(kw) > best[0] and _has(t, kw):
                best = (len(kw), r, kw)
    return best[1], best[2]


def _payment_view(p: dict) -> dict:
    """Normalize voucher or simple payment dict -> {party, amount, text, date, pan, voucher_type}."""
    party = p.get("party") or p.get("party_name") or ""
    parts = [str(p.get(k) or "") for k in ("narration", "nature", "ledger", "expense_ledger", "description", "desc")]
    for it in p.get("items") or []:
        if isinstance(it, dict):
            parts.append(str(it.get("desc") or ""))
    amount = p.get("amount")
    if p.get("lines"):
        exp = 0.0
        for ln in p["lines"]:
            led = str(ln.get("ledger") or "")
            dr = float(ln.get("dr") or 0)
            if led and led != party and not _NON_EXPENSE.search(led):
                parts.append(led)
            if dr and not _NON_EXPENSE.search(led):
                exp += dr
        if amount is None:
            amount = exp
    if amount is None:
        amount = p.get("taxable_value") or p.get("total") or 0
    return {"party": party, "amount": r2(amount), "text": " ".join(parts).lower(),
            "date": p.get("date") or p.get("invoice_date"), "pan": p.get("pan", p.get("party_pan", "__missing__")),
            "voucher_type": p.get("voucher_type") or ""}


def party_aggregate(client_id: int | None, party: str, d: str | None, exclude_draft_id: int | None = None,
                    section: str | None = None) -> float:
    """Sum of earlier expense amounts to the same party in the FY (drafts not rejected/expired/undone)."""
    if not client_id or not party:
        return 0.0
    lo, hi = _fy_bounds(d)
    total = 0.0
    for dr in q("SELECT id, voucher FROM drafts WHERE client_id=? AND status NOT IN ('rejected','expired','undone',"
                "'checker_failed')", (client_id,)):
        if exclude_draft_id and dr["id"] == exclude_draft_id:
            continue
        try:
            v = json.loads(dr["voucher"] or "{}")
        except ValueError:
            continue
        if str(v.get("party") or "").strip().lower() != party.strip().lower():
            continue
        vd = str(v.get("date") or "")[:10]
        if vd and not (lo <= vd <= hi):
            continue
        if section and v.get("tds") and str(v["tds"].get("section", ""))[:4] != section[:4]:
            continue
        total += _payment_view(v)["amount"]
    # payments recorded only in audit_log (detail JSON with tds_payment)
    for a in q("SELECT detail, created_at FROM audit_log WHERE client_id=? AND action='info' AND detail LIKE ?",
               (client_id, '%"tds_payment"%')):
        try:
            det = json.loads(a["detail"] or "{}").get("tds_payment") or {}
        except ValueError:
            continue
        if str(det.get("party", "")).lower() == party.lower() and lo <= str(det.get("date", ""))[:10] <= hi:
            total += float(det.get("amount") or 0)
    return r2(total)


def _is_individual(pan: str | None, party: str) -> bool:
    if pan and len(pan) == 10:
        return pan[3].upper() in ("P", "H")
    return not re.search(r"\b(pvt|private|ltd|limited|llp|company|co\.|corporation|& co|and co|firm|associates|"
                         r"enterprises|industries|traders|agencies)\b", party.lower())


def _lookup_pan(client_id: int | None, party: str) -> str | None:
    if not party:
        return None
    row = q1("SELECT pan FROM parties WHERE lower(name)=lower(?) AND (client_id=? OR ? IS NULL) LIMIT 1",
             (party, client_id, client_id))
    return (row or {}).get("pan") or None


def suggest(voucher_or_payment: dict, client_id: int | None = None, *, draft_id: int | None = None) -> dict | None:
    """-> {section, rate, amount, base, reason, nature, aggregate} or None when TDS not applicable."""
    if not voucher_or_payment:
        return None
    pv = _payment_view(voucher_or_payment)
    if pv["voucher_type"] in ("Sales", "Receipt", "Contra"):
        return None
    rates = load_rates()
    row, kw = detect_nature(pv["text"], rates)
    if not row:
        return None
    amount = pv["amount"]
    if amount <= 0:
        return None
    prior = party_aggregate(client_id, pv["party"], pv["date"], exclude_draft_id=draft_id)
    agg_total = r2(prior + amount)
    single, agg = row["single"], row["aggregate"]
    sec = row["section"]
    base = amount
    why = ""
    applicable = False
    if single is not None and amount > single:
        applicable, why = True, f"single payment ₹{amount:,.0f} > ₹{single:,.0f}"
        if sec.startswith("194I"):
            why = f"rent ₹{amount:,.0f} > ₹{single:,.0f} per month"
    elif single == 0:
        applicable, why = True, "no threshold"
    if not applicable and agg is not None and agg_total > agg:
        applicable = True
        why = f"FY aggregate ₹{agg_total:,.0f} > ₹{agg:,.0f}"
        if sec == "194Q":
            base = r2(min(amount, agg_total - agg))
    if not applicable:
        return None
    pan = pv["pan"]
    if pan == "__missing__":
        pan = _lookup_pan(client_id, pv["party"])
        no_pan = False
    else:
        no_pan = not pan
    individual = _is_individual(pan, pv["party"])
    rate = row["rate_ind"] if individual else row["rate_other"]
    reason = f"{sec} {row['nature']} ('{kw}'): {why}; rate {rate}% ({'individual/HUF' if individual else 'others'})"
    if no_pan:
        rate = 5.0 if sec == "194Q" else max(20.0, rate * 2)
        reason += f"; PAN nahi — Sec 206AA {rate}%"
    elif not pan and sec == "194C":
        reason += "; PAN se individual/others confirm karein"
    if sec == "194C" and _has(pv["text"], "transport"):
        reason += "; transporter (<=10 trucks + PAN declaration) ho to 194C(6) nil"
    return {"section": sec, "rate": rate, "amount": r2(base * rate / 100), "base": base, "nature": row["nature"],
            "aggregate": agg_total, "reason": reason}


def check_40a3(amount: Any, mode: str | None, *, transporter: bool = False, day_total: Any = None) -> str | None:
    """Sec 40A(3): cash payment > ₹10,000 per person per day (₹35,000 transporters) disallowed."""
    m = (mode or "").lower()
    if not any(w in m for w in ("cash", "nakad", "nagad")):
        return None
    amt = float(day_total if day_total is not None else amount or 0)
    limit = 35000 if transporter else 10000
    if amt > limit:
        return (f"Sec 40A(3): cash payment ₹{amt:,.0f} > ₹{limit:,} ek din mein ek party ko — expense disallow hoga. "
                "Bank/UPI se pay karein (Rule 6DD exceptions check karein).")
    return None


# ---------------------------------------------------------------------------- 26AS / AIS match

_26_HEADS = {
    "deductor": [r"name of deductor", r"deductor name", r"^deductor$", r"^name$", r"party", r"payer"],
    "tan": [r"\btan\b"],
    "section": [r"section"],
    "amount": [r"amount paid", r"amount credited", r"paid\s*/\s*credited", r"gross amount", r"^amount$",
               r"transaction amount"],
    "tds": [r"tax deducted", r"tds deposited", r"tds amount", r"^tds$", r"tax deposited", r"tds"],
    "date": [r"transaction date", r"date"],
}


def _map26(cells: list[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i, c in enumerate(cells):
        t = str(c or "").strip().lower()
        if not t:
            continue
        for f, pats in _26_HEADS.items():
            if f in out:
                continue
            if f == "deductor" and "tan" == t:
                continue
            if any(re.search(p, t) for p in pats):
                out[f] = i
                break
    return out


def parse_26as(path: str | Path) -> list[dict]:
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        wb = load_workbook(p, data_only=True, read_only=True)
        rows = [list(r) for ws in wb.worksheets for r in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        delim = "^" if text.count("^") > text.count(",") else ","
        rows = [r for r in csv.reader(text.splitlines(), delimiter=delim)]
    out: list[dict] = []
    cols: dict[str, int] | None = None
    for r in rows:
        m = _map26(r)
        if ("tds" in m and "amount" in m and ("deductor" in m or "tan" in m)) and not any(
                isinstance(c, (int, float)) for c in r):
            cols = m
            continue
        if not cols:
            continue

        def g(f):
            i = cols.get(f)
            return r[i] if i is not None and i < len(r) else None

        def num(x):
            try:
                return float(str(x).replace(",", "").strip())
            except (TypeError, ValueError):
                return None
        amt, tds = num(g("amount")), num(g("tds"))
        if amt is None and tds is None:
            continue
        out.append({"deductor": str(g("deductor") or "").strip(), "tan": str(g("tan") or "").strip().upper(),
                    "section": str(g("section") or "").strip(), "amount": r2(amt), "tds": r2(tds)})
    return out


def _books_receipts(client_id: int) -> dict[str, dict]:
    """Sales/Receipt drafts grouped by party: {party_lower: {party, amount, tds}}."""
    out: dict[str, dict] = {}
    for dr in q("SELECT voucher, voucher_type FROM drafts WHERE client_id=? AND voucher_type IN ('Sales','Receipt',"
                "'Journal') AND status NOT IN ('rejected','expired','undone')", (client_id,)):
        try:
            v = json.loads(dr["voucher"] or "{}")
        except ValueError:
            continue
        party = str(v.get("party") or "").strip()
        if not party:
            continue
        tds = sum(float(ln.get("dr") or 0) for ln in v.get("lines") or [] if re.search(r"tds", str(ln.get("ledger")), re.I))
        if dr["voucher_type"] == "Journal" and not tds:
            continue
        amt = 0.0
        if dr["voucher_type"] == "Sales":
            amt = sum(float(ln.get("cr") or 0) for ln in v.get("lines") or []
                      if not re.search(r"gst|cess|round", str(ln.get("ledger")), re.I) and ln.get("ledger") != party)
        e = out.setdefault(party.lower(), {"party": party, "amount": 0.0, "tds": 0.0})
        e["amount"] = r2(e["amount"] + amt)
        e["tds"] = r2(e["tds"] + tds)
    return out


async def match_26as(client_id: int, path: str) -> AgentResult:
    from core.config import data_dir
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    from agents.gst_agent import fmt_inr, safe_name

    client = q1("SELECT * FROM clients WHERE id=?", (client_id,))
    if not client:
        return AgentResult(ok=False, text="Client nahi mila.", agent="tds_agent", needs_input="Kaunsa client?")
    try:
        rows = parse_26as(path)
    except Exception as e:  # noqa: BLE001
        return AgentResult(ok=False, text=f"26AS/AIS file padh nahi paya: {e}", agent="tds_agent")
    grouped: dict[str, dict] = {}
    for r in rows:
        k = (r["tan"] or r["deductor"]).upper()
        g = grouped.setdefault(k, {"deductor": r["deductor"], "tan": r["tan"], "sections": set(), "amount": 0.0, "tds": 0.0})
        g["sections"].add(r["section"])
        g["amount"] = r2(g["amount"] + (r["amount"] or 0))
        g["tds"] = r2(g["tds"] + (r["tds"] or 0))
    books = _books_receipts(client_id)
    names = {b["party"]: k for k, b in books.items()}
    matched, diff, only26, used = [], [], [], set()
    for g in grouped.values():
        best = difflib.get_close_matches(g["deductor"], list(names), n=1, cutoff=0.6) if g["deductor"] else []
        if not best:
            low = g["deductor"].lower()
            best = [n for n in names if n.lower() in low or low in n.lower()][:1] if low else []
        if not best:
            only26.append(g)
            continue
        b = books[names[best[0]]]
        used.add(names[best[0]])
        row = {"deductor": g["deductor"], "tan": g["tan"], "sections": ",".join(sorted(s for s in g["sections"] if s)),
               "amount_26as": g["amount"], "tds_26as": g["tds"], "party_books": b["party"], "amount_books": b["amount"],
               "tds_books": b["tds"], "tds_diff": r2(g["tds"] - b["tds"])}
        (diff if abs(row["tds_diff"]) > 1 else matched).append(row)
    books_only = [b for k, b in books.items() if k not in used and b["tds"]]
    out = data_dir() / "clients" / safe_name(client["name"]) / "26as" / f"26as_match_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    hf, hfill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")

    def sheet(ws, header, data):
        ws.append(header)
        for c in ws[1]:
            c.font, c.fill = hf, hfill
        for d in data:
            ws.append(d)
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 18
    ws = wb.active
    ws.title = "Summary"
    tot26 = r2(sum(g["tds"] for g in grouped.values()))
    totb = r2(sum(b["tds"] for b in books.values()))
    sheet(ws, ["Particular", "Value"], [["TDS as per 26AS/AIS", tot26], ["TDS receivable in books", totb],
                                        ["Difference", r2(tot26 - totb)], ["Matched deductors", len(matched)],
                                        ["Amount diff", len(diff)], ["26AS only", len(only26)],
                                        ["Books only", len(books_only)]])
    mh = ["Deductor", "TAN", "Sections", "Amount 26AS", "TDS 26AS", "Party (books)", "Amount books", "TDS books", "TDS diff"]
    flat = lambda r: [r["deductor"], r["tan"], r["sections"], r["amount_26as"], r["tds_26as"], r["party_books"],  # noqa: E731
                      r["amount_books"], r["tds_books"], r["tds_diff"]]
    sheet(wb.create_sheet("Matched"), mh, [flat(r) for r in matched])
    sheet(wb.create_sheet("Amount-diff"), mh, [flat(r) for r in diff])
    sheet(wb.create_sheet("26AS-not-Books"), ["Deductor", "TAN", "Sections", "Amount", "TDS"],
          [[g["deductor"], g["tan"], ",".join(sorted(s for s in g["sections"] if s)), g["amount"], g["tds"]] for g in only26])
    sheet(wb.create_sheet("Books-not-26AS"), ["Party", "Amount", "TDS"], [[b["party"], b["amount"], b["tds"]] for b in books_only])
    wb.save(out)
    text = (f"26AS match {client['name']}: 26AS TDS ₹{fmt_inr(tot26)} vs books ₹{fmt_inr(totb)}. "
            f"{len(matched)} match, {len(diff)} diff, {len(only26)} sirf 26AS mein, {len(books_only)} sirf books mein.")
    audit("info", client_id=client_id, actor="tds_agent", detail={"match_26as": str(out), "tds_26as": tot26, "tds_books": totb})
    for g in only26:
        g["sections"] = sorted(g["sections"])
    return AgentResult(ok=True, text=text, files=[str(out)], agent="tds_agent",
                       data={"matched": matched, "amount_diff": diff, "only_26as": only26, "only_books": books_only,
                             "tds_26as": tot26, "tds_books": totb})
