"""Invoice Reader — PDF (pdfplumber text + regex, works with NO AI), image (vision AI), xlsx/csv (header mapping).

extract(path, mime, ctx) -> AgentResult  data={"invoice": {...}, "uncertain": [...], "gstins": [...]}
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agents.base import AgentResult, Context, r2
from core.db import q, q1

GST_RATES = [0, 0.1, 0.25, 1, 1.5, 3, 5, 6, 12, 18, 28, 40]
GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z])\b")
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
NUM_RE = r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"

STATE_CODES = {
    "jammu and kashmir": "01", "himachal pradesh": "02", "punjab": "03", "chandigarh": "04", "uttarakhand": "05",
    "haryana": "06", "delhi": "07", "rajasthan": "08", "uttar pradesh": "09", "bihar": "10", "sikkim": "11",
    "arunachal pradesh": "12", "nagaland": "13", "manipur": "14", "mizoram": "15", "tripura": "16",
    "meghalaya": "17", "assam": "18", "west bengal": "19", "jharkhand": "20", "odisha": "21", "chhattisgarh": "22",
    "madhya pradesh": "23", "gujarat": "24", "daman and diu": "25", "dadra and nagar haveli": "26",
    "maharashtra": "27", "andhra pradesh": "37", "karnataka": "29", "goa": "30", "lakshadweep": "31",
    "kerala": "32", "tamil nadu": "33", "puducherry": "34", "andaman and nicobar islands": "35",
    "telangana": "36", "ladakh": "38",
}


# ---------------------------------------------------------------- GSTIN / helpers
def gstin_checksum(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14.upper()):
        v = _CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return _CHARS[(36 - total % 36) % 36]


def validate_gstin(g: Any) -> bool:
    if not isinstance(g, str):
        return False
    g = g.strip().upper()
    if len(g) != 15 or not GSTIN_RE.fullmatch(g):
        return False
    try:
        return gstin_checksum(g[:14]) == g[14]
    except ValueError:
        return False


def state_code(state_or_gstin: str | None) -> str | None:
    if not state_or_gstin:
        return None
    s = str(state_or_gstin).strip()
    if re.match(r"^\d{2}", s):
        return s[:2]
    return STATE_CODES.get(s.lower())


def to_num(s: Any) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).replace("₹", "").replace("Rs.", "").replace("Rs", "").replace("INR", "").replace(",", "").strip()
    t = t.replace("(", "-").replace(")", "")
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    return float(m.group()) if m else None


def parse_date(s: Any) -> str | None:
    """dd-mm-yyyy, dd/mm/yyyy, dd.mm.yy, dd-Mon-yyyy, dd Mon yyyy, yyyy-mm-dd, datetime -> ISO."""
    if s is None or s == "":
        return None
    if isinstance(s, datetime):
        return s.date().isoformat()
    if isinstance(s, date):
        return s.isoformat()
    t = str(s).strip()
    m = re.search(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return _mk(y, mo, d)
    m = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b", t)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return _mk(y + 2000 if y < 100 else y, mo, d)
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?[-/.\s,]*([A-Za-z]{3,9})[-/.\s,']*(\d{2,4})\b", t)
    if m and m.group(2)[:3].lower() in MONTHS:
        d, mo, y = int(m.group(1)), MONTHS[m.group(2)[:3].lower()], int(m.group(3))
        return _mk(y + 2000 if y < 100 else y, mo, d)
    m = re.search(r"\b([A-Za-z]{3,9})[-/.\s]+(\d{1,2}),?[-/.\s]+(\d{4})\b", t)
    if m and m.group(1)[:3].lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
    return None


def _mk(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def snap_rate(rate: float | None) -> float | None:
    if rate is None:
        return None
    best = min(GST_RATES, key=lambda r: abs(r - rate))
    return best if abs(best - rate) <= 0.6 else round(rate, 2)


def _client(ctx: Context | None) -> dict | None:
    if ctx and ctx.client_id:
        return q1("SELECT * FROM clients WHERE id=?", (ctx.client_id,))
    return None


# ---------------------------------------------------------------- duplicate check
def is_duplicate(client_id, party_gstin_or_name, invoice_no) -> bool:
    if not invoice_no:
        return False
    inv = re.sub(r"\s+", "", str(invoice_no)).upper()
    who = str(party_gstin_or_name or "").strip().lower()

    def same_party(gstin: Any, name: Any) -> bool:
        if not who:
            return True
        return who in (str(gstin or "").strip().lower(), str(name or "").strip().lower())

    for d in q("SELECT voucher FROM drafts WHERE client_id IS ? AND status NOT IN"
               " ('rejected','expired','undone','checker_failed','post_failed')", (client_id,)):
        try:
            v = json.loads(d["voucher"] or "{}")
        except ValueError:
            continue
        if re.sub(r"\s+", "", str(v.get("voucher_no") or "")).upper() == inv and \
                same_party(v.get("gstin"), v.get("party") or v.get("party_name")):
            return True
    for d in q("SELECT extracted FROM documents WHERE client_id IS ? AND status IN ('drafted','entered')",
               (client_id,)):
        try:
            ex = json.loads(d["extracted"] or "{}")
        except ValueError:
            continue
        for invd in [ex.get("invoice") or {}] + list(ex.get("invoices") or []):
            if re.sub(r"\s+", "", str(invd.get("invoice_no") or "")).upper() == inv and \
                    same_party(invd.get("party_gstin"), invd.get("party_name")):
                return True
    return False


# ---------------------------------------------------------------- text parser (no AI)
TITLE_WORDS = ("tax invoice", "invoice", "original", "duplicate", "triplicate", "bill of supply", "gstin",
               "page", "e-invoice", "irn", "ack", "copy", "recipient", "supplier", "transporter")


def _amount_on_line(line: str) -> float | None:
    """Last number on the line that is not a percentage / rate."""
    clean = re.sub(r"(" + NUM_RE + r")\s*%", " ", line)
    clean = GSTIN_RE.sub(" ", clean)
    nums = re.findall(NUM_RE, clean)
    return to_num(nums[-1]) if nums else None


def _rate_on_line(line: str) -> float | None:
    m = re.search(r"(" + NUM_RE + r")\s*%", line)
    return to_num(m.group(1)) if m else None


def parse_invoice_text(text: str, client_gstin: str | None = None) -> tuple[dict, list[str], list[str]]:
    """Returns (invoice, uncertain_fields, gstins_found)."""
    uncertain: list[str] = []
    up = text.upper()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    found: list[str] = []
    for g in GSTIN_RE.findall(up):
        if g not in found:
            found.append(g)
    valid = [g for g in found if validate_gstin(g)]
    pool = valid or found
    cg = (client_gstin or "").upper() or None
    inv: dict[str, Any] = {"party_name": None, "party_gstin": None, "invoice_no": None, "invoice_date": None,
                           "place_of_supply": None, "items": [], "taxable_value": None, "cgst": 0.0, "sgst": 0.0,
                           "igst": 0.0, "cess": 0.0, "total": None, "buyer_gstin": None, "doc_kind": "purchase"}
    if found and not valid:
        uncertain.append("party_gstin")
    others = [g for g in pool if g != cg]
    if cg and pool and pool[0] == cg:
        inv["doc_kind"] = "sales"
        inv["party_gstin"] = others[0] if others else None
        inv["buyer_gstin"] = inv["party_gstin"]
    else:
        inv["party_gstin"] = others[0] if others else None
        if cg and cg in pool:
            inv["buyer_gstin"] = cg
        elif len(others) > 1:
            inv["buyer_gstin"] = others[1]

    # invoice no
    m = re.search(r"(?:invoice|inv|bill)\s*(?:no|number|num|#)\.?\s*[:\-#]?\s*([A-Za-z0-9][A-Za-z0-9\-/_]*)",
                  text, re.I)
    if m and m.group(1).lower() not in ("date", "dated", "dt"):
        inv["invoice_no"] = m.group(1).strip("-/")
    else:
        uncertain.append("invoice_no")

    # date
    m = re.search(r"(?:invoice\s*date|inv\.?\s*date|bill\s*date|dated|date)\s*[:\-]?\s*([^\n]{6,22})", text, re.I)
    d = parse_date(m.group(1)) if m else None
    if not d:
        for l in lines:
            d = parse_date(l)
            if d:
                break
        if d:
            uncertain.append("invoice_date")
    inv["invoice_date"] = d
    if not d:
        uncertain.append("invoice_date")

    # place of supply
    m = re.search(r"place\s*of\s*supply\s*[:\-]?\s*(\d{2})?\s*[-\s]*([A-Za-z][A-Za-z &]+)?", text, re.I)
    if m:
        inv["place_of_supply"] = m.group(1) or state_code((m.group(2) or "").strip())

    # amounts
    taxable = None
    cg_amt = sg_amt = ig_amt = cess = 0.0
    cg_seen = sg_seen = ig_seen = False
    rates: list[float] = []
    totals: list[float] = []
    for l in lines:
        low = l.lower()
        if re.search(r"taxable\s*(value|amount|amt)|assessable\s*value|sub\s*-?\s*total", low) and taxable is None:
            a = _amount_on_line(l)
            if a is not None:
                taxable = a
            continue
        if low.startswith("total") and re.search(r"\b(cgst|sgst|igst|tax)\b", low) and \
                not re.search(r"(grand|invoice)\s*total|total\s*(amount|invoice|payable)", low):
            continue
        if re.search(r"\bcgst\b", low) and not re.search(r"\bsgst\b|\bigst\b", low):
            a = _amount_on_line(l)
            if a is not None:
                cg_amt += a
                cg_seen = True
                r = _rate_on_line(l)
                if r:
                    rates.append(r * 2)
            continue
        if re.search(r"\b(sgst|utgst)\b", low) and not re.search(r"\bigst\b", low):
            a = _amount_on_line(l)
            if a is not None:
                sg_amt += a
                sg_seen = True
            continue
        if re.search(r"\bigst\b", low):
            a = _amount_on_line(l)
            if a is not None:
                ig_amt += a
                ig_seen = True
                r = _rate_on_line(l)
                if r:
                    rates.append(r)
            continue
        if re.search(r"\bcess\b", low):
            a = _amount_on_line(l)
            if a is not None:
                cess += a
            continue
        if re.search(r"grand\s*total|invoice\s*(total|value|amount)|total\s*(amount|invoice|payable)|net\s*(amount|payable)|amount\s*payable|^total\b", low):
            if "in words" in low or "rupees" in low and not re.search(r"\d", low):
                continue
            a = _amount_on_line(l)
            if a is not None:
                totals.append(a)
    total = max(totals) if totals else None
    tax = r2(cg_amt + sg_amt + ig_amt + cess)
    if taxable is None and total is not None:
        taxable = r2(total - tax)
        uncertain.append("taxable_value")
    if total is None and taxable is not None:
        total = r2(taxable + tax)
        uncertain.append("total")
    inv.update(taxable_value=r2(taxable) if taxable is not None else None, cgst=r2(cg_amt), sgst=r2(sg_amt),
               igst=r2(ig_amt), cess=r2(cess), total=r2(total) if total is not None else None)
    if taxable is None:
        uncertain.append("taxable_value")
    if total is None:
        uncertain.append("total")
    if cg_seen != sg_seen or abs(cg_amt - sg_amt) > 0.5:
        uncertain.append("cgst")
    if taxable is not None and total is not None and abs(r2(taxable + tax) - r2(total)) > 1.0:
        uncertain.append("total")

    # items: lines with an HSN code followed by numbers
    for l in lines:
        m = re.match(r"^(?:\d{1,3}[.)]?\s+)?(?P<desc>[A-Za-z][A-Za-z0-9 .,&()\-/]*?)\s+(?P<hsn>\d{4}|\d{6}|\d{8})\s+(?P<rest>.+)$", l)
        if not m:
            continue
        nums = [to_num(x) for x in re.findall(NUM_RE, re.sub(r"(" + NUM_RE + r")\s*%", " ", m.group("rest")))]
        rate = _rate_on_line(m.group("rest"))
        if len(nums) < 1:
            continue
        item = {"desc": m.group("desc").strip(), "hsn": m.group("hsn"), "qty": nums[0] if len(nums) >= 3 else 1,
                "rate": nums[-2] if len(nums) >= 2 else nums[-1], "taxable": r2(nums[-1]),
                "gst_rate": snap_rate(rate) if rate is not None else None}
        inv["items"].append(item)

    inv_rate = None
    if inv["taxable_value"]:
        inv_rate = snap_rate((inv["cgst"] + inv["sgst"] + inv["igst"]) / inv["taxable_value"] * 100)
    elif rates:
        inv_rate = snap_rate(rates[0])
    for it in inv["items"]:
        if it.get("gst_rate") is None:
            it["gst_rate"] = inv_rate
    if inv["items"] and inv["taxable_value"] and abs(sum(i["taxable"] for i in inv["items"]) - inv["taxable_value"]) > 1:
        inv["items"] = []  # unreliable item parse -> single summary item
    if not inv["items"] and inv["taxable_value"] is not None:
        inv["items"] = [{"desc": "As per invoice", "hsn": None, "qty": 1, "rate": inv["taxable_value"],
                         "taxable": inv["taxable_value"], "gst_rate": inv_rate}]

    # party name
    inv["party_name"] = _guess_party_name(lines, inv, cg)
    if not inv["party_name"]:
        uncertain.append("party_name")
    return inv, sorted(set(uncertain)), found


def _guess_party_name(lines: list[str], inv: dict, client_gstin: str | None) -> str | None:
    g = inv.get("party_gstin")
    if g:
        p = q1("SELECT name FROM parties WHERE upper(gstin)=?", (g,))
        if p:
            return p["name"]
    if inv["doc_kind"] == "sales":
        for i, l in enumerate(lines):
            m = re.match(r"^(?:bill(?:ed)?\s*to|buyer|consignee|customer|sold\s*to)\b[^:]*[:\-]?\s*(.*)$", l, re.I)
            if m:
                cand = m.group(1).strip() or (lines[i + 1] if i + 1 < len(lines) else "")
                cand = re.sub(r"^m/s\.?\s*", "", cand, flags=re.I).strip()
                if cand and not GSTIN_RE.search(cand.upper()):
                    return cand[:80]
        return None
    for l in lines[:12]:
        m = re.match(r"^(?:from|seller|supplier|sold\s*by|vendor)\s*[:\-]\s*(.+)$", l, re.I)
        if m:
            return re.sub(r"^m/s\.?\s*", "", m.group(1), flags=re.I).strip()[:80]
    for l in lines[:8]:
        low = l.lower()
        if GSTIN_RE.search(l.upper()) or any(low.startswith(w) for w in TITLE_WORDS) or not re.search(r"[A-Za-z]{3}", l):
            continue
        if re.search(r"\b(date|invoice\s*no|bill\s*to|phone|mobile|email|address)\b", low):
            continue
        return re.sub(r"^m/s\.?\s*", "", l, flags=re.I).strip()[:80]
    return None


def _finalize(inv: dict, uncertain: list[str]) -> list[str]:
    """Python-side totals check (never trust AI)."""
    for k in ("taxable_value", "cgst", "sgst", "igst", "cess", "total"):
        if inv.get(k) is not None:
            inv[k] = r2(to_num(inv[k]))
    for k in ("cgst", "sgst", "igst", "cess"):
        inv[k] = inv.get(k) or 0.0
    tax = inv["cgst"] + inv["sgst"] + inv["igst"] + inv["cess"]
    if inv.get("taxable_value") is not None and inv.get("total") is not None:
        if abs(r2(inv["taxable_value"] + tax) - inv["total"]) > 1.0 and "total" not in uncertain:
            uncertain.append("total")
    if inv.get("party_gstin") and not validate_gstin(inv["party_gstin"]) and "party_gstin" not in uncertain:
        uncertain.append("party_gstin")
    if inv.get("invoice_date"):
        inv["invoice_date"] = parse_date(inv["invoice_date"]) or inv["invoice_date"]
    return sorted(set(uncertain))


# ---------------------------------------------------------------- AI helpers
AI_PROMPT = """Indian GST invoice se JSON nikaalo. Keys: party_name, party_gstin, invoice_no, invoice_date (YYYY-MM-DD),
place_of_supply (2 digit state code), items [{desc,hsn,qty,rate,taxable,gst_rate}], taxable_value, cgst, sgst, igst,
cess, total, buyer_gstin. Numbers plain (no commas). Sirf JSON. Jo na dikhe null rakho, guess mat karo."""


async def _ai_extract(text: str | None, images: list[tuple[bytes, str]] | None) -> tuple[dict | None, str | None]:
    from core import ai_router
    prompt = AI_PROMPT + ("\n\nINVOICE TEXT:\n" + text[:12000] if text else "")
    resp = await ai_router.ask("invoice_reader", prompt, json_mode=True, images=images)
    data = resp.data if isinstance(resp.data, dict) else ai_router.parse_json_loose(resp.text)
    return (data if isinstance(data, dict) else None), resp.model


def _apply_client_view(inv: dict, client_gstin: str | None) -> dict:
    cg = (client_gstin or "").upper()
    pg = (inv.get("party_gstin") or "").upper()
    bg = (inv.get("buyer_gstin") or "").upper()
    if cg and pg == cg:  # AI put client as party -> this is our own sales bill
        inv["doc_kind"] = "sales"
        inv["party_gstin"] = bg if bg and bg != cg else None
    elif cg and bg and bg != cg and not inv.get("doc_kind"):
        inv["doc_kind"] = "purchase"
    inv.setdefault("doc_kind", "purchase")
    return inv


# ---------------------------------------------------------------- tabular
FIELD_SYNONYMS = {
    "party_name": ["party", "party name", "supplier", "supplier name", "vendor", "name", "trade name",
                   "customer", "buyer", "seller", "name of supplier", "particulars"],
    "party_gstin": ["gstin", "party gstin", "supplier gstin", "gstin/uin", "gst no", "gstin of supplier", "gst number"],
    "invoice_no": ["invoice no", "invoice number", "inv no", "bill no", "invoice", "voucher no", "ref no", "invoice no."],
    "invoice_date": ["invoice date", "date", "bill date", "inv date", "voucher date"],
    "taxable_value": ["taxable value", "taxable", "taxable amount", "assessable value", "basic amount", "value"],
    "cgst": ["cgst", "cgst amount", "central tax"],
    "sgst": ["sgst", "sgst amount", "state tax", "sgst/utgst", "utgst"],
    "igst": ["igst", "igst amount", "integrated tax"],
    "cess": ["cess", "cess amount"],
    "total": ["total", "invoice value", "total amount", "invoice amount", "grand total", "amount", "net amount"],
    "gst_rate": ["rate", "gst rate", "gst %", "tax rate", "rate %", "gst"],
    "hsn": ["hsn", "hsn code", "hsn/sac", "sac"],
    "place_of_supply": ["place of supply", "pos"],
}


def _norm_h(h: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9%/ ]", " ", str(h or "").lower())).strip()


def map_headers(headers: list[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    norm = [_norm_h(h) for h in headers]
    for field, syns in FIELD_SYNONYMS.items():
        for i, h in enumerate(norm):
            if h in syns and i not in out.values():
                out.setdefault(field, i)
                break
    for field, syns in FIELD_SYNONYMS.items():  # loose contains pass
        if field in out:
            continue
        for i, h in enumerate(norm):
            if i in out.values() or not h:
                continue
            if any(s in h for s in syns if len(s) > 3):
                out[field] = i
                break
    return out


def read_table(path: str, mime: str = "") -> list[list[Any]]:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm") or "spreadsheet" in (mime or ""):
        import openpyxl
        wb = openpyxl.load_workbook(p, data_only=True, read_only=True)
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
        return [r for r in rows if any(c not in (None, "") for c in r)]
    raw = p.read_bytes().decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [r for r in csv.reader(io.StringIO(raw), dialect) if any(c.strip() for c in r)]


def _invoices_from_table(rows: list[list[Any]], client_gstin: str | None) -> list[dict]:
    hdr_idx, mapping = None, {}
    for i, r in enumerate(rows[:15]):
        m = map_headers(r)
        if len(m) >= 3 and ("invoice_no" in m or "total" in m or "taxable_value" in m):
            hdr_idx, mapping = i, m
            break
    invoices: list[dict] = []
    if hdr_idx is None:
        # key/value sheet (label in col A, value in col B)
        kv: dict[str, Any] = {}
        for r in rows:
            if len(r) >= 2 and r[0] not in (None, ""):
                m = map_headers([r[0]])
                if m:
                    kv.setdefault(next(iter(m)), r[1])
        if kv:
            invoices.append(_row_to_invoice(kv, client_gstin))
        return invoices
    for r in rows[hdr_idx + 1:]:
        rec = {f: (r[i] if i < len(r) else None) for f, i in mapping.items()}
        if not any(rec.get(k) not in (None, "") for k in ("invoice_no", "total", "taxable_value")):
            continue
        if str(rec.get("party_name") or "").strip().lower() in ("total", "grand total"):
            continue
        invoices.append(_row_to_invoice(rec, client_gstin))
    return invoices


def _row_to_invoice(rec: dict, client_gstin: str | None) -> dict:
    inv = {
        "party_name": (str(rec.get("party_name")).strip() if rec.get("party_name") else None),
        "party_gstin": (str(rec.get("party_gstin")).strip().upper() if rec.get("party_gstin") else None),
        "invoice_no": (str(rec.get("invoice_no")).strip() if rec.get("invoice_no") not in (None, "") else None),
        "invoice_date": parse_date(rec.get("invoice_date")),
        "place_of_supply": state_code(str(rec["place_of_supply"])) if rec.get("place_of_supply") else None,
        "taxable_value": to_num(rec.get("taxable_value")),
        "cgst": to_num(rec.get("cgst")) or 0.0, "sgst": to_num(rec.get("sgst")) or 0.0,
        "igst": to_num(rec.get("igst")) or 0.0, "cess": to_num(rec.get("cess")) or 0.0,
        "total": to_num(rec.get("total")), "buyer_gstin": client_gstin, "doc_kind": "purchase",
    }
    if isinstance(inv["invoice_no"], str) and re.fullmatch(r"\d+\.0", inv["invoice_no"]):
        inv["invoice_no"] = inv["invoice_no"][:-2]
    tax = inv["cgst"] + inv["sgst"] + inv["igst"] + inv["cess"]
    if inv["taxable_value"] is None and inv["total"] is not None:
        inv["taxable_value"] = r2(inv["total"] - tax)
    if inv["total"] is None and inv["taxable_value"] is not None:
        inv["total"] = r2(inv["taxable_value"] + tax)
    rate = to_num(rec.get("gst_rate"))
    if rate is None and inv["taxable_value"]:
        rate = (inv["cgst"] + inv["sgst"] + inv["igst"]) / inv["taxable_value"] * 100
    inv["items"] = [{"desc": "As per invoice", "hsn": (str(rec.get("hsn")) if rec.get("hsn") else None), "qty": 1,
                     "rate": inv["taxable_value"], "taxable": r2(inv["taxable_value"]),
                     "gst_rate": snap_rate(rate)}]
    return _apply_client_view(inv, client_gstin)


# ---------------------------------------------------------------- main entry
def _match_client_by_gstin(gstins: list[str]) -> dict | None:
    for g in gstins:
        c = q1("SELECT * FROM clients WHERE upper(gstin)=?", (g.upper(),))
        if c:
            return c
    return None


def pdf_text(path: str) -> str:
    import pdfplumber
    parts = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages[:10]:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def _pdf_images(path: str) -> list[tuple[bytes, str]]:
    import pdfplumber
    out = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages[:3]:
            img = page.to_image(resolution=150).original
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            out.append((buf.getvalue(), "image/png"))
    return out


async def extract(path: str, mime: str, ctx: Context | None = None) -> AgentResult:
    ctx = ctx or Context()
    res = AgentResult(agent="invoice_reader")
    p = Path(path)
    if not p.exists():
        return AgentResult(ok=False, text=f"File nahi mili: {p.name}", agent="invoice_reader")
    client = _client(ctx)
    cg = (client or {}).get("gstin")
    ext = p.suffix.lower()
    mime = (mime or "").lower()
    model = None
    gstins: list[str] = []
    try:
        if ext in (".xlsx", ".xlsm", ".csv") or "spreadsheet" in mime or mime in ("text/csv", "application/vnd.ms-excel"):
            rows = read_table(str(p), mime)
            invoices = _invoices_from_table(rows, cg)
            if not invoices:
                return AgentResult(ok=False, text="Sheet mein invoice columns (Invoice No/GSTIN/Taxable/Total) nahi mile.",
                                   agent="invoice_reader")
            uncertain: list[str] = []
            for inv in invoices:
                uncertain = sorted(set(uncertain) | set(_finalize(inv, [])))
                if inv.get("party_gstin"):
                    gstins.append(inv["party_gstin"])
            res.data = {"invoice": invoices[0], "invoices": invoices, "uncertain": uncertain, "gstins": gstins}
            res.text = f"{len(invoices)} invoice(s) sheet se padhe."
        elif ext == ".pdf" or mime == "application/pdf":
            text = pdf_text(str(p))
            if len(text.strip()) < 30:  # scanned PDF -> vision AI
                try:
                    data, model = await _ai_extract(None, _pdf_images(str(p)))
                except Exception as e:  # noqa: BLE001 (AIUnavailable / render failure)
                    return AgentResult(ok=False, agent="invoice_reader",
                                       text=f"Scanned PDF hai, text nahi mila aur AI vision available nahi ({type(e).__name__}). "
                                            "Text wali PDF/Excel bhejein ya AI key set karein.")
                if not data:
                    return AgentResult(ok=False, text="Scanned PDF padh nahi paaye.", agent="invoice_reader")
                inv = _norm_ai_invoice(data, cg)
                uncertain = _finalize(inv, [])
                gstins = [g for g in (inv.get("party_gstin"), inv.get("buyer_gstin")) if g]
            else:
                if not client:
                    found = GSTIN_RE.findall(text.upper())
                    c = _match_client_by_gstin(found)
                    if c:
                        client, cg = c, c.get("gstin")
                inv, uncertain, gstins = parse_invoice_text(text, cg)
                if uncertain:  # AI improves missing fields; regex result stays the base
                    try:
                        data, model = await _ai_extract(text, None)
                        if data:
                            ai = _norm_ai_invoice(data, cg)
                            for f in list(uncertain):
                                val = ai.get(f)
                                if val not in (None, "", 0, 0.0):
                                    inv[f] = val
                            if "total" in uncertain or "taxable_value" in uncertain:
                                for k in ("taxable_value", "cgst", "sgst", "igst", "cess", "total"):
                                    if ai.get(k) is not None:
                                        inv[k] = ai[k]
                            uncertain = []
                    except Exception:  # noqa: BLE001 - AI optional
                        model = None
                uncertain = _finalize(inv, uncertain)
            res.data = {"invoice": inv, "uncertain": uncertain, "gstins": gstins}
        elif mime.startswith("image/") or ext in (".jpg", ".jpeg", ".png", ".webp", ".heic"):
            img_mime = mime if mime.startswith("image/") else \
                {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                 ".heic": "image/heic"}[ext]
            try:
                data, model = await _ai_extract(None, [(p.read_bytes(), img_mime)])
            except Exception as e:  # noqa: BLE001 - AIUnavailable or provider failure
                return AgentResult(ok=False, agent="invoice_reader", data={"error": type(e).__name__},
                                   text="📷 Photo padhne ke liye AI vision chahiye, abhi available nahi. "
                                        "PDF/Excel bhejein ya Settings mein Gemini key / Ollama llava set karein.")
            if not data:
                return AgentResult(ok=False, text="Photo se invoice nahi padh paaye — saaf photo ya PDF bhejein.",
                                   agent="invoice_reader")
            inv = _norm_ai_invoice(data, cg)
            uncertain = _finalize(inv, [])
            gstins = [g for g in (inv.get("party_gstin"), inv.get("buyer_gstin")) if g]
            res.data = {"invoice": inv, "uncertain": uncertain, "gstins": gstins}
        else:
            return AgentResult(ok=False, text=f"File type samajh nahi aaya ({ext or mime}). PDF/photo/Excel bhejein.",
                               agent="invoice_reader")
    except Exception as e:  # noqa: BLE001
        return AgentResult(ok=False, text=f"Invoice padhne mein error: {e}", agent="invoice_reader")

    if client is None and gstins:
        c = _match_client_by_gstin(gstins)
        if c:
            client = c
    if client:
        res.data["client_id"] = client["id"]
    res.model = model
    inv = res.data["invoice"]
    if not res.text:
        res.text = (f"Bill padha: {inv.get('party_name') or '?'} | Inv {inv.get('invoice_no') or '?'} | "
                    f"{inv.get('invoice_date') or '?'} | Total ₹{inv.get('total') or '?'}")
        if res.data["uncertain"]:
            res.text += f" (doubt: {', '.join(res.data['uncertain'])})"
    return res


def _norm_ai_invoice(data: dict, client_gstin: str | None) -> dict:
    inv = {k: data.get(k) for k in ("party_name", "party_gstin", "invoice_no", "invoice_date", "place_of_supply",
                                    "taxable_value", "cgst", "sgst", "igst", "cess", "total", "buyer_gstin")}
    for k in ("party_gstin", "buyer_gstin"):
        if inv.get(k):
            inv[k] = re.sub(r"\s", "", str(inv[k])).upper()
    for k in ("taxable_value", "cgst", "sgst", "igst", "cess", "total"):
        inv[k] = to_num(inv[k]) if inv.get(k) is not None else (0.0 if k in ("cgst", "sgst", "igst", "cess") else None)
    inv["invoice_date"] = parse_date(inv.get("invoice_date"))
    if inv.get("place_of_supply"):
        inv["place_of_supply"] = state_code(str(inv["place_of_supply"]))
    items = []
    for it in data.get("items") or []:
        if isinstance(it, dict):
            items.append({"desc": it.get("desc"), "hsn": str(it.get("hsn")) if it.get("hsn") else None,
                          "qty": to_num(it.get("qty")) or 1, "rate": to_num(it.get("rate")),
                          "taxable": r2(to_num(it.get("taxable"))), "gst_rate": snap_rate(to_num(it.get("gst_rate")))})
    if not items and inv.get("taxable_value"):
        rate = snap_rate((inv["cgst"] + inv["sgst"] + inv["igst"]) / inv["taxable_value"] * 100)
        items = [{"desc": "As per invoice", "hsn": None, "qty": 1, "rate": inv["taxable_value"],
                  "taxable": r2(inv["taxable_value"]), "gst_rate": rate}]
    inv["items"] = items
    inv["doc_kind"] = None
    return _apply_client_view(inv, client_gstin)
