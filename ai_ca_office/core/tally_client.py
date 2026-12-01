"""Tally Prime connector (XML over HTTP, default port 9000) + DemoTally (in-memory, no Tally needed).

    t = get_tally()                       # DemoTally when tally.enabled is false
    await t.ledgers("ABC Pvt Ltd")        # [{name, parent, closing}]  closing: Dr positive, Cr negative
    await t.post_voucher(voucher, company)  # {ok, created, errors, voucher_no, guid, message}

Voucher dict = normalized VOUCHER SHAPE from agents/base.py.
Only core.approval.approve may call post_voucher / delete_voucher (hard rule 1).
"""
from __future__ import annotations

import copy
import difflib
import json
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

import httpx

from core.config import cfg, load_config


class TallyError(Exception):
    """Tally not reachable / bad response."""


# ============================================================================ helpers

def _f(x: Any) -> float:
    try:
        return round(float(x or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def to_tally_date(d: Any) -> str:
    """ISO / dd-mm-yyyy / dd/mm/yyyy / date -> YYYYMMDD."""
    if isinstance(d, (date, datetime)):
        return d.strftime("%Y%m%d")
    s = str(d or "").strip()
    if re.fullmatch(r"\d{8}", s):
        return s
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(s[:11] if "b" in fmt else s[:10], fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise TallyError(f"bad date: {d!r}")


def _iso_from_tally(s: str) -> str:
    s = (s or "").strip()
    for fmt in ("%Y%m%d", "%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def _amt(s: str | None) -> float:
    """Tally amount text ('-1,180.00', '1180.00 Dr') -> float (Tally sign)."""
    if not s:
        return 0.0
    t = s.strip().replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if not m:
        return 0.0
    v = float(m.group(0))
    if t.endswith("Dr") and v > 0:
        v = -v
    return round(v, 2)


def _clean_xml(text: str) -> str:
    """Tally responses can contain illegal control-char references (&#4;) -> strip them."""
    def _ok_ref(m: re.Match) -> str:
        val = m.group(1)
        n = int(val[1:], 16) if val[:1] in "xX" else int(val)
        return m.group(0) if n in (9, 10, 13) or n >= 32 else ""
    text = re.sub(r"&#([xX][0-9a-fA-F]+|\d+);", _ok_ref, text or "")
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)


def _parse(text: str) -> ET.Element:
    try:
        return ET.fromstring(_clean_xml(text).strip().encode("utf-8"))
    except ET.ParseError as e:
        raise TallyError(f"Tally ka response samajh nahi aaya: {e}") from e


def _child_text(el: ET.Element, *tags: str) -> str:
    for t in tags:
        c = el.find(t)
        if c is not None and c.text:
            return c.text.strip()
    return ""


def _x(s: Any) -> str:
    return escape(str(s if s is not None else ""))


def _voucher_lines(voucher: dict) -> list[tuple[str, float]]:
    """-> [(ledger, net)] where net > 0 is Dr, < 0 is Cr."""
    out = []
    for ln in voucher.get("lines") or []:
        net = round(_f(ln.get("dr")) - _f(ln.get("cr")), 2)
        if ln.get("ledger") and net != 0:
            out.append((str(ln["ledger"]), net))
    return out


# ============================================================================ XML builders

def build_voucher_xml(voucher: dict, company: str, guid: str | None = None, action: str = "Create") -> str:
    """Tally Prime import XML for one voucher (accounting voucher view).

    Dr lines: ISDEEMEDPOSITIVE Yes, AMOUNT negative. Cr lines: ISDEEMEDPOSITIVE No, AMOUNT positive.
    `guid` (optional) is sent as REMOTEID so the voucher can later be deleted by GUID.
    """
    vtype = str(voucher.get("voucher_type") or "Journal")
    dt = to_tally_date(voucher.get("date") or date.today().isoformat())
    party = voucher.get("party") or ""
    ref = voucher.get("voucher_no") or ""
    vch_no = voucher.get("tally_voucher_no") or (ref if vtype == "Sales" else "")
    attrs = f'VCHTYPE={quoteattr(vtype)} ACTION={quoteattr(action)}'
    if guid:
        attrs = f"REMOTEID={quoteattr(guid)} " + attrs
    parts = [
        "<ENVELOPE>",
        "<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>",
        "<BODY><IMPORTDATA>",
        "<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>",
        f"<STATICVARIABLES><SVCURRENTCOMPANY>{_x(company)}</SVCURRENTCOMPANY></STATICVARIABLES>",
        "</REQUESTDESC>",
        "<REQUESTDATA>",
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">',
        f"<VOUCHER {attrs}>",
        f"<DATE>{dt}</DATE>",
        f"<EFFECTIVEDATE>{dt}</EFFECTIVEDATE>",
        f"<VOUCHERTYPENAME>{_x(vtype)}</VOUCHERTYPENAME>",
    ]
    if vch_no:
        parts.append(f"<VOUCHERNUMBER>{_x(vch_no)}</VOUCHERNUMBER>")
    if ref:
        parts.append(f"<REFERENCE>{_x(ref)}</REFERENCE>")
        parts.append(f"<REFERENCEDATE>{dt}</REFERENCEDATE>")
    if party:
        parts.append(f"<PARTYLEDGERNAME>{_x(party)}</PARTYLEDGERNAME>")
    if voucher.get("gstin"):
        parts.append(f"<PARTYGSTIN>{_x(voucher['gstin'])}</PARTYGSTIN>")
    parts.append(f"<NARRATION>{_x(voucher.get('narration') or '')}</NARRATION>")
    parts.append("<PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>")
    parts.append("<ISINVOICE>No</ISINVOICE>")
    for ledger, net in _voucher_lines(voucher):
        is_dr = net > 0
        amount = -abs(net) if is_dr else abs(net)
        parts.append("<ALLLEDGERENTRIES.LIST>")
        parts.append(f"<LEDGERNAME>{_x(ledger)}</LEDGERNAME>")
        parts.append(f"<ISDEEMEDPOSITIVE>{'Yes' if is_dr else 'No'}</ISDEEMEDPOSITIVE>")
        parts.append(f"<ISPARTYLEDGER>{'Yes' if party and ledger == party else 'No'}</ISPARTYLEDGER>")
        parts.append(f"<AMOUNT>{amount:.2f}</AMOUNT>")
        if party and ledger == party and ref and vtype in ("Purchase", "Sales"):
            parts.append("<BILLALLOCATIONS.LIST>")
            parts.append(f"<NAME>{_x(ref)}</NAME><BILLTYPE>New Ref</BILLTYPE><AMOUNT>{amount:.2f}</AMOUNT>")
            parts.append("</BILLALLOCATIONS.LIST>")
        parts.append("</ALLLEDGERENTRIES.LIST>")
    parts += ["</VOUCHER>", "</TALLYMESSAGE>", "</REQUESTDATA>", "</IMPORTDATA></BODY>", "</ENVELOPE>"]
    return "\n".join(parts)


def build_delete_xml(company: str, voucher_type: str, date_: str, guid: str | None = None,
                     voucher_no: str | None = None) -> str:
    """Delete by GUID (preferred) or by date + voucher number."""
    tag, val = ("GUID", guid) if guid else ("Voucher Number", voucher_no or "")
    dt = to_tally_date(date_)
    return (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>"
        "<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
        f"<STATICVARIABLES><SVCURRENTCOMPANY>{_x(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f"<VOUCHER DATE={quoteattr(dt)} TAGNAME={quoteattr(tag)} TAGVALUE={quoteattr(str(val))} "
        f"VCHTYPE={quoteattr(voucher_type)} ACTION=\"Delete\">"
        f"<DATE>{dt}</DATE><VOUCHERTYPENAME>{_x(voucher_type)}</VOUCHERTYPENAME>"
        "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )


def build_collection_xml(coll_id: str, obj_type: str, fetch: str, company: str | None = None,
                         static: dict[str, str] | None = None, filters: str | None = None,
                         formulae: dict[str, str] | None = None) -> str:
    """Export request with inline TDL collection."""
    sv = "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
    if company:
        sv += f"<SVCURRENTCOMPANY>{_x(company)}</SVCURRENTCOMPANY>"
    for k, v in (static or {}).items():
        sv += f"<{k}>{_x(v)}</{k}>"
    coll = f'<COLLECTION NAME={quoteattr(coll_id)} ISMODIFY="No"><TYPE>{_x(obj_type)}</TYPE><FETCH>{_x(fetch)}</FETCH>'
    if filters:
        coll += f"<FILTERS>{_x(filters)}</FILTERS>"
    coll += "</COLLECTION>"
    for name, formula in (formulae or {}).items():
        coll += f'<SYSTEM TYPE="Formulae" NAME={quoteattr(name)}>{_x(formula)}</SYSTEM>'
    return (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
        f"<ID>{_x(coll_id)}</ID></HEADER><BODY><DESC><STATICVARIABLES>{sv}</STATICVARIABLES>"
        f"<TDL><TDLMESSAGE>{coll}</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
    )


# ============================================================================ response parsers

def parse_import_response(text: str) -> dict:
    """-> {ok, created, altered, deleted, errors, last_vch_id, message}"""
    root = _parse(text)

    def num(tag: str) -> int:
        el = next(iter(root.iter(tag)), None)
        try:
            return int((el.text or "0").strip()) if el is not None else 0
        except ValueError:
            return 0

    created, altered, deleted, errors = num("CREATED"), num("ALTERED"), num("DELETED"), num("ERRORS")
    exceptions = num("EXCEPTIONS")
    last = next(iter(root.iter("LASTVCHID")), None)
    line_errors = [e.text.strip() for e in root.iter("LINEERROR") if e.text and e.text.strip()]
    ok = errors == 0 and exceptions == 0 and not line_errors and (created + altered + deleted) > 0
    if line_errors:
        msg = "; ".join(line_errors)
    elif ok:
        msg = f"created={created} altered={altered} deleted={deleted}"
    else:
        msg = f"Tally ne entry accept nahi ki (errors={errors}, exceptions={exceptions})"
    return {"ok": ok, "created": created, "altered": altered, "deleted": deleted, "errors": errors + exceptions,
            "last_vch_id": (last.text or "").strip() if last is not None and last.text else None, "message": msg}


def parse_ledgers(text: str) -> list[dict]:
    """Collection export of Ledger -> [{name, parent, closing}] with closing Dr positive / Cr negative."""
    root = _parse(text)
    out = []
    for el in root.iter("LEDGER"):
        name = el.get("NAME") or _child_text(el, "NAME", "NAME.LIST/NAME")
        if not name:
            continue
        closing = -_amt(_child_text(el, "CLOSINGBALANCE"))   # Tally: Dr negative -> flip
        out.append({"name": name, "parent": _child_text(el, "PARENT"), "closing": round(closing + 0.0, 2)})
    return out


def parse_companies(text: str) -> list[str]:
    root = _parse(text)
    out = []
    for el in root.iter("COMPANY"):
        n = el.get("NAME") or _child_text(el, "NAME")
        if n and n not in out:
            out.append(n)
    return out


def parse_vouchers(text: str, ledger: str | None = None) -> list[dict]:
    """Voucher collection export -> [{date, voucher_type, voucher_no, guid, narration, party, ledger, dr, cr, lines}]."""
    root = _parse(text)
    out = []
    for v in root.iter("VOUCHER"):
        lines = []
        for le in list(v.iter("ALLLEDGERENTRIES.LIST")) + list(v.iter("LEDGERENTRIES.LIST")):
            name = _child_text(le, "LEDGERNAME")
            amt = _amt(_child_text(le, "AMOUNT"))
            if name:
                lines.append({"ledger": name, "dr": round(-amt, 2) if amt < 0 else 0.0,
                              "cr": round(amt, 2) if amt > 0 else 0.0})
        rec = {
            "date": _iso_from_tally(_child_text(v, "DATE")),
            "voucher_type": _child_text(v, "VOUCHERTYPENAME") or v.get("VCHTYPE", ""),
            "voucher_no": _child_text(v, "VOUCHERNUMBER"),
            "guid": _child_text(v, "GUID"),
            "narration": _child_text(v, "NARRATION"),
            "party": _child_text(v, "PARTYLEDGERNAME"),
            "lines": lines,
        }
        if ledger:
            mine = [ln for ln in lines if ln["ledger"].lower() == ledger.lower()]
            if not mine:
                continue
            rec["ledger"] = ledger
            rec["dr"] = round(sum(ln["dr"] for ln in mine), 2)
            rec["cr"] = round(sum(ln["cr"] for ln in mine), 2)
        out.append(rec)
    return out


# ============================================================================ fuzzy ledger match

_STOP = {"a", "c", "ac", "account", "accounts", "m", "s", "ms", "the", "and", "co", "a/c"}
_SYN = {"limited": "ltd", "private": "pvt", "enterprise": "enterprises", "bk": "bank", "exp": "expenses",
        "expense": "expenses", "purchases": "purchase", "sale": "sales"}


def _norm(s: str) -> list[str]:
    s = str(s or "").lower().replace("&", " and ")
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"\1", s)
    toks = re.sub(r"[^a-z0-9.]+", " ", s).split()
    toks = [t.strip(".") for t in toks]
    return [_SYN.get(t, t) for t in toks if t and t not in _STOP]


def _tok_ratio(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit():
        return 0.0                         # "18" must not fuzzy-match "28"
    r = difflib.SequenceMatcher(None, a, b).ratio()
    return r if r >= 0.8 else 0.0


def _score(q: list[str], l: list[str]) -> float:
    if not q or not l:
        return 0.0
    if q == l:
        return 1.0
    full = difflib.SequenceMatcher(None, " ".join(q), " ".join(l)).ratio()
    used: set[int] = set()
    total = 0.0
    for t in q:
        best, bi = 0.0, -1
        for i, u in enumerate(l):
            if i in used:
                continue
            r = _tok_ratio(t, u)
            if r > best:
                best, bi = r, i
        if bi >= 0:
            used.add(bi)
        total += best
    cov_q = total / len(q)
    cov_l = total / len(l)
    tok = 0.7 * cov_q + 0.3 * cov_l if cov_q > 0 else 0.0
    if sorted(q) == sorted(l):
        tok = 0.98
    return max(full, tok)


def match_ledger(name: str, ledgers: list[str]) -> tuple[str | None, float]:
    """Best matching ledger name and score 0..1. Ambiguous matches (e.g. "bank" vs HDFC Bank / ICICI Bank)
    are penalised so they fall below the threshold and the user is asked."""
    names = [l["name"] if isinstance(l, dict) else str(l) for l in (ledgers or [])]
    if not name or not names:
        return None, 0.0
    for n in names:
        if n == name:
            return n, 1.0
    for n in names:
        if n.strip().lower() == str(name).strip().lower():
            return n, 1.0
    q = _norm(name)
    scored = sorted(((_score(q, _norm(n)), n) for n in names), key=lambda x: -x[0])
    best_s, best_n = scored[0]
    if best_s < 1.0 and len(scored) > 1 and scored[1][0] >= best_s - 0.06 and scored[1][0] > 0.5:
        best_s *= 0.85
    return best_n, round(min(best_s, 1.0), 3)


# ============================================================================ real client

class TallyClient:
    """Async client for Tally Prime XML server (F1 > Settings > Connectivity: Client/Server, port 9000)."""

    def __init__(self, url: str | None = None, timeout: float = 30, transport: httpx.AsyncBaseTransport | None = None):
        self.url = (url or cfg("tally.url", "http://localhost:9000")).rstrip("/")
        self.timeout = timeout
        self.transport = transport       # tests: httpx.MockTransport
        self.demo = False

    async def _send(self, xml: str) -> str:
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as c:
                r = await c.post(self.url, content=xml.encode("utf-8"),
                                 headers={"Content-Type": "text/xml; charset=utf-8"})
                r.raise_for_status()
                return r.text
        except httpx.HTTPError as e:
            raise TallyError(f"Tally se connect nahi hua ({self.url}): {e}") from e

    async def ping(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5, connect=2), transport=self.transport) as c:
                r = await c.get(self.url)
                return r.status_code < 500
        except httpx.HTTPError:
            return False

    async def companies(self) -> list[str]:
        xml = build_collection_xml("AICACompanies", "Company", "Name")
        return parse_companies(await self._send(xml))

    async def active_company(self, company: str | None = None) -> str | None:
        """If `company` is given: returns it when loaded in Tally, else the first loaded company. None if none."""
        comps = await self.companies()
        if company and company in comps:
            return company
        return comps[0] if comps else None

    # -- ledgers + cache
    def _cache_get(self, company: str) -> list[dict] | None:
        try:
            from core.db import q1
            row = q1("SELECT payload, fetched_at FROM ledger_cache WHERE company=?", (company,))
        except Exception:
            return None
        if not row or not row.get("fetched_at"):
            return None
        try:
            age = datetime.now() - datetime.fromisoformat(row["fetched_at"])
        except ValueError:
            return None
        if age > timedelta(minutes=float(cfg("app.ledger_cache_minutes", 15) or 15)):
            return None
        try:
            return json.loads(row["payload"])
        except ValueError:
            return None

    def _cache_put(self, company: str, ledgers: list[dict]) -> None:
        try:
            from core.db import execute, now_iso, q1
            cl = q1("SELECT id FROM clients WHERE tally_company=?", (company,))
            execute("INSERT INTO ledger_cache(client_id, company, payload, fetched_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(company) DO UPDATE SET payload=excluded.payload, fetched_at=excluded.fetched_at, "
                    "client_id=excluded.client_id",
                    (cl["id"] if cl else None, company, json.dumps(ledgers, ensure_ascii=False), now_iso()))
        except Exception:
            pass

    def invalidate_cache(self, company: str | None = None) -> None:
        try:
            from core.db import execute
            if company:
                execute("DELETE FROM ledger_cache WHERE company=?", (company,))
            else:
                execute("DELETE FROM ledger_cache")
        except Exception:
            pass

    async def _fetch_ledgers(self, company: str) -> list[dict]:
        xml = build_collection_xml("AICALedgers", "Ledger", "Name, Parent, ClosingBalance", company)
        return parse_ledgers(await self._send(xml))

    async def ledgers(self, company: str, refresh: bool = False) -> list[dict]:
        if not refresh:
            cached = self._cache_get(company)
            if cached is not None:
                return cached
        data = await self._fetch_ledgers(company)
        self._cache_put(company, data)
        return data

    # -- vouchers
    async def _lookup_voucher(self, company: str, master_id: str) -> dict | None:
        xml = build_collection_xml(
            "AICAVchById", "Voucher", "Date, VoucherTypeName, VoucherNumber, GUID, MasterID", company,
            filters="AICAVchIdFilter", formulae={"AICAVchIdFilter": f"$MasterID = {int(master_id)}"})
        vs = parse_vouchers(await self._send(xml))
        return vs[0] if vs else None

    async def post_voucher(self, voucher: dict, company: str) -> dict:
        guid = voucher.get("guid") or str(uuid.uuid4())
        xml = build_voucher_xml(voucher, company, guid=guid)
        try:
            res = parse_import_response(await self._send(xml))
        except TallyError as e:
            return {"ok": False, "created": 0, "errors": 1, "voucher_no": None, "guid": None, "message": str(e)}
        voucher_no = voucher.get("tally_voucher_no") or None
        real_guid = guid
        if res["ok"] and res.get("last_vch_id"):
            try:
                info = await self._lookup_voucher(company, res["last_vch_id"])
                if info:
                    voucher_no = info.get("voucher_no") or voucher_no
                    real_guid = info.get("guid") or real_guid
            except (TallyError, ValueError):
                pass
        if res["ok"]:
            self.invalidate_cache(company)
        return {"ok": res["ok"], "created": res["created"], "errors": res["errors"],
                "voucher_no": voucher_no or res.get("last_vch_id") or voucher.get("voucher_no"),
                "guid": real_guid if res["ok"] else None, "message": res["message"],
                "last_vch_id": res.get("last_vch_id")}

    async def delete_voucher(self, guid: str, company: str, voucher_type: str, date: str,
                             voucher_no: str | None = None) -> dict:
        xml = build_delete_xml(company, voucher_type, date, guid=guid or None, voucher_no=voucher_no)
        try:
            res = parse_import_response(await self._send(xml))
        except TallyError as e:
            return {"ok": False, "message": str(e)}
        ok = res["errors"] == 0 and (res["deleted"] > 0 or res["altered"] > 0)
        if ok:
            self.invalidate_cache(company)
        return {"ok": ok, "message": res["message"] if ok or res["errors"] else "Voucher Tally mein nahi mila"}

    async def ledger_vouchers(self, company: str, ledger: str, from_date: str, to_date: str) -> list[dict]:
        xml = build_collection_xml(
            "AICAVouchers", "Voucher",
            "Date, VoucherTypeName, VoucherNumber, GUID, Narration, PartyLedgerName, AllLedgerEntries", company,
            static={"SVFROMDATE": to_tally_date(from_date), "SVTODATE": to_tally_date(to_date)})
        f, t = _iso_from_tally(to_tally_date(from_date)), _iso_from_tally(to_tally_date(to_date))
        return [v for v in parse_vouchers(await self._send(xml), ledger) if f <= v["date"] <= t]


# ============================================================================ demo

def _seed_ledgers() -> list[dict]:
    L: list[dict] = []

    def add(name: str, parent: str, closing: float = 0.0) -> None:
        L.append({"name": name, "parent": parent, "closing": float(closing)})

    add("Cash", "Cash-in-Hand", 48250)
    add("HDFC Bank", "Bank Accounts", 345600.75)
    add("ICICI Bank", "Bank Accounts", 128900)
    add("Capital Account", "Capital Account", -500000)
    for r in (5, 12, 18, 28):
        add(f"Purchase @{r}%", "Purchase Accounts", {5: 85000, 12: 42000, 18: 310500, 28: 18000}[r])
        add(f"Sales @{r}%", "Sales Accounts", -{5: 60000, 12: 35000, 18: 525000, 28: 12000}[r])
    for half in ("2.5", "6", "9", "14"):
        for kind in ("CGST", "SGST"):
            add(f"Input {kind} @{half}%", "Duties & Taxes")
            add(f"Output {kind} @{half}%", "Duties & Taxes")
    for r in (5, 12, 18, 28):
        add(f"Input IGST @{r}%", "Duties & Taxes")
        add(f"Output IGST @{r}%", "Duties & Taxes")
    add("TDS Payable 194C", "Duties & Taxes", -3200)
    add("TDS Payable 194J", "Duties & Taxes", -4500)
    add("TDS Payable 194I", "Duties & Taxes", -2400)
    add("Rent", "Indirect Expenses", 120000)
    add("Office Expenses", "Indirect Expenses", 18450)
    add("Salary", "Indirect Expenses", 240000)
    add("Electricity Expenses", "Indirect Expenses", 14800)
    add("Telephone & Internet", "Indirect Expenses", 6200)
    add("Professional Fees", "Indirect Expenses", 45000)
    add("Bank Charges", "Indirect Expenses", 1180)
    add("Printing & Stationery", "Indirect Expenses", 3900)
    add("Freight Inward", "Direct Expenses", 22000)
    add("Round Off", "Indirect Expenses", 0)
    add("ABC Traders", "Sundry Creditors", -118000)
    add("Shree Ram Steels", "Sundry Creditors", -236000)
    add("Gupta Stationers", "Sundry Creditors", -8260)
    add("Sharma Transport Co", "Sundry Creditors", -15000)
    add("Mehta & Associates", "Sundry Creditors", 0)
    add("XYZ Enterprises", "Sundry Debtors", 177000)
    add("Kumar Industries", "Sundry Debtors", 94400)
    add("Patel Retail Pvt Ltd", "Sundry Debtors", 35400)
    return L


class DemoTally(TallyClient):
    """In-memory fake Tally. Same API. Validates ledgers + Dr == Cr like real Tally would."""

    DEFAULT_COMPANY = "Demo Company"

    def __init__(self) -> None:
        super().__init__(url="demo://tally")
        self.demo = True
        self._ledgers: dict[str, list[dict]] = {}
        self.posted: dict[str, dict] = {}        # guid -> {company, voucher, voucher_no, date}
        self._counters: dict[tuple[str, str], int] = {}
        self._last_company: str | None = None

    def _book(self, company: str) -> list[dict]:
        key = company or self.DEFAULT_COMPANY
        if key not in self._ledgers:
            self._ledgers[key] = _seed_ledgers()
        return self._ledgers[key]

    async def ping(self) -> bool:
        return True

    async def companies(self) -> list[str]:
        out = [self.DEFAULT_COMPANY]
        try:
            from core.db import q
            for r in q("SELECT DISTINCT tally_company FROM clients WHERE tally_company IS NOT NULL AND tally_company<>''"):
                if r["tally_company"] not in out:
                    out.append(r["tally_company"])
        except Exception:
            pass
        return out

    async def active_company(self, company: str | None = None) -> str | None:
        if company:
            self._last_company = company
            return company
        return self._last_company or self.DEFAULT_COMPANY

    async def ledgers(self, company: str, refresh: bool = False) -> list[dict]:
        self._last_company = company or self._last_company
        return copy.deepcopy(self._book(company))

    def add_ledger(self, company: str, name: str, parent: str, closing: float = 0.0) -> None:
        """Demo helper (tests / setup)."""
        book = self._book(company)
        if not any(l["name"] == name for l in book):
            book.append({"name": name, "parent": parent, "closing": float(closing)})

    def _find(self, company: str, name: str) -> dict | None:
        for l in self._book(company):
            if l["name"] == name:
                return l
        return None

    async def post_voucher(self, voucher: dict, company: str) -> dict:
        def fail(msg: str) -> dict:
            return {"ok": False, "created": 0, "errors": 1, "voucher_no": None, "guid": None, "message": msg}

        lines = _voucher_lines(voucher)
        if len(lines) < 2:
            return fail("Voucher mein kam se kam 2 ledger lines chahiye")
        missing = [l for l, _ in lines if self._find(company, l) is None]
        if missing:
            return fail("Ledger '" + "', '".join(missing) + "' does not exist!")
        dr = round(sum(n for _, n in lines if n > 0), 2)
        cr = round(-sum(n for _, n in lines if n < 0), 2)
        if abs(dr - cr) > 0.01:
            return fail(f"Voucher totals do not match! Dr {dr:.2f} / Cr {cr:.2f}")
        try:
            dt = _iso_from_tally(to_tally_date(voucher.get("date") or date.today().isoformat()))
        except TallyError as e:
            return fail(str(e))
        vtype = str(voucher.get("voucher_type") or "Journal")
        key = (company, vtype)
        self._counters[key] = self._counters.get(key, 0) + 1
        vno = str(voucher.get("tally_voucher_no") or self._counters[key])
        guid = str(uuid.uuid4())
        for name, net in lines:
            self._find(company, name)["closing"] = round(self._find(company, name)["closing"] + net, 2)
        self.posted[guid] = {"company": company, "voucher": copy.deepcopy(voucher), "voucher_no": vno,
                             "date": dt, "voucher_type": vtype}
        self._last_company = company
        return {"ok": True, "created": 1, "errors": 0, "voucher_no": vno, "guid": guid,
                "message": f"Demo Tally: {vtype} voucher #{vno} created"}

    async def delete_voucher(self, guid: str, company: str, voucher_type: str, date: str,
                             voucher_no: str | None = None) -> dict:
        rec = self.posted.get(guid)
        if rec is None and voucher_no:
            for g, r in self.posted.items():
                if r["company"] == company and r["voucher_no"] == str(voucher_no) and r["voucher_type"] == voucher_type:
                    guid, rec = g, r
                    break
        if rec is None or rec["company"] != company:
            return {"ok": False, "message": "Voucher Tally mein nahi mila"}
        for name, net in _voucher_lines(rec["voucher"]):
            led = self._find(company, name)
            if led:
                led["closing"] = round(led["closing"] - net, 2)
        del self.posted[guid]
        return {"ok": True, "message": f"Demo Tally: voucher #{rec['voucher_no']} deleted"}

    async def ledger_vouchers(self, company: str, ledger: str, from_date: str, to_date: str) -> list[dict]:
        f = _iso_from_tally(to_tally_date(from_date))
        t = _iso_from_tally(to_tally_date(to_date))
        out = []
        for guid, r in self.posted.items():
            if r["company"] != company or not (f <= r["date"] <= t):
                continue
            v = r["voucher"]
            mine = [(n, net) for n, net in _voucher_lines(v) if n.lower() == ledger.lower()]
            if not mine:
                continue
            out.append({
                "date": r["date"], "voucher_type": r["voucher_type"], "voucher_no": r["voucher_no"], "guid": guid,
                "narration": v.get("narration") or "", "party": v.get("party") or "", "ledger": ledger,
                "dr": round(sum(n for _, n in mine if n > 0), 2), "cr": round(-sum(n for _, n in mine if n < 0), 2),
                "lines": [{"ledger": n, "dr": net if net > 0 else 0.0, "cr": -net if net < 0 else 0.0}
                          for n, net in _voucher_lines(v)],
            })
        out.sort(key=lambda x: x["date"])
        return out


# ============================================================================ factory

_instance: tuple[int, bool, str, TallyClient] | None = None


def get_tally() -> TallyClient:
    """Shared instance. DemoTally when tally.enabled is false. Re-created when config object changes."""
    global _instance
    conf = load_config()
    enabled = bool(cfg("tally.enabled", True))
    url = cfg("tally.url", "http://localhost:9000")
    if _instance and _instance[0] == id(conf) and _instance[1] == enabled and _instance[2] == url:
        return _instance[3]
    client: TallyClient = TallyClient(url) if enabled else DemoTally()
    _instance = (id(conf), enabled, url, client)
    return client
