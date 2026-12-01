"""GST Agent — ITC eligibility (Sec 16 / 17(5)), RCM detection, GSTR-2B reconciliation, GST law Q&A.

All numbers (tax totals, differences) are computed in Python. AI is only used for free-text law answers.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agents.base import AgentResult, Context, r2
from core.db import audit, q, q1

TOLERANCE = 1.0  # ₹1 amount tolerance for reco

# ---------------------------------------------------------------------------- small shared helpers


def fmt_inr(x: Any, decimals: bool = False) -> str:
    """Indian digit grouping: 120000 -> '1,20,000'."""
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return str(x)
    neg = v < 0
    v = abs(v)
    whole = int(round(v)) if not decimals else int(v)
    frac = ""
    if decimals:
        frac = f"{v:.2f}"[-3:]
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + s + frac


def fy_of(d: str | date | None) -> str:
    """'2026-11' / '2026-11-28' / date -> '2026-27'."""
    if d is None:
        d = date.today()
    if isinstance(d, str):
        y, m = int(d[:4]), int(d[5:7])
    else:
        y, m = d.year, d.month
    start = y if m >= 4 else y - 1
    return f"{start}-{(start + 1) % 100:02d}"


def norm_gstin(g: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(g or "").upper())


def norm_inv(n: Any) -> str:
    s = re.sub(r"[^A-Z0-9]", "", str(n or "").upper())
    s = s.lstrip("0")
    return s or "0"


def match_key(gstin: Any, inv_no: Any) -> str:
    return f"{norm_gstin(gstin)}|{norm_inv(inv_no)}"


def parse_date(s: Any) -> str | None:
    """dd-mm-yyyy / dd/mm/yyyy / yyyy-mm-dd / datetime -> ISO yyyy-mm-dd."""
    if s is None or s == "":
        return None
    if isinstance(s, datetime):
        return s.date().isoformat()
    if isinstance(s, date):
        return s.isoformat()
    t = str(s).strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y", "%d.%m.%Y", "%d-%b-%Y", "%d-%b-%y",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def safe_name(s: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(s or "client")).strip("_") or "client"


def _num(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, (int, float)):
        return float(x)
    t = re.sub(r"[^0-9.\-]", "", str(x))
    try:
        return float(t) if t not in ("", "-", ".") else 0.0
    except ValueError:
        return 0.0


def _text_of(invoice: dict) -> str:
    """All descriptive text of an invoice/voucher, lowercase."""
    parts: list[str] = []
    for k in ("party_name", "party", "narration", "description", "desc", "nature", "category", "expense_head"):
        if invoice.get(k):
            parts.append(str(invoice[k]))
    for it in invoice.get("items") or []:
        if isinstance(it, dict):
            parts.append(str(it.get("desc") or it.get("description") or ""))
    for ln in invoice.get("lines") or []:
        if isinstance(ln, dict):
            led = str(ln.get("ledger") or "")
            if not re.search(r"(cgst|sgst|igst|utgst|cess|round)", led, re.I):
                parts.append(led)
    return " ".join(parts).lower()


def _has(text: str, kw: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None


def _tax_total(inv: dict) -> float:
    t = _num(inv.get("cgst")) + _num(inv.get("sgst")) + _num(inv.get("igst"))
    if t == 0 and inv.get("lines"):
        for ln in inv["lines"]:
            if re.search(r"(cgst|sgst|igst|utgst)", str(ln.get("ledger") or ""), re.I):
                t += _num(ln.get("dr"))
    return r2(t)


# ---------------------------------------------------------------------------- ITC (Sec 16 / 17(5))

# (category, keywords, section, exception keywords that make it eligible)
BLOCKED_17_5: list[tuple[str, list[str], str, list[str]]] = [
    ("Motor vehicle / car (seating <= 13) incl. its repair & insurance",
     ["motor car", "motor vehicle", "car", "cars", "suv", "sedan", "jeep", "scooter", "motorcycle", "motor cycle",
      "car repair", "car service", "car insurance", "vehicle insurance", "two wheeler"],
     "17(5)(a)/(ab)",
     ["for resale", "resale", "dealer", "stock in trade", "driving school", "driving training", "transportation of goods",
      "goods carriage", "goods vehicle", "truck", "bus", "passenger transport", "taxi service", "cab service for passengers",
      "car rental business"]),
    ("Food & beverages / outdoor catering",
     ["food", "foods", "beverage", "beverages", "outdoor catering", "catering", "restaurant", "meal", "meals", "lunch",
      "dinner", "breakfast", "snacks", "refreshment", "refreshments", "canteen", "hotel food", "sweets", "mithai"],
     "17(5)(b)(i)",
     ["for resale", "resale", "mandatory under law", "same line of business", "outward supply of catering"]),
    ("Beauty treatment / health services / cosmetic & plastic surgery",
     ["beauty", "beauty parlour", "salon", "spa", "cosmetic", "cosmetic surgery", "plastic surgery", "health services",
      "medical treatment"],
     "17(5)(b)(i)", ["same line of business", "for resale"]),
    ("Membership of club / health & fitness centre",
     ["club", "club membership", "membership fee", "gym", "fitness", "health club", "fitness centre", "golf"],
     "17(5)(b)(ii)", []),
    ("Life / health insurance",
     ["life insurance", "health insurance", "mediclaim", "medical insurance", "term insurance", "group health",
      "lic premium"],
     "17(5)(b)(i)", ["mandatory under law", "obligatory"]),
    ("Travel benefits to employees (leave / home travel concession)",
     ["leave travel", "ltc", "home travel concession", "holiday package", "tour package", "vacation", "employee travel benefit"],
     "17(5)(b)(iii)", []),
    ("Works contract / construction of immovable property (other than plant & machinery)",
     ["works contract", "construction of building", "building construction", "civil construction", "civil work",
      "construction", "flooring", "boundary wall", "renovation of building"],
     "17(5)(c)/(d)",
     ["plant and machinery", "plant & machinery", "for further supply of works contract", "same line of business"]),
    ("Goods/services for personal consumption",
     ["personal", "personal use", "personal consumption", "household", "for owner", "family use"],
     "17(5)(g)", []),
    ("Gifts / free samples / goods lost, stolen, destroyed",
     ["gift", "gifts", "diwali gift", "free sample", "free samples", "free of cost", "foc", "lost", "stolen",
      "destroyed", "written off"],
     "17(5)(h)", []),
]

SEC16_NOTE = ("Sec 16 conditions: (a) tax invoice/debit note in hand, (b) goods/services received, "
              "(c) supplier ne GSTR-1 file kiya aur invoice GSTR-2B mein dikh raha ho (16(2)(aa)), "
              "(d) tax govt ko paid ho, (e) supplier ko 180 din mein payment, "
              "(f) claim 30 Nov of next FY tak (16(4)).")


def itc_check(invoice: dict) -> dict:
    """{eligible, reason, section, category, rcm, note}. Keyword rules — owner/checker should verify."""
    invoice = invoice or {}
    text = _text_of(invoice)
    for category, kws, section, exceptions in BLOCKED_17_5:
        hit = next((k for k in sorted(kws, key=len, reverse=True) if _has(text, k)), None)
        if not hit:
            continue
        exc = next((e for e in exceptions if _has(text, e)), None)
        if exc:
            continue
        return {"eligible": False, "section": section, "category": category,
                "reason": f"ITC blocked u/s {section}: {category} ('{hit}' mila). Verify karein.",
                "rcm": is_rcm(invoice), "note": SEC16_NOTE}
    rcm = is_rcm(invoice)
    gstin = norm_gstin(invoice.get("party_gstin") or invoice.get("gstin"))
    tax = _tax_total(invoice)
    if rcm:
        return {"eligible": True, "section": "9(3)/9(4) + 16", "category": "RCM",
                "reason": "RCM supply — tax khud pay karke (cash ledger) ITC claim ho sakta hai. Self-invoice banayein.",
                "rcm": True, "note": SEC16_NOTE}
    if not gstin:
        return {"eligible": False, "section": "16(2)(a)", "category": "Unregistered supplier",
                "reason": "Supplier GSTIN nahi hai — tax invoice ke bina ITC nahi milega.", "rcm": False,
                "note": SEC16_NOTE}
    if tax <= 0:
        return {"eligible": False, "section": "16", "category": "No GST charged",
                "reason": "Invoice par GST charge nahi hua — ITC nil.", "rcm": False, "note": SEC16_NOTE}
    return {"eligible": True, "section": "16", "category": "Eligible",
            "reason": "17(5) blocked list mein nahi hai — ITC eligible (2B mein invoice check karein).",
            "rcm": False, "note": SEC16_NOTE}


# ---------------------------------------------------------------------------- RCM (Sec 9(3) / 9(4))

# (category, keywords, applies_only_when_supplier_charged_no_gst, needs_unregistered_supplier)
RCM_RULES: list[tuple[str, list[str], bool, bool]] = [
    ("GTA / freight (goods transport agency)",
     ["gta", "goods transport agency", "goods transport", "freight", "freight charges", "transport charges", "cartage",
      "lorry hire", "truck hire", "transportation charges", "bilty", "consignment note"], True, False),
    ("Legal services by advocate / firm of advocates",
     ["advocate", "legal fees", "legal services", "legal", "lawyer", "law firm", "senior advocate"], True, False),
    ("Security services by non-body-corporate", ["security services", "security service", "security guard",
                                                 "security guards", "security charges"], True, False),
    ("Sponsorship services", ["sponsorship", "sponsor"], True, False),
    ("Director sitting fees / services by director", ["sitting fees", "director sitting fee", "director fees",
                                                     "director remuneration", "director commission"], True, False),
    ("Renting of commercial property by unregistered person to registered person",
     ["rent", "office rent", "shop rent", "commercial rent", "godown rent", "warehouse rent", "building rent"], True, True),
]


def rcm_detail(invoice: dict) -> dict | None:
    invoice = invoice or {}
    text = _text_of(invoice)
    tax = _tax_total(invoice)
    gstin = norm_gstin(invoice.get("party_gstin") or invoice.get("gstin"))
    for category, kws, only_no_tax, needs_unreg in RCM_RULES:
        hit = next((k for k in sorted(kws, key=len, reverse=True) if _has(text, k)), None)
        if not hit:
            continue
        if only_no_tax and tax > 0:
            continue  # supplier charged GST under forward charge
        if needs_unreg and gstin:
            continue
        if needs_unreg and any(_has(text, w) for w in ("residential", "residence", "house rent", "flat rent")):
            continue
        return {"category": category, "keyword": hit, "section": "9(3)" if not needs_unreg else "9(3) (N/N 09/2024)",
                "reason": f"RCM lagega: {category} ('{hit}'). Tax recipient ko pay karna hai."}
    return None


def is_rcm(invoice: dict) -> bool:
    return rcm_detail(invoice) is not None


# ---------------------------------------------------------------------------- GSTR-2B reco


def _row(gstin, name, inv_no, inv_date, value, taxable, igst, cgst, sgst, source, ref=None) -> dict:
    return {"gstin": norm_gstin(gstin), "party": str(name or "").strip(), "invoice_no": str(inv_no or "").strip(),
            "invoice_date": parse_date(inv_date) or (str(inv_date) if inv_date else ""), "value": r2(_num(value)),
            "taxable": r2(_num(taxable)), "igst": r2(_num(igst)), "cgst": r2(_num(cgst)), "sgst": r2(_num(sgst)),
            "tax": r2(_num(igst) + _num(cgst) + _num(sgst)), "source": source, "ref": ref}


def parse_2b_json(obj: Any) -> list[dict]:
    """Official GSTR-2B JSON: data.docdata.b2b[].{ctin, trdnm, inv[].{inum, dt, val, items[].{txval,igst,cgst,sgst}}}.
    Also accepts GSTR-2A style inv[].itms[].itm_det."""
    if isinstance(obj, (str, bytes)):
        obj = json.loads(obj)
    node = obj
    if isinstance(node, dict) and "data" in node and isinstance(node["data"], dict):
        node = node["data"]
    docdata = node.get("docdata", node) if isinstance(node, dict) else {}
    out: list[dict] = []
    for sec in ("b2b", "b2ba"):
        for sup in docdata.get(sec, []) or []:
            ctin, trd = sup.get("ctin"), sup.get("trdnm") or sup.get("trade_name") or ""
            for inv in sup.get("inv", []) or []:
                tx = ig = cg = sg = 0.0
                items = inv.get("items")
                if items is None and inv.get("itms"):
                    items = [i.get("itm_det", i) for i in inv["itms"]]
                if items:
                    for it in items:
                        tx += _num(it.get("txval"))
                        ig += _num(it.get("igst", it.get("iamt")))
                        cg += _num(it.get("cgst", it.get("camt")))
                        sg += _num(it.get("sgst", it.get("samt")))
                else:
                    tx, ig, cg, sg = (_num(inv.get("txval")), _num(inv.get("igst")), _num(inv.get("cgst")),
                                      _num(inv.get("sgst")))
                out.append(_row(ctin, trd, inv.get("inum"), inv.get("dt") or inv.get("idt"), inv.get("val"), tx, ig, cg,
                                sg, "2B", ref=sec))
    return out


_HEAD_PATTERNS = {
    "gstin": [r"gstin"],
    "party": [r"trade.*name", r"legal.*name", r"supplier name", r"party", r"^name"],
    "invoice_no": [r"invoice\s*(number|no)", r"^inv(oice)?\s*no", r"document\s*number", r"bill\s*no"],
    "invoice_date": [r"invoice\s*date", r"document\s*date", r"^date", r"bill\s*date"],
    "value": [r"invoice\s*value", r"total\s*value", r"document\s*value"],
    "taxable": [r"taxable"],
    "igst": [r"integrated", r"\bigst\b"],
    "cgst": [r"central", r"\bcgst\b"],
    "sgst": [r"state.*tax", r"\bsgst\b", r"ut\s*tax", r"utgst"],
}


def _map_headers(cells: list[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for idx, c in enumerate(cells):
        if c is None:
            continue
        t = re.sub(r"\s+", " ", str(c).strip().lower().replace("\n", " "))
        t = re.sub(r"\(.*?\)|₹", "", t).strip()
        for field, pats in _HEAD_PATTERNS.items():
            if field in out:
                continue
            if field == "sgst" and ("central" in t or "integrated" in t):
                continue
            if field == "party" and "gstin" in t:
                continue
            if any(re.search(p, t) for p in pats):
                out[field] = idx
                break
    return out


def parse_2b_excel(path: str | Path) -> list[dict]:
    """Official 2B Excel (B2B sheet, 2 header rows merged) or any simple sheet with GSTIN/Invoice no columns."""
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True, read_only=True)
    sheets = [ws for ws in wb.worksheets if ws.title.strip().upper() == "B2B"] or list(wb.worksheets)
    out: list[dict] = []
    for ws in sheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        hdr_i = None
        for i, r in enumerate(rows[:40]):
            texts = [str(c).lower() for c in r if c is not None]
            nxt = [str(c).lower() for c in (rows[i + 1] if i + 1 < len(rows) else []) if c is not None]
            if any("gstin" in t for t in texts) and any("invoice" in t or "inv" == t for t in texts + nxt):
                hdr_i = i
                break
        if hdr_i is None:
            continue
        cols = _map_headers(rows[hdr_i])
        start = hdr_i + 1
        # official format: second header row below (Invoice number / Invoice Date / ...)
        if hdr_i + 1 < len(rows):
            sub = _map_headers(rows[hdr_i + 1])
            if "invoice_no" in sub or "taxable" in sub:
                for k, v in sub.items():
                    if k not in cols or k in ("invoice_no", "invoice_date", "value", "taxable", "igst", "cgst", "sgst"):
                        cols[k] = v
                start = hdr_i + 2
        if "gstin" not in cols or "invoice_no" not in cols:
            continue
        for r in rows[start:]:
            def g(f):
                i = cols.get(f)
                return r[i] if i is not None and i < len(r) else None
            gst = g("gstin")
            if not gst or not re.match(r"^[0-9]{2}[A-Z0-9]{10,13}$", norm_gstin(gst)):
                continue
            out.append(_row(gst, g("party"), g("invoice_no"), g("invoice_date"), g("value"), g("taxable"), g("igst"),
                            g("cgst"), g("sgst"), "2B", ref=ws.title))
    wb.close()
    return out


def _invoice_from_extracted(ext: Any) -> dict | None:
    if not ext:
        return None
    if isinstance(ext, str):
        try:
            ext = json.loads(ext)
        except ValueError:
            return None
    if isinstance(ext, dict) and isinstance(ext.get("invoice"), dict):
        ext = ext["invoice"]
    return ext if isinstance(ext, dict) else None


def books_purchases(client_id: int, month: str) -> list[dict]:
    """Purchase invoices in books for client+month: documents.extracted + Purchase drafts (deduped)."""
    out: list[dict] = []
    seen_docs: set[int] = set()
    for d in q("SELECT * FROM documents WHERE client_id=? ORDER BY id", (client_id,)):
        inv = _invoice_from_extracted(d.get("extracted"))
        if not inv:
            continue
        kind = (d.get("kind") or "").lower()
        dk = (inv.get("doc_kind") or "").lower()
        if not (kind.startswith("purchase") or dk == "purchase"):
            continue
        if (d.get("status") or "") in ("rejected", "duplicate", "error"):
            continue
        idate = parse_date(inv.get("invoice_date")) or ""
        if not (d.get("month") == month or idate[:7] == month):
            continue
        seen_docs.add(d["id"])
        out.append(_row(inv.get("party_gstin"), inv.get("party_name"), inv.get("invoice_no"), idate,
                        inv.get("total"), inv.get("taxable_value"), inv.get("igst"), inv.get("cgst"), inv.get("sgst"),
                        "books", ref=f"doc#{d['id']}"))
    for dr in q("SELECT * FROM drafts WHERE client_id=? AND voucher_type='Purchase' "
                "AND status NOT IN ('rejected','expired','undone') ORDER BY id", (client_id,)):
        if dr.get("document_id") in seen_docs:
            continue
        try:
            v = json.loads(dr.get("voucher") or "{}")
        except ValueError:
            continue
        if str(v.get("date") or "")[:7] != month:
            continue
        ig = cg = sg = tx = 0.0
        total = 0.0
        for ln in v.get("lines") or []:
            led = str(ln.get("ledger") or "").lower()
            amt = _num(ln.get("dr"))
            total += _num(ln.get("cr"))
            if "igst" in led:
                ig += amt
            elif "cgst" in led:
                cg += amt
            elif "sgst" in led or "utgst" in led:
                sg += amt
            elif amt and not re.search(r"round|tds|cess", led):
                tx += amt
        out.append(_row(v.get("gstin"), v.get("party"), v.get("voucher_no"), v.get("date"), total, tx, ig, cg, sg,
                        "books", ref=f"draft#{dr['id']}"))
    return out


def reconcile(books: list[dict], twob: list[dict], tolerance: float = TOLERANCE) -> dict:
    bmap: dict[str, dict] = {}
    for b in books:
        bmap.setdefault(match_key(b["gstin"], b["invoice_no"]), b)
    tmap: dict[str, dict] = {}
    for t in twob:
        k = match_key(t["gstin"], t["invoice_no"])
        if k in tmap:  # same invoice twice in 2B (b2b + amendment): keep latest
            pass
        tmap[k] = t
    matched, diff, books_only, twob_only = [], [], [], []
    for k, b in bmap.items():
        t = tmap.get(k)
        if not t:
            books_only.append(b)
            continue
        d_tax = r2(b["tax"] - t["tax"])
        d_txv = r2(b["taxable"] - t["taxable"])
        row = {"key": k, "books": b, "twob": t, "tax_diff": d_tax, "taxable_diff": d_txv}
        if abs(d_tax) > tolerance or abs(d_txv) > tolerance:
            diff.append(row)
        else:
            matched.append(row)
    for k, t in tmap.items():
        if k not in bmap:
            twob_only.append(t)
    summ = {
        "books_count": len(bmap), "twob_count": len(tmap), "matched": len(matched), "amount_diff": len(diff),
        "books_not_2b": len(books_only), "twob_not_books": len(twob_only),
        "itc_books": r2(sum(b["tax"] for b in bmap.values())), "itc_2b": r2(sum(t["tax"] for t in tmap.values())),
        "itc_books_not_2b": r2(sum(b["tax"] for b in books_only)),
        "itc_2b_not_books": r2(sum(t["tax"] for t in twob_only)),
        "itc_diff": r2(sum(r["tax_diff"] for r in diff)),
        "parties_books_not_2b": len({b["gstin"] or b["party"] for b in books_only}),
        "parties_2b_not_books": len({t["gstin"] or t["party"] for t in twob_only}),
    }
    return {"matched": matched, "amount_diff": diff, "books_not_2b": books_only, "twob_not_books": twob_only,
            "summary": summ}


def _write_reco_xlsx(path: Path, res: dict, title: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F4E78")
    money = "#,##,##0.00"
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    s = res["summary"]
    rows = [("Invoices in books", s["books_count"]), ("Invoices in GSTR-2B", s["twob_count"]),
            ("Matched", s["matched"]), ("Amount difference", s["amount_diff"]),
            ("Books mein, 2B mein nahi", s["books_not_2b"]), ("2B mein, books mein nahi", s["twob_not_books"]),
            ("ITC as per books", s["itc_books"]), ("ITC as per 2B", s["itc_2b"]),
            ("ITC books-not-2B (risk)", s["itc_books_not_2b"]), ("ITC 2B-not-books (missed?)", s["itc_2b_not_books"]),
            ("ITC difference in matched-with-diff", s["itc_diff"])]
    ws.append([])
    ws.append(["Particular", "Value"])
    for c in ws[3]:
        c.font, c.fill = head_font, head_fill
    for r in rows:
        ws.append(list(r))
        if isinstance(r[1], float):
            ws.cell(ws.max_row, 2).number_format = money
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 18

    cols = ["GSTIN", "Party", "Invoice No", "Invoice Date", "Invoice Value", "Taxable", "IGST", "CGST", "SGST",
            "Total Tax", "Source/Ref"]

    def sheet(name: str, header: list[str], data: list[list[Any]], money_from: int, fill: str | None = None):
        w = wb.create_sheet(name)
        w.append(header)
        for c in w[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(wrap_text=True, vertical="center")
        for row in data:
            w.append(row)
            for ci in range(money_from, len(row) + 1):
                if isinstance(row[ci - 1], (int, float)):
                    w.cell(w.max_row, ci).number_format = money
            if fill:
                for c in w[w.max_row]:
                    c.fill = PatternFill("solid", fgColor=fill)
        for i, h in enumerate(header, 1):
            w.column_dimensions[get_column_letter(i)].width = max(12, min(40, len(h) + 4))
        w.freeze_panes = "A2"

    def flat(r: dict) -> list[Any]:
        return [r["gstin"], r["party"], r["invoice_no"], r["invoice_date"], r["value"], r["taxable"], r["igst"],
                r["cgst"], r["sgst"], r["tax"], r.get("ref") or r["source"]]

    sheet("Matched", cols, [flat(m["books"]) for m in res["matched"]], 5)
    sheet("Books-not-2B", cols, [flat(b) for b in res["books_not_2b"]], 5, "FCE4D6")
    sheet("2B-not-Books", cols, [flat(t) for t in res["twob_not_books"]], 5, "FFF2CC")
    dh = ["GSTIN", "Party", "Invoice No", "Taxable (Books)", "Taxable (2B)", "Taxable Diff", "Tax (Books)", "Tax (2B)",
          "Tax Diff"]
    sheet("Amount-diff", dh, [[d["books"]["gstin"], d["books"]["party"] or d["twob"]["party"], d["books"]["invoice_no"],
                               d["books"]["taxable"], d["twob"]["taxable"], d["taxable_diff"], d["books"]["tax"],
                               d["twob"]["tax"], d["tax_diff"]] for d in res["amount_diff"]], 4, "F8CBAD")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def load_2b(path: str | Path) -> list[dict]:
    p = Path(path)
    if p.suffix.lower() == ".json":
        return parse_2b_json(p.read_text(encoding="utf-8-sig"))
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        return parse_2b_excel(p)
    # sniff
    raw = p.read_bytes()
    if raw[:2] == b"PK":
        return parse_2b_excel(p)
    return parse_2b_json(raw.decode("utf-8-sig"))


async def reco_2b(client_id: int, month: str, gstr2b_path: str) -> AgentResult:
    from core.config import data_dir

    client = q1("SELECT * FROM clients WHERE id=?", (client_id,))
    if not client:
        return AgentResult(ok=False, text="Client nahi mila — pehle client select karein.", agent="gst_agent",
                           needs_input="Kis client ka 2B reco karna hai?")
    if not re.match(r"^\d{4}-\d{2}$", str(month or "")):
        return AgentResult(ok=False, text="Month YYYY-MM format mein dein (jaise 2026-11).", agent="gst_agent",
                           needs_input="Kaunsa month? (YYYY-MM)")
    try:
        twob = load_2b(gstr2b_path)
    except Exception as e:  # noqa: BLE001
        return AgentResult(ok=False, text=f"GSTR-2B file padh nahi paya: {e}", agent="gst_agent")
    books = books_purchases(client_id, month)
    res = reconcile(books, twob)
    s = res["summary"]
    out = (data_dir() / "clients" / safe_name(client["name"]) / fy_of(month) / month /
           f"reco_2b_{month}_{datetime.now():%H%M%S}.xlsx")
    _write_reco_xlsx(out, res, f"GSTR-2B Reco — {client['name']} — {month}")
    lines = [f"2B Reco {client['name']} {month}: {s['matched']} matched, {s['amount_diff']} amount diff."]
    if s["books_not_2b"]:
        lines.append(f"₹{fmt_inr(s['itc_books_not_2b'])} ITC 2B mein nahi — {s['parties_books_not_2b']} parties "
                     f"({s['books_not_2b']} bills). Party se GSTR-1 file karwayein.")
    if s["twob_not_books"]:
        lines.append(f"₹{fmt_inr(s['itc_2b_not_books'])} ITC 2B mein hai par books mein nahi — "
                     f"{s['parties_2b_not_books']} parties ({s['twob_not_books']} bills). Bills mangwayein.")
    if not s["books_not_2b"] and not s["twob_not_books"] and not s["amount_diff"]:
        lines.append("Sab match ✅")
    audit("info", client_id=client_id, actor="gst_agent", detail={"reco_2b": month, **s, "file": str(out)})
    data = {"summary": s,
            "books_not_2b": res["books_not_2b"], "twob_not_books": res["twob_not_books"],
            "amount_diff": [{"gstin": d["books"]["gstin"], "invoice_no": d["books"]["invoice_no"],
                             "tax_diff": d["tax_diff"], "taxable_diff": d["taxable_diff"]} for d in res["amount_diff"]]}
    return AgentResult(ok=True, text="\n".join(lines), data=data, files=[str(out)], agent="gst_agent")


# ---------------------------------------------------------------------------- law Q&A

GST_SYSTEM = ("You are a GST expert for an Indian Chartered Accountant. Answer briefly in Hinglish, cite the exact "
              "section/rule/notification of CGST Act 2017, mention due dates where relevant, and end with "
              "'(verify karein — latest notification check karein)'. If unsure, say so.")

_FALLBACK_KB: list[tuple[list[str], str]] = [
    (["17(5)", "blocked", "itc"],
     "Sec 17(5) blocked ITC: motor car (<=13 seats, except resale/transport/training), food & beverages, outdoor "
     "catering, beauty, health services, club/gym membership, life/health insurance, travel benefits to employees, "
     "works contract/construction of immovable property, personal consumption, gifts/free samples, lost/stolen goods. "
     "ITC conditions Sec 16(2) + 16(4) time limit (30 Nov of next FY)."),
    (["rcm", "reverse"],
     "RCM Sec 9(3) N/N 13/2017: GTA (agar forward charge 5%/12% opt nahi kiya), advocate/legal services, security "
     "services (non-body-corporate), sponsorship, director services, commercial property rent from unregistered "
     "person to registered person (N/N 09/2024). Sec 9(4) notified cases. Tax cash ledger se pay; ITC same month."),
    (["3b", "gstr-3b", "gstr3b"],
     "GSTR-3B monthly due 20th of next month (QRMP: 22nd/24th by state). Late fee Sec 47 ₹50/day (₹20 nil), "
     "interest Sec 50 @18% on net cash liability."),
    (["gstr-1", "gstr1", "gstr 1"],
     "GSTR-1 monthly due 11th of next month (QRMP: 13th after quarter, IFF optional). Sec 37."),
    (["gstr-9", "annual"], "GSTR-9 annual return due 31 Dec after FY end (Sec 44); GSTR-9C if turnover > ₹5 Cr."),
    (["composition"], "Composition Sec 10: turnover limit ₹1.5 Cr (₹75 L special category), services ₹50 L (Sec 10(2A)). "
                      "CMP-08 quarterly 18th, GSTR-4 annual 30 Apr."),
    (["e-invoice", "einvoice"], "E-invoice mandatory if aggregate turnover > ₹5 Cr in any FY since 2017-18 (Rule 48(4))."),
    (["e-way", "eway"], "E-way bill Rule 138: goods value > ₹50,000 movement."),
]


async def answer(ctx: Context, question: str) -> AgentResult:
    question = (question or "").strip()
    try:
        from core import ai_router

        resp = await ai_router.ask("gst_agent", question, system=GST_SYSTEM)
        text = resp.text.strip()
        if "verify" not in text.lower():
            text += "\n(verify karein)"
        return AgentResult(ok=True, text=text, model=resp.model, agent="gst_agent")
    except Exception:  # noqa: BLE001 — AIUnavailable or router missing
        ql = question.lower()
        for kws, ans in _FALLBACK_KB:
            if any(k in ql for k in kws):
                return AgentResult(ok=True, text=ans + "\n(AI offline — rule-based jawab, verify karein)",
                                   agent="gst_agent")
        return AgentResult(ok=True, agent="gst_agent",
                           text="AI abhi available nahi hai. Sawal note kar liya — CGST Act / CBIC site par verify "
                                "karein ya baad mein poochein.")
