"""MIS reports from Tally (or DemoTally): cash/bank balances, debtors/creditors outstanding, ledger statement,
ledger list, monthly sales/purchase. Numbers computed in Python; Excel written to data_dir()/reports/.

Tally closing convention (core.tally_client): Dr positive, Cr negative.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from agents.base import AgentResult, Context, r2
from core.config import data_dir
from core.db import q, q1

CASH_GROUPS = ("cash-in-hand", "cash in hand")
BANK_GROUPS = ("bank accounts", "bank od a/c", "bank od accounts", "bank occ a/c")
DEBTOR_GROUPS = ("sundry debtors",)
CREDITOR_GROUPS = ("sundry creditors",)


def _drcr(x: float) -> str:
    from agents.gst_agent import fmt_inr

    return f"₹{fmt_inr(abs(x))} {'Dr' if x >= 0 else 'Cr'}"


async def _company(ctx: Context, tally) -> tuple[str | None, dict | None]:
    client = q1("SELECT * FROM clients WHERE id=?", (ctx.client_id,)) if ctx.client_id else None
    company = (client or {}).get("tally_company") or None
    if not company:
        company = await tally.active_company()
    return company, client


def _write_xlsx(name: str, sheets: list[tuple[str, list[str], list[list[Any]]]], title: str) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    out = data_dir() / "reports"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}_{datetime.now():%Y%m%d_%H%M%S_%f}.xlsx"
    wb = Workbook()
    wb.remove(wb.active)
    hf, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    for sname, header, rows in sheets:
        ws = wb.create_sheet(sname[:31])
        ws.append([title])
        ws["A1"].font = Font(bold=True, size=13)
        ws.append([])
        ws.append(header)
        for c in ws[3]:
            c.font, c.fill = hf, fill
        for r in rows:
            ws.append(r)
            for ci, v in enumerate(r, 1):
                if isinstance(v, float):
                    ws.cell(ws.max_row, ci).number_format = "#,##,##0.00"
        for i, h in enumerate(header, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(14, min(45, len(str(h)) + 6))
        ws.column_dimensions["A"].width = 32
        ws.freeze_panes = "A4"
    wb.save(path)
    return str(path)


def _in(parent: str | None, groups: tuple[str, ...]) -> bool:
    return (parent or "").strip().lower() in groups


async def report(ctx: Context, kind: str, **kw) -> AgentResult:
    from core.tally_client import get_tally

    kind = (kind or "").strip().lower()
    tally = get_tally()
    try:
        company, client = await _company(ctx, tally)
    except Exception as e:  # noqa: BLE001
        return AgentResult(ok=False, agent="mis_reports", text=f"Tally se connect nahi ho paya: {e}")
    if not company:
        return AgentResult(ok=False, agent="mis_reports", needs_input="Kis client/company ki report chahiye?",
                           text="Company select nahi hai.")
    label = (client or {}).get("name") or company
    try:
        if kind in ("balances", "balance", "cash", "bank"):
            return await _balances(tally, company, label, kw)
        if kind in ("outstanding", "debtors", "creditors"):
            return await _outstanding(tally, company, label, kw)
        if kind == "ledger":
            return await _ledger(tally, company, label, kw)
        if kind == "ledgers":
            return await _ledgers(tally, company, label, kw)
        if kind == "monthly":
            return await _monthly(tally, company, label, ctx, kw)
    except Exception as e:  # noqa: BLE001 — TallyError etc.
        return AgentResult(ok=False, agent="mis_reports", text=f"Report nahi bana: {e}")
    return AgentResult(ok=False, agent="mis_reports",
                       text="Report type: balances | outstanding | ledger | ledgers | monthly")


async def _balances(tally, company: str, label: str, kw: dict) -> AgentResult:
    leds = await tally.ledgers(company, refresh=bool(kw.get("refresh")))
    cash = [l for l in leds if _in(l.get("parent"), CASH_GROUPS)]
    bank = [l for l in leds if _in(l.get("parent"), BANK_GROUPS)]
    tc, tb = r2(sum(l["closing"] for l in cash)), r2(sum(l["closing"] for l in bank))
    rows = [[l["name"], l["parent"], r2(l["closing"]), "Dr" if l["closing"] >= 0 else "Cr"] for l in cash + bank]
    rows += [["Total Cash", "", tc, ""], ["Total Bank", "", tb, ""], ["Total Cash + Bank", "", r2(tc + tb), ""]]
    path = _write_xlsx("balances", [("Balances", ["Ledger", "Group", "Closing", "Dr/Cr"], rows)],
                       f"Cash & Bank balances — {label} — {date.today():%d-%m-%Y}")
    lines = [f"💰 {label} balances:"] + [f"• {l['name']}: {_drcr(l['closing'])}" for l in cash + bank]
    lines.append(f"Total cash {_drcr(tc)}, bank {_drcr(tb)}")
    return AgentResult(ok=True, agent="mis_reports", text="\n".join(lines), files=[path],
                       data={"company": company, "cash": cash, "bank": bank, "total_cash": tc, "total_bank": tb})


async def _outstanding(tally, company: str, label: str, kw: dict) -> AgentResult:
    leds = await tally.ledgers(company, refresh=bool(kw.get("refresh")))
    top = int(kw.get("top") or 10)
    deb = sorted([l for l in leds if _in(l.get("parent"), DEBTOR_GROUPS) and abs(l["closing"]) > 0.005],
                 key=lambda l: -abs(l["closing"]))
    cre = sorted([l for l in leds if _in(l.get("parent"), CREDITOR_GROUPS) and abs(l["closing"]) > 0.005],
                 key=lambda l: -abs(l["closing"]))
    # receivable = Dr balance of debtors; payable = Cr balance of creditors (shown positive)
    td = r2(sum(l["closing"] for l in deb))
    tcr = r2(-sum(l["closing"] for l in cre))
    path = _write_xlsx("outstanding", [
        ("Debtors", ["Party", "Receivable", "Dr/Cr"],
         [[l["name"], r2(l["closing"]), "Dr" if l["closing"] >= 0 else "Cr"] for l in deb] + [["Total", td, ""]]),
        ("Creditors", ["Party", "Payable", "Dr/Cr"],
         [[l["name"], r2(-l["closing"]), "Cr" if l["closing"] <= 0 else "Dr"] for l in cre] + [["Total", tcr, ""]]),
    ], f"Outstanding — {label} — {date.today():%d-%m-%Y}")
    from agents.gst_agent import fmt_inr

    lines = [f"📒 {label} outstanding — Debtors ₹{fmt_inr(td)}, Creditors ₹{fmt_inr(tcr)}"]
    if deb:
        lines.append("Top debtors: " + ", ".join(f"{l['name']} ₹{fmt_inr(l['closing'])}" for l in deb[:top]))
    if cre:
        lines.append("Top creditors: " + ", ".join(f"{l['name']} ₹{fmt_inr(-l['closing'])}" for l in cre[:top]))
    return AgentResult(ok=True, agent="mis_reports", text="\n".join(lines), files=[path],
                       data={"company": company, "debtors": deb[:top], "creditors": cre[:top],
                             "total_debtors": td, "total_creditors": tcr})


def _fy_dates() -> tuple[str, str]:
    t = date.today()
    s = t.year if t.month >= 4 else t.year - 1
    return f"{s}-04-01", t.isoformat()


async def _ledger(tally, company: str, label: str, kw: dict) -> AgentResult:
    name = kw.get("name") or kw.get("ledger")
    if not name:
        return AgentResult(ok=False, agent="mis_reports", needs_input="Kaunsa ledger?", text="Ledger naam dein.")
    leds = await tally.ledgers(company)
    names = [l["name"] for l in leds]
    if name not in names:
        try:
            from core.tally_client import match_ledger

            best, score = match_ledger(name, names)
        except Exception:  # noqa: BLE001
            best, score = None, 0.0
        if not best or score < 0.6:
            return AgentResult(ok=False, agent="mis_reports", text=f"Ledger '{name}' nahi mila.",
                               needs_input="Ledger ka sahi naam batayein.")
        name = best
    f0, t0 = _fy_dates()
    frm = kw.get("from_date") or kw.get("frm") or kw.get("from") or f0
    to = kw.get("to_date") or kw.get("to") or t0
    vchs = await tally.ledger_vouchers(company, name, frm, to)
    rows, bal = [], 0.0
    for v in vchs:
        bal = r2(bal + float(v.get("dr") or 0) - float(v.get("cr") or 0))
        others = ", ".join(ln["ledger"] for ln in v.get("lines") or [] if ln.get("ledger") != name)
        rows.append([v.get("date"), v.get("voucher_type"), str(v.get("voucher_no") or ""), others,
                     r2(v.get("dr")), r2(v.get("cr")), bal, v.get("narration") or ""])
    tdr, tcr = r2(sum(float(v.get("dr") or 0) for v in vchs)), r2(sum(float(v.get("cr") or 0) for v in vchs))
    rows.append(["Total", "", "", "", tdr, tcr, bal, ""])
    path = _write_xlsx("ledger", [("Ledger", ["Date", "Type", "Vch No", "Particulars", "Dr", "Cr", "Running", "Narration"],
                                   rows)], f"Ledger: {name} — {label} — {frm} to {to}")
    closing = next((l["closing"] for l in leds if l["name"] == name), None)
    text = (f"📄 {name} ({frm} se {to}): {len(vchs)} vouchers, Dr ₹{tdr:,.2f} / Cr ₹{tcr:,.2f}"
            + (f", closing {_drcr(closing)}" if closing is not None else ""))
    return AgentResult(ok=True, agent="mis_reports", text=text, files=[path],
                       data={"company": company, "ledger": name, "vouchers": vchs, "total_dr": tdr, "total_cr": tcr,
                             "closing": closing})


async def _ledgers(tally, company: str, label: str, kw: dict) -> AgentResult:
    leds = await tally.ledgers(company, refresh=bool(kw.get("refresh")))
    leds = sorted(leds, key=lambda l: ((l.get("parent") or ""), l["name"]))
    path = _write_xlsx("ledgers", [("Ledgers", ["Ledger", "Group", "Closing", "Dr/Cr"],
                                    [[l["name"], l.get("parent") or "", r2(l["closing"]),
                                      "Dr" if l["closing"] >= 0 else "Cr"] for l in leds])],
                       f"Ledger list — {label}")
    return AgentResult(ok=True, agent="mis_reports", text=f"📚 {label}: {len(leds)} ledgers (Excel attached).",
                       files=[path], data={"company": company, "ledgers": leds})


async def _monthly(tally, company: str, label: str, ctx: Context, kw: dict) -> AgentResult:
    """Sales/Purchase by month from posted drafts (taxable value, excl. GST) of this client/company."""
    rows: dict[str, dict] = {}
    params: list = []
    sql = ("SELECT d.voucher, d.voucher_type FROM drafts d LEFT JOIN clients c ON c.id=d.client_id "
           "WHERE d.voucher_type IN ('Sales','Purchase') AND d.status IN ('posted','approved')")
    if ctx.client_id:
        sql += " AND d.client_id=?"
        params.append(ctx.client_id)
    for d in q(sql, params):
        try:
            v = json.loads(d["voucher"] or "{}")
        except ValueError:
            continue
        m = str(v.get("date") or "")[:7]
        if not m:
            continue
        party = v.get("party")
        lines = v.get("lines") or []
        if d["voucher_type"] == "Sales":
            amt = sum(float(l.get("cr") or 0) for l in lines
                      if l.get("ledger") != party and "gst" not in str(l.get("ledger")).lower()
                      and "round" not in str(l.get("ledger")).lower())
        else:
            amt = sum(float(l.get("dr") or 0) for l in lines
                      if l.get("ledger") != party and "gst" not in str(l.get("ledger")).lower()
                      and "round" not in str(l.get("ledger")).lower())
        e = rows.setdefault(m, {"month": m, "sales": 0.0, "purchase": 0.0})
        e["sales" if d["voucher_type"] == "Sales" else "purchase"] += amt
    data = [dict(v, sales=r2(v["sales"]), purchase=r2(v["purchase"])) for _, v in sorted(rows.items())]
    path = _write_xlsx("monthly", [("Monthly", ["Month", "Sales", "Purchase", "Gross margin"],
                                    [[r["month"], r["sales"], r["purchase"], r2(r["sales"] - r["purchase"])]
                                     for r in data])], f"Monthly Sales/Purchase — {label}")
    from agents.gst_agent import fmt_inr

    text = (f"📈 {label} monthly: " + "; ".join(f"{r['month']} S ₹{fmt_inr(r['sales'])} / P ₹{fmt_inr(r['purchase'])}"
                                               for r in data[-6:])) if data else f"{label}: abhi koi posted Sales/Purchase nahi."
    return AgentResult(ok=True, agent="mis_reports", text=text, files=[path], data={"company": company, "months": data})
