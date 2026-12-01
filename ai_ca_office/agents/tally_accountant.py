"""Tally Accountant (maker) — invoice / Hinglish command -> normalized voucher (agents/base.py VOUCHER SHAPE).

Rule-based first (works with ZERO AI): purchase/sales from invoice, common Hinglish commands
("HDFC se rent 12000", "cash se ABC Traders ko 5000 payment", "XYZ se 25000 receipt HDFC mein",
"cash 10000 HDFC mein jama"). AI (skills/*.md as system prompt) only for anything else.
Ledger below `app.ledger_match_threshold` -> needs_input (never Suspense).
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from agents.base import AgentResult, Context, r2
from core.config import BASE_DIR, cfg
from core.db import execute, now_iso, q, q1

SKILLS_DIR = BASE_DIR / "skills"
BANK_WORDS = {"hdfc", "sbi", "icici", "axis", "kotak", "pnb", "bob", "yes", "idfc", "indusind", "canara", "union",
              "boi", "federal", "rbl", "au", "bandhan", "idbi", "bank", "baroda", "uco", "central"}
CASH_WORDS = {"cash", "nakad", "nagad", "naqad"}
MONEY_PARENTS = ("bank accounts", "cash-in-hand", "bank od a/c", "bank occ a/c", "cash in hand")
FILLER = {"aaj", "aj", "today", "kal", "ki", "ka", "ke", "kiya", "kiye", "kar", "karo", "kardo", "kr", "do", "diya",
          "diye", "di", "hai", "hain", "tha", "rs", "rs.", "inr", "rupees", "rupaye", "rupay", "rupee", "entry",
          "daalo", "dalo", "dal", "bana", "banao", "banado", "ek", "ki.", "/-", "₹", "please", "pls", "the", "a",
          "of", "for", "liye", "wala", "wali", "naam", "by", "via", "through", "dwara", "paisa", "paise",
          "amount", "voucher", "transfer", "kiya.", "gaya", "gayi", "hua", "hui", "account", "a/c", "ac"}
PAY_WORDS = {"payment", "paid", "pay", "bheja", "bheje", "bhejo", "chukaya", "diya", "diye", "bhugtan", "kharcha",
             "kharch", "expense"}
RECEIPT_WORDS = {"receipt", "received", "recd", "mila", "mile", "mili", "aaya", "aaye", "aayi", "aya", "prapt",
                 "collection", "receive", "vasool", "wasool"}
DEPOSIT_WORDS = {"jama", "deposit", "deposited", "dala"}
WITHDRAW_WORDS = {"nikala", "nikale", "nikali", "withdraw", "withdrawal", "withdrawn", "nikasi", "nikalo"}
MARKERS = {"se": "se", "from": "se", "ko": "ko", "to": "ko", "mein": "mein", "me": "mein", "main": "mein",
           "mai": "mein", "mei": "mein", "in": "mein", "into": "mein"}


# ---------------------------------------------------------------- small helpers
def _fmt_rate(x: float) -> str:
    x = float(x)
    return str(int(x)) if x == int(x) else ("%g" % x)


def _client(ctx: Context) -> dict | None:
    if not ctx.client_id:
        return None
    return q1("SELECT * FROM clients WHERE id=?", (ctx.client_id,))


def client_state_code(client: dict | None) -> str | None:
    from agents.invoice_reader import state_code
    if not client:
        return None
    if client.get("gstin") and re.match(r"^\d{2}", client["gstin"]):
        return client["gstin"][:2]
    return state_code(client.get("state"))


def load_skill(name: str) -> str:
    p = SKILLS_DIR / f"{name.lower()}.md"
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def remember_ledger(client_id, pattern, ledger, kind="party") -> None:
    pat = str(pattern or "").strip().lower()
    if not pat or not ledger:
        return
    execute("INSERT INTO ledger_map(client_id,pattern,ledger,kind,created_at) VALUES(?,?,?,?,?)"
            " ON CONFLICT(client_id,pattern,kind) DO UPDATE SET ledger=excluded.ledger",
            (client_id, pat, ledger, kind or "party", now_iso()))


async def get_ledgers(ctx: Context) -> tuple[str | None, list[dict]]:
    """(company, [{name,parent,closing}]) for the active client; [] if Tally unreachable."""
    from core import tally_client
    client = _client(ctx)
    tally = tally_client.get_tally()
    company = (client or {}).get("tally_company")
    try:
        if not company:
            company = await tally.active_company()
        return company, list(await tally.ledgers(company) or [])
    except Exception:  # noqa: BLE001 - TallyError etc.
        return company, []


def _toks(s: str) -> list[str]:
    s = str(s or "").lower().replace("&", " and ")
    return [t for t in re.sub(r"[^a-z0-9@.%]+", " ", s).split()
            if t not in {"a", "c", "ac", "account", "m", "s", "ms", "the", "and", "ltd", "pvt", "co"}]


def _is_money_ledger(led: dict | None) -> bool:
    if not led:
        return False
    parent = str(led.get("parent") or "").lower()
    name = str(led.get("name") or "").lower()
    return parent in MONEY_PARENTS or "bank" in parent or "cash" in parent or name == "cash"


def resolve_ledger(name: str, ledgers: list[dict], client_id: int | None = None,
                   kind: str | None = None, money: bool | None = None) -> tuple[str | None, float]:
    """ledger_map memory -> exact -> token containment -> core.tally_client.match_ledger (fuzzy).
    Returns (ledger, score); ledger None when below app.ledger_match_threshold."""
    from core.tally_client import match_ledger
    name = str(name or "").strip()
    if not name:
        return None, 0.0
    names = [l["name"] for l in ledgers]
    by_lower = {n.lower(): n for n in names}
    pat = name.lower()
    rows = q("SELECT ledger, kind FROM ledger_map WHERE (client_id IS ? OR client_id IS NULL) AND pattern=?"
             " ORDER BY client_id IS NULL, (kind=?) DESC", (client_id, pat, kind or ""))
    for r in rows:
        if not names or r["ledger"].lower() in by_lower:
            return by_lower.get(r["ledger"].lower(), r["ledger"]), 1.0
    if pat in by_lower:
        return by_lower[pat], 1.0
    pool = ledgers
    if money is not None:
        pool = [l for l in ledgers if _is_money_ledger(l) == money] or ledgers
    qt = set(_toks(name))
    if qt:
        cands = []
        for l in pool:
            lt = set(_toks(l["name"]))
            if not lt:
                continue
            if qt <= lt or (lt <= qt and len(lt) >= 1 and not lt <= {"bank", "cash", "expenses", "purchase", "sales"}):
                cands.append(l["name"])
        if len(cands) == 1:
            return cands[0], 0.95
    best, score = match_ledger(name, [l["name"] for l in pool])
    thr = float(cfg("app.ledger_match_threshold", 0.8) or 0.8)
    if best and score >= thr:
        return best, score
    return None, score


def _today() -> date:
    return date.today()


def _ledger_by_name(ledgers: list[dict], name: str | None) -> dict | None:
    for l in ledgers:
        if name and l["name"].lower() == name.lower():
            return l
    return None


# ---------------------------------------------------------------- invoice -> Purchase / Sales
def _rate_groups(invoice: dict) -> list[tuple[float, float]]:
    """[(gst_rate, taxable)] grouped. Rate inferred from tax/taxable when items absent."""
    from agents.invoice_reader import snap_rate
    groups: dict[float, float] = {}
    items = [i for i in (invoice.get("items") or []) if isinstance(i, dict) and r2(i.get("taxable"))]
    taxable = r2(invoice.get("taxable_value"))
    tax = r2(r2(invoice.get("cgst")) + r2(invoice.get("sgst")) + r2(invoice.get("igst")))
    inferred = snap_rate(tax / taxable * 100) if taxable else None
    if items and (not taxable or abs(sum(r2(i["taxable"]) for i in items) - taxable) <= 1):
        for i in items:
            rate = i.get("gst_rate")
            rate = float(rate) if rate is not None else (inferred or 0.0)
            groups[rate] = r2(groups.get(rate, 0) + r2(i["taxable"]))
    elif taxable:
        groups[float(inferred or 0.0)] = taxable
    return sorted(groups.items(), key=lambda x: -x[0])


async def draft_from_invoice(ctx: Context, invoice: dict) -> AgentResult:
    res = AgentResult(agent="tally_accountant")
    client = _client(ctx)
    if not client:
        return AgentResult(ok=False, agent="tally_accountant", needs_input="Kis client ka bill hai? (/client <naam>)")
    kind = (invoice.get("doc_kind") or "purchase").lower()
    vtype = "Sales" if kind == "sales" else "Purchase"
    company, ledgers = await get_ledgers(ctx)
    groups = _rate_groups(invoice)
    if not groups:
        return AgentResult(ok=False, agent="tally_accountant", text="Bill mein taxable value nahi mili.",
                           needs_input="Taxable value / total batayein.")
    party_gstin = (invoice.get("party_gstin") or "").upper() or None
    cs = client_state_code(client)
    ps = party_gstin[:2] if party_gstin else (invoice.get("place_of_supply") or None)
    intra = (ps is None or cs is None or ps == cs)
    pre = "Input" if vtype == "Purchase" else "Output"
    base_word = "Purchase" if vtype == "Purchase" else "Sales"

    inv_tax = r2(r2(invoice.get("cgst")) + r2(invoice.get("sgst")) + r2(invoice.get("igst")))
    calc_tax = r2(sum(t * r / 100 for r, t in groups))
    lines: list[dict] = []   # in "natural" side: Purchase -> dr, Sales -> cr
    tax_lines: list[tuple[str, float]] = []
    for idx, (rate, taxable) in enumerate(groups):
        lines.append({"ledger": f"{base_word} @{_fmt_rate(rate)}%", "amt": r2(taxable)})
        if rate <= 0:
            continue
        t = r2(taxable * rate / 100)
        if len(groups) == 1 and inv_tax and abs(inv_tax - calc_tax) <= max(1.0, calc_tax * 0.01):
            t = inv_tax  # single rate: use invoice's actual tax (paise rounding)
        if intra:
            half = r2(t / 2)
            tax_lines.append((f"{pre} CGST @{_fmt_rate(rate / 2)}%", half))
            tax_lines.append((f"{pre} SGST @{_fmt_rate(rate / 2)}%", r2(t - half)))
        else:
            tax_lines.append((f"{pre} IGST @{_fmt_rate(rate)}%", t))
    for name, amt in tax_lines:
        lines.append({"ledger": name, "amt": amt})
    cess = r2(invoice.get("cess"))
    if cess:
        lines.append({"ledger": f"{pre} Cess", "amt": cess})
    natural = r2(sum(l["amt"] for l in lines))
    total = r2(invoice.get("total")) or natural
    diff = r2(total - natural)
    if diff and abs(diff) <= 1.0:
        lines.append({"ledger": "Round Off", "amt": diff})
        natural = r2(natural + diff)

    # ledger resolution
    unmatched: list[str] = []
    fixed: list[dict] = []
    for l in lines:
        led, _ = resolve_ledger(l["ledger"], ledgers, ctx.client_id, kind="tax") if ledgers else (l["ledger"], 1.0)
        if not led:
            unmatched.append(l["ledger"])
            led = l["ledger"]
        fixed.append({"ledger": led, "amt": l["amt"]})
    party_name = invoice.get("party_name") or ""
    party = None
    if party_gstin:
        m = q1("SELECT ledger FROM ledger_map WHERE (client_id IS ? OR client_id IS NULL) AND pattern=?",
               (ctx.client_id, party_gstin.lower()))
        if m:
            party = m["ledger"]
    if not party and party_name:
        party, _ = resolve_ledger(party_name, ledgers, ctx.client_id, kind="party", money=False)
    if not party:
        unmatched.append(party_name or party_gstin or "Party")

    vlines = []
    for l in fixed:
        amt = l["amt"]
        if vtype == "Purchase":
            vlines.append({"ledger": l["ledger"], "dr": amt if amt > 0 else 0.0, "cr": -amt if amt < 0 else 0.0})
        else:
            vlines.append({"ledger": l["ledger"], "dr": -amt if amt < 0 else 0.0, "cr": amt if amt > 0 else 0.0})
    party_line = {"ledger": party or party_name or "Party", "dr": 0.0, "cr": natural} if vtype == "Purchase" \
        else {"ledger": party or party_name or "Party", "dr": natural, "cr": 0.0}
    vlines.append(party_line)
    voucher = {
        "voucher_type": vtype,
        "date": invoice.get("invoice_date") or _today().isoformat(),
        "voucher_no": invoice.get("invoice_no"),
        "party": party or party_name,
        "narration": (f"Being goods/services purchased from {party_name} vide Inv {invoice.get('invoice_no') or ''}"
                      if vtype == "Purchase" else
                      f"Being sales to {party_name} vide Inv {invoice.get('invoice_no') or ''}").strip(),
        "gstin": party_gstin,
        "place_of_supply": ps,
        "lines": [{"ledger": l["ledger"], "dr": r2(l["dr"]), "cr": r2(l["cr"])} for l in vlines],
        "items": invoice.get("items") or [],
        "tds": None,
        "unmatched_ledgers": unmatched,
    }
    res.data = {"voucher": voucher, "company": company}
    if unmatched:
        res.ok = False
        res.needs_input = _ask_ledgers(unmatched, party_name, party_gstin)
        res.text = "Kuch ledgers Tally mein nahi mile."
        return res
    res.text = f"{vtype} voucher draft: {voucher['party']} ₹{natural:,.2f}"
    return res


def _ask_ledgers(unmatched: list[str], party_name: str = "", gstin: str | None = None) -> str:
    parts = []
    for u in unmatched:
        if u == party_name or u == gstin:
            parts.append(f"Party '{u}'" + (f" (GSTIN {gstin})" if gstin else ""))
        else:
            parts.append(f"'{u}'")
    return ("Tally mein ledger nahi mila: " + ", ".join(parts) +
            ". Sahi ledger ka naam batayein (ya Tally mein naya ledger banayein) — Suspense mein nahi daalenge.")


# ---------------------------------------------------------------- Hinglish command parser
_AMT_RE = re.compile(
    r"(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(k\b|lakh\b|lakhs\b|lac\b|lacs\b|l\b|hazar\b|hajar\b|hazaar\b|thousand\b|cr\b|crore\b)?(?:\s*/-)?",
    re.I)
_MULT = {"k": 1000, "hazar": 1000, "hajar": 1000, "hazaar": 1000, "thousand": 1000, "lakh": 100000, "lakhs": 100000,
         "lac": 100000, "lacs": 100000, "l": 100000, "cr": 10000000, "crore": 10000000}


def parse_amount(text: str) -> tuple[float | None, str]:
    """First money amount in text (skips dates/years-looking numbers) -> (amount, text_without_it)."""
    t = re.sub(r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b", " ", text)
    for m in _AMT_RE.finditer(t):
        raw = m.group(1)
        unit = (m.group(2) or "").lower()
        val = float(raw.replace(",", ""))
        if not unit and "%" in t[m.end():m.end() + 1]:
            continue
        val *= _MULT.get(unit, 1)
        if val <= 0:
            continue
        rest = (t[:m.start()] + " " + t[m.end():])
        return r2(val), re.sub(r"\s+", " ", rest).strip()
    return None, t


def parse_command_date(text: str) -> str:
    from agents.invoice_reader import parse_date
    low = text.lower()
    d = parse_date(text)
    if d:
        return d
    if re.search(r"\b(kal|yesterday)\b", low):
        return (_today() - timedelta(days=1)).isoformat()
    if re.search(r"\b(parso|parson)\b", low):
        return (_today() - timedelta(days=2)).isoformat()
    return _today().isoformat()


def _segments(text: str) -> tuple[dict[str, str], set[str]]:
    """Split by Hinglish markers. Returns ({se, ko, mein, rest}, flags)."""
    t = re.sub(r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b", " ", text)
    t = re.sub(r"[,;:!?]", " ", t)
    words = t.split()
    slots: dict[str, list[str]] = {"se": [], "ko": [], "mein": [], "rest": []}
    flags: set[str] = set()
    buf: list[str] = []
    for w in words:
        lw = w.lower().strip(".")
        if lw in PAY_WORDS:
            flags.add("pay")
            continue
        if lw in RECEIPT_WORDS:
            flags.add("receipt")
            continue
        if lw in DEPOSIT_WORDS:
            flags.add("deposit")
            continue
        if lw in WITHDRAW_WORDS:
            flags.add("withdraw")
            continue
        if lw in ("contra",):
            flags.add("contra")
            continue
        if lw in MARKERS:
            slot = MARKERS[lw]
            if buf:
                slots[slot] = slots[slot] + buf if slots[slot] else buf
                buf = []
            continue
        if lw in FILLER or lw in ("kal", "yesterday", "parso", "parson"):
            continue
        buf.append(w)
    slots["rest"] = buf
    return {k: " ".join(v).strip() for k, v in slots.items()}, flags


def _split_money(phrase: str) -> tuple[str, str]:
    """'cash HDFC' -> ('cash','HDFC'); 'rent HDFC' -> ('HDFC','rent') : (money_part, other_part) by words."""
    money, other = [], []
    for w in phrase.split():
        lw = w.lower()
        (money if lw in BANK_WORDS or lw in CASH_WORDS else other).append(w)
    return " ".join(money), " ".join(other)


def _money_words(phrase: str) -> bool:
    ws = {w.lower() for w in phrase.split()}
    return bool(ws) and ws <= (BANK_WORDS | CASH_WORDS | {"a/c", "ac", "account"})


async def draft_from_command(ctx: Context, text: str) -> AgentResult:
    client = _client(ctx)
    if not client:
        return AgentResult(ok=False, agent="tally_accountant", needs_input="Kis client ki entry hai? (/client <naam>)")
    company, ledgers = await get_ledgers(ctx)
    parsed = _rule_parse(text)
    res: AgentResult
    if parsed:
        res = await _build_simple(ctx, parsed, ledgers, text)
        if res.ok or res.needs_input:
            return res
    ai_res = await _ai_draft(ctx, text, ledgers)
    if ai_res is not None:
        return ai_res
    if parsed:
        return res
    return AgentResult(ok=False, agent="tally_accountant", text="Command samajh nahi aaya (AI bhi available nahi).",
                       needs_input="Aise likhein: 'HDFC se rent 12000' / 'cash se ABC Traders ko 5000 payment' / "
                                   "'XYZ se 25000 receipt HDFC mein' / 'cash 10000 HDFC mein jama'")


def _rule_parse(text: str) -> dict | None:
    amount, rest = parse_amount(text)
    if not amount:
        return None
    slots, flags = _segments(rest)
    se, ko, mein, other = slots["se"], slots["ko"], slots["mein"], slots["rest"]
    out = {"amount": amount, "date": parse_command_date(text), "flags": flags}

    # Contra: cash <-> bank
    if flags & {"deposit", "withdraw", "contra"}:
        phrases = " ".join(x for x in (se, mein, ko, other) if x)
        money, _ = _split_money(phrases)
        mw = money.split()
        has_cash = any(w.lower() in CASH_WORDS for w in mw)
        bank_words = [w for w in mw if w.lower() not in CASH_WORDS]
        bank = " ".join(bank_words)
        if "withdraw" in flags:
            src = (_split_money(se)[0] or bank) if se and not se.lower() in CASH_WORDS else bank
            dst = "Cash"
            if has_cash and src:
                return {**out, "vtype": "Contra", "dr": dst, "cr": src}
        else:
            dst_phrase = _split_money(mein)[0] if mein else bank
            dst = " ".join(w for w in dst_phrase.split() if w.lower() not in CASH_WORDS) or bank
            if has_cash and dst:
                return {**out, "vtype": "Contra", "dr": dst, "cr": "Cash"}
        return None

    se_money = _money_words(se) if se else False
    mein_m, mein_other = _split_money(mein) if mein else ("", "")
    ko_m, _ = _split_money(ko) if ko else ("", "")
    # both sides money -> contra (e.g. "HDFC se ICICI mein 5000")
    if se and se_money and mein and _money_words(mein):
        return {**out, "vtype": "Contra", "dr": mein, "cr": se}
    # Receipt
    if "receipt" in flags or (se and not se_money and not ko and (mein_m or not other)):
        party = se if (se and not se_money) else (ko or other)
        acct = mein_m or (_split_money(other)[0] if other else "") or (se if se_money else "")
        if not party:
            return None
        return {**out, "vtype": "Receipt", "party": party, "account": acct or None}
    # Payment
    acct, party = "", ""
    if se and se_money:
        acct = se
        party = ko or other or mein_other
    elif se:  # "rent HDFC se" -> split
        m_, o_ = _split_money(se)
        acct, party = m_, (ko or o_ or other)
    else:
        m_, o_ = _split_money(other)
        acct = mein_m or m_ or ko_m
        party = ko or o_
    if not party:
        return None
    return {**out, "vtype": "Payment", "party": party, "account": acct or None}


async def _build_simple(ctx: Context, p: dict, ledgers: list[dict], text: str) -> AgentResult:
    res = AgentResult(agent="tally_accountant")
    amt = p["amount"]
    unmatched: list[str] = []
    questions: list[str] = []

    def res_money(name: str | None) -> str | None:
        if not name:
            return None
        if name.strip().lower() in CASH_WORDS:
            name = "Cash"
        led, _ = resolve_ledger(name, ledgers, ctx.client_id, kind="bank", money=True)
        if not led:
            unmatched.append(name)
        return led

    vt = p["vtype"]
    if vt == "Contra":
        dr, cr = res_money(p["dr"]), res_money(p["cr"])
        party = None
        lines = [{"ledger": dr or p["dr"], "dr": amt, "cr": 0.0}, {"ledger": cr or p["cr"], "dr": 0.0, "cr": amt}]
        narr = f"Being cash {'deposited into' if (cr or '').lower() == 'cash' else 'withdrawn from'} " \
               f"{dr if (cr or '').lower() == 'cash' else cr}"
    else:
        acct = None
        if p.get("account"):
            acct = res_money(p["account"])
        else:
            questions.append("Kis bank/cash se?" if vt == "Payment" else "Kis bank/cash mein aaya?")
        kind = "party"
        led, _ = resolve_ledger(p["party"], ledgers, ctx.client_id, kind=None, money=False)
        if not led:
            unmatched.append(p["party"])
        party = led
        if led:
            info = _ledger_by_name(ledgers, led) or {}
            parent = str(info.get("parent") or "").lower()
            kind = "party" if "sundry" in parent else "expense"
        if vt == "Payment":
            lines = [{"ledger": led or p["party"], "dr": amt, "cr": 0.0},
                     {"ledger": acct or p.get("account") or "?", "dr": 0.0, "cr": amt}]
            narr = f"Being {'payment made to' if kind == 'party' else 'paid towards'} {led or p['party']}" \
                   f"{' via ' + acct if acct else ''}"
        else:
            lines = [{"ledger": acct or p.get("account") or "?", "dr": amt, "cr": 0.0},
                     {"ledger": led or p["party"], "dr": 0.0, "cr": amt}]
            narr = f"Being amount received from {led or p['party']}{' in ' + acct if acct else ''}"
        if kind != "party":
            party = None
    voucher = {"voucher_type": vt, "date": p["date"], "voucher_no": None, "party": party,
               "narration": narr, "gstin": None, "place_of_supply": None,
               "lines": [{"ledger": l["ledger"], "dr": r2(l["dr"]), "cr": r2(l["cr"])} for l in lines],
               "items": [], "tds": None, "unmatched_ledgers": unmatched, "command": text}
    res.data = {"voucher": voucher}
    if unmatched or questions:
        res.ok = False
        res.needs_input = " ".join(questions + ([_ask_ledgers(unmatched)] if unmatched else []))
        res.text = "Entry ke liye thodi jaankari chahiye."
        return res
    res.text = f"{vt} draft ₹{amt:,.2f}"
    return res


async def _ai_draft(ctx: Context, text: str, ledgers: list[dict]) -> AgentResult | None:
    """AI maker for anything the rules can't parse. None when AI unavailable."""
    try:
        from core import ai_router
    except ImportError:
        return None
    names = [l["name"] for l in ledgers][:300]
    system = "\n\n".join(s for s in (load_skill("payment"), load_skill("receipt"), load_skill("contra"),
                                       load_skill("journal")) if s)
    feedback = ctx.extra.get("checker_feedback")
    prompt = (f"Aaj ki date {_today().isoformat()}. Owner ka command: \"{text}\"\n"
              f"Tally ledgers (sirf inhi mein se chuno, exact naam): {names}\n"
              + (f"Pichhli galti (checker): {feedback}\n" if feedback else "") +
              'JSON do: {"voucher_type":"Payment|Receipt|Contra|Journal","date":"YYYY-MM-DD","party":null,'
              '"narration":"...","lines":[{"ledger":"...","dr":0,"cr":0}]} . Agar samajh na aaye to '
              '{"question":"..."} do.')
    try:
        resp = await ai_router.ask("tally_accountant", prompt, system=system, json_mode=True)
    except Exception:  # noqa: BLE001 - AIUnavailable etc.
        return None
    data = resp.data if isinstance(resp.data, dict) else None
    if not data:
        return None
    if data.get("question"):
        return AgentResult(ok=False, agent="tally_accountant", needs_input=str(data["question"]), model=resp.model)
    unmatched: list[str] = []
    lines = []
    for l in data.get("lines") or []:
        nm = str(l.get("ledger") or "")
        led, _ = resolve_ledger(nm, ledgers, ctx.client_id) if ledgers else (nm, 1.0)
        if not led:
            unmatched.append(nm)
        lines.append({"ledger": led or nm, "dr": r2(l.get("dr")), "cr": r2(l.get("cr"))})
    if not lines:
        return None
    from agents.invoice_reader import parse_date
    vt = str(data.get("voucher_type") or "Journal").title()
    if vt not in ("Payment", "Receipt", "Contra", "Journal", "Purchase", "Sales"):
        vt = "Journal"
    party = data.get("party")
    if party:
        party, _ = resolve_ledger(str(party), ledgers, ctx.client_id, money=False)
    voucher = {"voucher_type": vt, "date": parse_date(data.get("date")) or _today().isoformat(),
               "voucher_no": None, "party": party, "narration": str(data.get("narration") or text)[:250],
               "gstin": None, "place_of_supply": None, "lines": lines, "items": [], "tds": None,
               "unmatched_ledgers": unmatched, "command": text}
    res = AgentResult(agent="tally_accountant", data={"voucher": voucher}, model=resp.model,
                      text=f"{vt} draft (AI)")
    if unmatched:
        res.ok = False
        res.needs_input = _ask_ledgers(unmatched)
    return res
