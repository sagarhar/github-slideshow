"""Checker — rule checks in Python + optional AI second opinion (different model than maker).

check(voucher, ctx, maker_model) -> {"passed": bool, "issues": [str], "warnings": [str], "model": str|None}
Issues block approval; warnings are shown in preview only.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from agents.base import Context, r2
from core.config import cfg
from core.db import q, q1

VALID_RATES = {0, 0.1, 0.25, 1, 1.5, 3, 5, 6, 12, 18, 28, 40}
# HSN/SAC prefix -> plausible GST rates (post GST 2.0, Sep-2025 rationalisation + older slabs kept as plausible)
HSN_RATES: dict[str, set[float]] = {
    "0401": {0, 5}, "1006": {0, 5}, "1001": {0, 5}, "0713": {0, 5}, "1701": {5}, "0902": {5}, "2201": {18},
    "3004": {5, 12}, "4901": {0}, "4820": {5, 12, 18}, "4802": {5, 12, 18}, "7308": {18}, "7208": {18},
    "7214": {18}, "2523": {18, 28}, "8471": {18}, "8517": {18}, "8443": {18}, "8415": {18, 28}, "8703": {18, 28, 40},
    "8711": {18, 28, 40}, "2402": {28, 40}, "2106": {5, 18}, "6109": {5, 12}, "6403": {5, 12, 18}, "3401": {5, 18},
    "9403": {18}, "9401": {18}, "8504": {18}, "8536": {18}, "3923": {18}, "3926": {18},
    "9954": {5, 12, 18}, "9963": {5, 12, 18}, "9965": {5, 12, 18}, "9967": {18}, "9971": {18}, "9972": {12, 18},
    "9973": {18}, "9983": {18}, "9985": {18}, "9987": {18}, "9988": {5, 12, 18}, "9982": {18}, "9997": {18},
}
RATE_RE = re.compile(r"@\s*(\d+(?:\.\d+)?)\s*%")


def _client(ctx: Context) -> dict | None:
    return q1("SELECT * FROM clients WHERE id=?", (ctx.client_id,)) if ctx and ctx.client_id else None


def fy_bounds(fy: str | None, d: str | None = None) -> tuple[str, str] | None:
    """'2026-27' -> ('2026-04-01', '2027-03-31')."""
    m = re.match(r"^(\d{4})", str(fy or ""))
    if not m:
        return None
    y = int(m.group(1))
    return f"{y}-04-01", f"{y + 1}-03-31"


def _rate_of(ledger: str) -> float | None:
    m = RATE_RE.search(ledger or "")
    return float(m.group(1)) if m else None


def _lower_names(ledgers: list[dict]) -> set[str]:
    return {l["name"].lower() for l in ledgers}


def rule_check(voucher: dict, ctx: Context, ledgers: list[dict] | None) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    warns: list[str] = []
    lines = voucher.get("lines") or []
    vt = voucher.get("voucher_type")
    if vt not in ("Payment", "Receipt", "Contra", "Journal", "Purchase", "Sales"):
        issues.append(f"Voucher type '{vt}' galat hai")
    if len(lines) < 2:
        issues.append("Kam se kam 2 ledger lines chahiye")
    dr = cr = 0.0
    for l in lines:
        d_, c_ = r2(l.get("dr")), r2(l.get("cr"))
        if d_ < 0 or c_ < 0:
            issues.append(f"'{l.get('ledger')}' par negative amount")
        if d_ and c_:
            issues.append(f"'{l.get('ledger')}' par Dr aur Cr dono")
        if not d_ and not c_:
            issues.append(f"'{l.get('ledger')}' ka amount zero")
        if not str(l.get("ledger") or "").strip() or str(l.get("ledger")).strip() == "?":
            issues.append("Ledger naam khali hai")
        dr += d_
        cr += c_
    dr, cr = r2(dr), r2(cr)
    if abs(dr - cr) > 0.01:
        issues.append(f"Dr ₹{dr:,.2f} ≠ Cr ₹{cr:,.2f} (diff {r2(dr - cr):,.2f})")
    if any("suspense" in str(l.get("ledger", "")).lower() for l in lines):
        issues.append("Suspense ledger allowed nahi — sahi ledger chunein")
    if voucher.get("unmatched_ledgers"):
        issues.append("Ledgers match nahi hue: " + ", ".join(map(str, voucher["unmatched_ledgers"])))

    # ledgers exist
    if ledgers:
        have = _lower_names(ledgers)
        missing = [l.get("ledger") for l in lines if str(l.get("ledger", "")).lower() not in have]
        if missing:
            issues.append("Tally mein ledger nahi hai: " + ", ".join(dict.fromkeys(map(str, missing))))
    elif ledgers is not None:
        warns.append("Tally ledger list nahi mili — ledger existence check skip")

    # date
    client = _client(ctx)
    vd = str(voucher.get("date") or "")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", vd):
        issues.append(f"Date galat format: '{vd}'")
    else:
        if vd > date.today().isoformat() and vt not in ("Purchase", "Sales"):
            issues.append(f"Date {vd} future mein hai")
        fyb = fy_bounds((client or {}).get("fy"))
        if fyb and not (fyb[0] <= vd <= fyb[1]):
            issues.append(f"Date {vd} client ke FY {client.get('fy')} ({fyb[0]}..{fyb[1]}) se bahar")

    # GST checks
    if vt in ("Purchase", "Sales"):
        _gst_checks(voucher, client, issues, warns)

    # contra must only touch cash/bank
    if vt == "Contra" and ledgers:
        info = {l["name"].lower(): l for l in ledgers}
        for l in lines:
            led = info.get(str(l.get("ledger", "")).lower())
            if led:
                p = str(led.get("parent") or "").lower()
                if not ("bank" in p or "cash" in p):
                    issues.append(f"Contra mein sirf cash/bank — '{led['name']}' ({led.get('parent')}) nahi")

    # duplicate voucher (same ref no + party)
    excl = ctx.extra.get("draft_id") if ctx else None
    if voucher.get("voucher_no") and ctx and ctx.client_id:
        for d in q("SELECT id, voucher FROM drafts WHERE client_id=? AND status IN"
                   " ('draft','awaiting_approval','approved','posted') AND id IS NOT ?", (ctx.client_id, excl)):
            try:
                v = json.loads(d["voucher"] or "{}")
            except ValueError:
                continue
            if str(v.get("voucher_no") or "").strip().upper() == str(voucher["voucher_no"]).strip().upper() and \
                    (v.get("party") or "").lower() == (voucher.get("party") or "").lower() and \
                    v.get("voucher_type") == vt:
                issues.append(f"Duplicate: same ref {voucher['voucher_no']} pehle se Draft #{d['id']} mein")
                break
    elif ctx and ctx.client_id and lines:
        for d in q("SELECT id, voucher, amount FROM drafts WHERE client_id=? AND voucher_type=? AND status IN"
                   " ('awaiting_approval','approved','posted') AND id IS NOT ?", (ctx.client_id, vt, excl)):
            try:
                v = json.loads(d["voucher"] or "{}")
            except ValueError:
                continue
            if v.get("date") == voucher.get("date") and abs(r2(d["amount"]) - dr) < 0.01 and \
                    sorted(l.get("ledger") for l in v.get("lines") or []) == sorted(l.get("ledger") for l in lines):
                warns.append(f"Same din same amount ki entry Draft #{d['id']} mein hai — duplicate to nahi?")
                break

    # TDS hint + 40A(3)
    try:
        from agents import tds_agent
        if vt in ("Payment", "Journal", "Purchase") and not voucher.get("tds"):
            s = tds_agent.suggest(voucher, ctx.client_id if ctx else None, draft_id=excl)
            if s:
                warns.append(f"TDS {s.get('section')} @{s.get('rate')}% (₹{r2(s.get('amount')):,.2f}) lagta hai — {s.get('reason', '')}")
        if vt == "Payment":
            cash_cr = sum(r2(l.get("cr")) for l in lines if str(l.get("ledger", "")).lower() == "cash")
            if cash_cr:
                msg = tds_agent.check_40a3(cash_cr, "cash")
                if msg:
                    warns.append(msg)
    except Exception:  # noqa: BLE001 - tds agent optional
        pass
    return list(dict.fromkeys(issues)), list(dict.fromkeys(warns))


def _gst_checks(voucher: dict, client: dict | None, issues: list[str], warns: list[str]) -> None:
    from agents.tally_accountant import client_state_code
    lines = voucher.get("lines") or []
    names = [str(l.get("ledger") or "") for l in lines]
    has_igst = any("igst" in n.lower() for n in names)
    has_cs = any(re.search(r"\b(cgst|sgst|utgst)\b", n.lower()) for n in names)
    g = (voucher.get("gstin") or "").upper()
    cs = client_state_code(client)
    ps = g[:2] if g else (voucher.get("place_of_supply") or None)
    if g:
        from agents.invoice_reader import validate_gstin
        if not validate_gstin(g):
            warns.append(f"Party GSTIN {g} checksum galat")
    if cs and ps:
        if ps == cs and has_igst:
            issues.append(f"Intra-state (state {ps}) par IGST nahi, CGST+SGST lagega")
        if ps != cs and has_cs:
            issues.append(f"Inter-state ({ps}→{cs}) par CGST/SGST nahi, IGST lagega")
    side = "dr" if voucher.get("voucher_type") == "Purchase" else "cr"
    amt = {n: r2(l.get(side)) for n, l in zip(names, lines)}
    cg = sum(v for n, v in amt.items() if "cgst" in n.lower())
    sg = sum(v for n, v in amt.items() if re.search(r"sgst|utgst", n.lower()))
    if abs(cg - sg) > 0.05:
        issues.append(f"CGST ₹{cg:,.2f} ≠ SGST ₹{sg:,.2f}")
    # tax vs base per rate
    base_word = "purchase" if side == "dr" else "sales"
    expected_tax = 0.0
    for n, v in amt.items():
        if n.lower().startswith(base_word):
            rate = _rate_of(n)
            if rate is not None:
                if rate not in VALID_RATES:
                    issues.append(f"GST rate {rate}% valid slab nahi")
                expected_tax += v * rate / 100
    actual_tax = sum(v for n, v in amt.items() if re.search(r"\b(cgst|sgst|utgst|igst)\b", n.lower()))
    if expected_tax and abs(expected_tax - actual_tax) > max(1.0, expected_tax * 0.01):
        issues.append(f"Tax ₹{actual_tax:,.2f} rate ke hisaab se ₹{expected_tax:,.2f} hona chahiye")
    # HSN plausibility
    for it in voucher.get("items") or []:
        hsn = str(it.get("hsn") or "")
        rate = it.get("gst_rate")
        if len(hsn) >= 4 and rate is not None:
            plaus = HSN_RATES.get(hsn[:4])
            if plaus and float(rate) not in plaus:
                warns.append(f"HSN {hsn} par {rate}% unusual (aam taur par {sorted(plaus)}%) — check karein")
    if voucher.get("voucher_type") == "Purchase" and not g:
        warns.append("Party GSTIN nahi — unregistered purchase? ITC nahi milega / RCM check karein")


async def check(voucher: dict, ctx: Context, maker_model: str | None = None) -> dict:
    from agents.tally_accountant import get_ledgers
    try:
        _, ledgers = await get_ledgers(ctx)
    except Exception:  # noqa: BLE001
        ledgers = []
    issues, warns = rule_check(voucher, ctx, ledgers)
    model = None
    # AI second opinion — different model than maker; unavailable -> rules only
    if not issues and cfg("app.checker_ai", True):
        try:
            from core import ai_router
            excl = [maker_model] if maker_model and maker_model not in ("rules", "rule") else None
            slim = {k: voucher.get(k) for k in ("voucher_type", "date", "party", "gstin", "narration", "lines", "items")}
            prompt = ("Tum ek CA office ke checker ho. Is Tally voucher ko check karo (Indian accounting + GST). "
                      "Galat ledger/side, galat GST type ya kuch ajeeb ho to batao. Totals Python ne already check kiye hain.\n"
                      f"VOUCHER: {json.dumps(slim, ensure_ascii=False, default=str)}\n"
                      'Sirf JSON: {"ok": true|false, "issues": ["..."]}')
            resp = await ai_router.ask("checker", prompt, exclude_models=excl, json_mode=True, timeout=45)
            model = resp.model
            data = resp.data if isinstance(resp.data, dict) else {}
            ai_issues = [str(x) for x in (data.get("issues") or []) if str(x).strip()]
            if data.get("ok") is False and ai_issues:
                if cfg("app.checker_ai_blocking", False):
                    issues.extend("AI: " + x for x in ai_issues)
                else:
                    warns.extend("AI: " + x for x in ai_issues)
        except Exception:  # noqa: BLE001 - AIUnavailable / bad JSON -> rules only
            model = None
    return {"passed": not issues, "issues": issues, "warnings": warns, "model": model}
