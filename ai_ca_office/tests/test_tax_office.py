import asyncio
import json
import sys
import types
from datetime import date, timedelta

import pytest
from openpyxl import Workbook, load_workbook

from agents.base import AgentResult, Context
from core.db import execute, q, q1


def run(coro):
    return asyncio.run(coro)


def _client(name="Shaktiman Traders", gstin="06AAACS1234A1Z5", company="Shaktiman Traders"):
    return execute("INSERT INTO clients(name,gstin,state,fy,tally_company) VALUES(?,?,?,?,?)",
                   (name, gstin, "Haryana", "2026-27", company))


def _ai_module(monkeypatch, fn):
    """Patch core.ai_router.ask (real module if present, else a stub module)."""
    try:
        from core import ai_router
    except ImportError:
        ai_router = types.ModuleType("core.ai_router")
        monkeypatch.setitem(sys.modules, "core.ai_router", ai_router)
        import core
        monkeypatch.setattr(core, "ai_router", ai_router, raising=False)
    monkeypatch.setattr(ai_router, "ask", fn, raising=False)
    return ai_router


# ------------------------------------------------------------------ GST


def test_itc_blocked_and_eligible(office):
    from agents.gst_agent import itc_check

    car = itc_check({"party_name": "Maruti Dealer", "party_gstin": "06AAACM1234A1Z5", "cgst": 9000, "sgst": 9000,
                     "items": [{"desc": "Motor Car Swift VXI", "taxable": 100000}]})
    assert car["eligible"] is False and car["section"].startswith("17(5)(a)")
    food = itc_check({"party_gstin": "06AAACM1234A1Z5", "cgst": 90, "sgst": 90,
                      "items": [{"desc": "Staff lunch and snacks"}]})
    assert food["eligible"] is False and "17(5)(b)" in food["section"]
    gift = itc_check({"party_gstin": "06AAACM1234A1Z5", "igst": 180, "items": [{"desc": "Diwali gift hampers"}]})
    assert gift["eligible"] is False
    club = itc_check({"party_gstin": "06AAACM1234A1Z5", "igst": 180, "items": [{"desc": "Club membership fee"}]})
    assert club["eligible"] is False
    ok = itc_check({"party_gstin": "06AAACM1234A1Z5", "cgst": 900, "sgst": 900,
                    "items": [{"desc": "Laptop Dell", "hsn": "8471"}]})
    assert ok["eligible"] is True
    truck = itc_check({"party_gstin": "06AAACM1234A1Z5", "igst": 50000, "items": [{"desc": "Truck for goods carriage"}]})
    assert truck["eligible"] is True
    # "cargo"/"carton" must not trigger car
    carton = itc_check({"party_gstin": "06AAACM1234A1Z5", "igst": 50, "items": [{"desc": "Carton boxes cargo"}]})
    assert carton["eligible"] is True
    unreg = itc_check({"items": [{"desc": "Stationery"}]})
    assert unreg["eligible"] is False


def test_rcm(office):
    from agents.gst_agent import is_rcm

    assert is_rcm({"party_name": "Sharma Transport", "items": [{"desc": "Freight charges Delhi to Karnal"}]})
    assert not is_rcm({"party_gstin": "06AAACS1234A1Z5", "igst": 1200,
                       "items": [{"desc": "Freight charges (GTA forward charge 12%)"}]})
    assert is_rcm({"party_name": "Adv. R K Gupta", "items": [{"desc": "Legal fees for case"}]})
    assert is_rcm({"items": [{"desc": "Security guard services Nov"}]})
    assert is_rcm({"items": [{"desc": "Director sitting fees"}]})
    assert is_rcm({"items": [{"desc": "Office rent for November"}]})          # unregistered landlord
    assert not is_rcm({"party_gstin": "06AAACS1234A1Z5", "cgst": 900, "sgst": 900,
                       "items": [{"desc": "Office rent for November"}]})
    assert not is_rcm({"items": [{"desc": "Laptop"}]})


def _books_docs(cid):
    docs = [
        {"party_name": "ABC Traders", "party_gstin": "06ABCDE1234F1Z5", "invoice_no": "INV-001",
         "invoice_date": "2026-11-05", "taxable_value": 10000, "cgst": 900, "sgst": 900, "igst": 0, "total": 11800},
        {"party_name": "XYZ Pvt Ltd", "party_gstin": "07AAACX1234B1Z1", "invoice_no": "0045",
         "invoice_date": "2026-11-10", "taxable_value": 50000, "cgst": 0, "sgst": 0, "igst": 9000, "total": 59000},
        {"party_name": "Missing Co", "party_gstin": "06AAACM9999C1Z2", "invoice_no": "M/77",
         "invoice_date": "2026-11-12", "taxable_value": 20000, "cgst": 1800, "sgst": 1800, "igst": 0, "total": 23600},
        {"party_name": "Diff Co", "party_gstin": "06AAACD5555D1Z3", "invoice_no": "D-9",
         "invoice_date": "2026-11-15", "taxable_value": 1000, "cgst": 90, "sgst": 90, "igst": 0, "total": 1180},
    ]
    for d in docs:
        execute("INSERT INTO documents(client_id,month,kind,extracted,status) VALUES(?,?,?,?,?)",
                (cid, "2026-11", "purchase_bill", json.dumps({"invoice": d}), "drafted"))
    # a Purchase draft not linked to a document (entered by command)
    v = {"voucher_type": "Purchase", "date": "2026-11-20", "voucher_no": "P-1", "party": "Draft Co",
         "gstin": "06AAACQ1111E1Z4",
         "lines": [{"ledger": "Purchase @18%", "dr": 5000, "cr": 0}, {"ledger": "Input CGST @9%", "dr": 450, "cr": 0},
                   {"ledger": "Input SGST @9%", "dr": 450, "cr": 0}, {"ledger": "Draft Co", "dr": 0, "cr": 5900}]}
    execute("INSERT INTO drafts(client_id,voucher_type,voucher,amount,status) VALUES(?,?,?,?,?)",
            (cid, "Purchase", json.dumps(v), 5900, "awaiting_approval"))


def _check_reco(res):
    assert res.ok, res.text
    s = res.data["summary"]
    assert s["matched"] == 3            # ABC (INV-001 vs inv001), XYZ (0045 vs 45), Draft Co
    assert s["amount_diff"] == 1        # Diff Co
    assert s["books_not_2b"] == 1       # Missing Co
    assert s["twob_not_books"] == 1     # Extra Co
    assert s["itc_books_not_2b"] == 3600
    assert "3,600 ITC 2B mein nahi — 1 parties" in res.text
    wb = load_workbook(res.files[0])
    assert {"Summary", "Matched", "Books-not-2B", "2B-not-Books", "Amount-diff"} <= set(wb.sheetnames)
    assert wb["Books-not-2B"].max_row == 2
    assert "/2026-27/2026-11/" in res.files[0].replace("\\", "/")


TWO_B = [
    ("06ABCDE1234F1Z5", "ABC Traders", "inv001", "05-11-2026", 11800, 10000, 0, 900, 900),
    ("07AAACX1234B1Z1", "XYZ Pvt Ltd", "45", "10-11-2026", 59000, 50000, 9000, 0, 0),
    ("06AAACD5555D1Z3", "Diff Co", "D9", "15-11-2026", 1300, 1100, 0, 99, 99),
    ("06AAACQ1111E1Z4", "Draft Co", "P1", "20-11-2026", 5900, 5000, 0, 450, 450.5),
    ("06AAACE7777F1Z6", "Extra Co", "E-1", "22-11-2026", 2360, 2000, 0, 180, 180),
]


def test_reco_2b_json(office, tmp_path):
    from agents.gst_agent import reco_2b

    cid = _client()
    _books_docs(cid)
    b2b: dict = {}
    for g, n, inv, dt, val, tx, ig, cg, sg in TWO_B:
        b2b.setdefault(g, {"ctin": g, "trdnm": n, "inv": []})["inv"].append(
            {"inum": inv, "dt": dt, "val": val, "typ": "R", "pos": g[:2], "rev": "N",
             "items": [{"num": 1, "rt": 18, "txval": tx, "igst": ig, "cgst": cg, "sgst": sg, "cess": 0}]})
    p = tmp_path / "2b.json"
    p.write_text(json.dumps({"chksum": "x", "data": {"gstin": "06AAACS1234A1Z5", "rtnprd": "112026",
                                                      "docdata": {"b2b": list(b2b.values())}}}))
    _check_reco(run(reco_2b(cid, "2026-11", str(p))))


def test_reco_2b_excel(office, tmp_path):
    from agents.gst_agent import reco_2b

    cid = _client()
    _books_docs(cid)
    wb = Workbook()
    wb.active.title = "Read me"
    wb.active["A1"] = "GSTIN of the taxpayer 06AAACS1234A1Z5"
    ws = wb.create_sheet("B2B")
    ws.append(["Goods and Services Tax - GSTR-2B"])
    ws.append(["Taxable inward supplies received from registered persons"])
    ws.append([])
    ws.append(["GSTIN of supplier", "Trade/Legal name", "Invoice details", None, None, None, "Place of supply",
               "Supply Attract Reverse Charge", "Rate(%)", "Taxable Value (₹)", "Tax Amount"])
    ws.append([None, None, "Invoice number", "Invoice type", "Invoice Date", "Invoice Value(₹)", None, None, None, None,
               "Integrated Tax(₹)", "Central Tax(₹)", "State/UT Tax(₹)", "Cess(₹)"])
    for g, n, inv, dt, val, tx, ig, cg, sg in TWO_B:
        ws.append([g, n, inv, "Regular", dt, val, "Haryana", "N", 18, tx, ig, cg, sg, 0])
    p = tmp_path / "2b.xlsx"
    wb.save(p)
    _check_reco(run(reco_2b(cid, "2026-11", str(p))))


def test_gst_answer_fallback_and_ai(office, monkeypatch):
    from agents import gst_agent

    async def boom(*a, **k):
        raise RuntimeError("no ai")
    _ai_module(monkeypatch, boom)
    r = run(gst_agent.answer(Context(), "Kya car par ITC milega? 17(5)"))
    assert r.ok and "17(5)" in r.text and "verify" in r.text.lower()

    class R:
        text, model, data = "Sec 17(5)(a) ke under blocked.", "gemini:x", None

    async def fake(agent, prompt, **k):
        assert agent == "gst_agent"
        return R()
    _ai_module(monkeypatch, fake)
    r = run(gst_agent.answer(Context(), "car ITC?"))
    assert r.model == "gemini:x" and "verify" in r.text.lower()


# ------------------------------------------------------------------ TDS


def test_tds_rates_table_parses(office):
    from agents.tds_agent import load_rates

    rates = {r["section"]: r for r in load_rates()}
    assert rates["194C"]["single"] == 30000 and rates["194C"]["aggregate"] == 100000
    assert rates["194C"]["rate_ind"] == 1 and rates["194C"]["rate_other"] == 2
    assert rates["194I(b)"]["single"] == 50000 and rates["194I(b)"]["rate_ind"] == 10
    assert rates["194Q"]["aggregate"] == 5000000
    assert rates["206AA"]["rate_ind"] == 20


def test_tds_suggest(office):
    from agents.tds_agent import suggest

    cid = _client()
    rent = suggest({"voucher_type": "Payment", "date": "2026-11-05", "party": "Mr Verma", "narration": "Office rent Nov",
                    "lines": [{"ledger": "Rent", "dr": 60000, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": 60000}]},
                   cid)
    assert rent["section"].startswith("194I") and rent["rate"] == 10 and rent["amount"] == 6000
    assert suggest({"party": "Mr Verma", "narration": "Office rent", "amount": 45000}, cid) is None

    con = suggest({"party": "Shyam Lal", "narration": "Labour contractor payment", "amount": 35000}, cid)
    assert con["section"] == "194C" and con["rate"] == 1 and con["amount"] == 350
    con2 = suggest({"party": "Build Pvt Ltd", "narration": "civil work contractor", "amount": 35000}, cid)
    assert con2["rate"] == 2 and con2["amount"] == 700
    assert suggest({"party": "Shyam Lal", "narration": "contractor", "amount": 20000}, cid) is None

    prof = suggest({"party": "Mehta & Associates", "narration": "Professional fees audit", "amount": 60000}, cid)
    assert prof["section"].startswith("194J") and prof["rate"] == 10 and prof["amount"] == 6000
    nopan = suggest({"party": "X", "narration": "Professional fees", "amount": 60000, "pan": None}, cid)
    assert nopan["rate"] == 20

    # aggregate: earlier contractor drafts push FY total above 1 lakh
    for amt in (25000, 28000, 29000):
        v = {"voucher_type": "Payment", "date": "2026-10-01", "party": "Ram Contractor", "narration": "contract work",
             "lines": [{"ledger": "Ram Contractor", "dr": amt, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": amt}]}
        execute("INSERT INTO drafts(client_id,voucher_type,voucher,amount,status) VALUES(?,?,?,?,?)",
                (cid, "Payment", json.dumps(v), amt, "posted"))
    agg = suggest({"party": "Ram Contractor", "narration": "contract work", "amount": 25000, "date": "2026-11-10"}, cid)
    assert agg and agg["section"] == "194C" and agg["aggregate"] == 107000


def test_40a3(office):
    from agents.tds_agent import check_40a3

    assert check_40a3(15000, "cash") and "40A(3)" in check_40a3(15000, "Cash")
    assert check_40a3(9000, "cash") is None
    assert check_40a3(15000, "bank") is None
    assert check_40a3(30000, "cash", transporter=True) is None
    assert check_40a3(36000, "cash", transporter=True)


def test_match_26as(office, tmp_path):
    from agents.tds_agent import match_26as

    cid = _client()
    for party, amt, tds in (("Kumar Industries", 100000, 10000), ("Patel Retail Pvt Ltd", 50000, 500)):
        v = {"voucher_type": "Receipt", "date": "2026-10-10", "party": party,
             "lines": [{"ledger": "HDFC Bank", "dr": amt - tds, "cr": 0}, {"ledger": "TDS Receivable", "dr": tds, "cr": 0},
                       {"ledger": party, "dr": 0, "cr": amt}]}
        execute("INSERT INTO drafts(client_id,voucher_type,voucher,amount,status) VALUES(?,?,?,?,?)",
                (cid, "Receipt", json.dumps(v), amt, "posted"))
    p = tmp_path / "26as.csv"
    p.write_text("Name of Deductor,TAN of Deductor,Section,Amount Paid/Credited,Tax Deducted,TDS Deposited\n"
                 "KUMAR INDUSTRIES,DELK12345A,194J,100000,10000,10000\n"
                 "Patel Retail Pvt Ltd,DELP12345B,194C,50000,1000,1000\n"
                 "Unknown Buyer Ltd,DELU12345C,194Q,600000,600,600\n")
    r = run(match_26as(cid, str(p)))
    assert r.ok, r.text
    assert len(r.data["matched"]) == 1 and len(r.data["amount_diff"]) == 1 and len(r.data["only_26as"]) == 1
    assert r.data["tds_26as"] == 11600 and r.data["tds_books"] == 10500
    assert "Amount-diff" in load_workbook(r.files[0]).sheetnames


# ------------------------------------------------------------------ Calendar


def test_compliance_calendar(office):
    from agents import compliance_calendar as cc

    cid = _client()
    n = cc.generate(cid, "2026-27")
    assert n == 50
    assert cc.generate(cid, "2026-27") == 0          # UNIQUE ignore
    rows = {(r["return_type"], r["period"]): r["due_date"] for r in q("SELECT * FROM due_dates WHERE client_id=?", (cid,))}
    assert rows[("GSTR-1", "2026-11")] == "2026-12-11"
    assert rows[("GSTR-3B", "2026-11")] == "2026-12-20"
    assert rows[("TDS-PAY", "2027-03")] == "2027-04-30"
    assert rows[("TDS-PAY", "2026-11")] == "2026-12-07"
    assert rows[("TDS-26Q", "Q3 2026-27")] == "2027-01-31"
    assert rows[("TDS-24Q", "Q4 2026-27")] == "2027-05-31"
    assert rows[("ADV-TAX", "Inst3 2026-27")] == "2026-12-15"
    assert rows[("ITR", "AY 2027-28")] == "2027-07-31"
    assert rows[("GSTR-9", "2026-27")] == "2027-12-31"

    c2 = _client("Audit Client", "06AAACA1111A1Z1", "Audit Client")
    assert cc.generate(c2, "2026-27", audit=True) == 51
    r2_ = {(r["return_type"]): r["due_date"] for r in q("SELECT * FROM due_dates WHERE client_id=? AND return_type "
                                                         "IN ('ITR','TAX-AUDIT')", (c2,))}
    assert r2_ == {"ITR": "2027-10-31", "TAX-AUDIT": "2027-09-30"}

    up = cc.upcoming(7, cid, today="2026-12-05")
    assert [(u["return_type"], u["period"]) for u in up] == [("TDS-PAY", "2026-11"), ("GSTR-1", "2026-11")]
    up20 = cc.upcoming(20, cid, today="2026-12-01")
    assert len(up20) == 4                                   # TDS-PAY 7, GSTR-1 11, ADV-TAX 15, GSTR-3B 20
    cc.mark(up[0]["id"], "filed")
    assert len(cc.upcoming(7, cid, today="2026-12-05")) == 1
    alerts = cc.alerts_due(today="2026-12-08")              # GSTR-1 on 11th -> 3 days
    assert any(a["return_type"] == "GSTR-1" and a["when"] == "3 din mein" for a in alerts)
    s = cc.morning_summary(today="2026-12-11")
    assert "Aaj aur is hafte kya due hai" in s and "GSTR-1" in s and "Shaktiman" in s


# ------------------------------------------------------------------ Staff tasks


def test_staff_task_parsing(office):
    from agents import staff_task as st

    _client()
    today = date(2026, 12, 1)
    p = st.parse_command("Ramesh ko Shaktiman ka GST 3B 25 tak", today)
    assert p["assignee"] == "Ramesh" and p["title"] == "Shaktiman ka GST 3B" and p["deadline"] == "2026-12-25"
    assert p["client_name"] == "Shaktiman Traders"
    p2 = st.parse_command("Suresh ko bank reco kal tak", today)
    assert p2["assignee"] == "Suresh" and p2["deadline"] == "2026-12-02" and p2["client_id"] is None
    p3 = st.parse_command("Ramesh ko TDS return 26Q", today)
    assert p3["deadline"] is None and p3["title"] == "TDS return 26Q"
    assert st.parse_command("hello", today) is None

    r = run(st.from_command(Context(actor="919999999999"), "Ramesh ko Shaktiman ka GST 3B 25 tak"))
    assert r.ok and r.data["task_id"]
    t = st.list_tasks()[0]
    assert t["assignee"] == "Ramesh" and t["client_name"] == "Shaktiman Traders"
    st.done(t["id"])
    assert st.list_tasks() == []
    assert "1 task complete" in st.evening_report()


def test_staff_task_unparsable_no_ai(office, monkeypatch):
    from agents import staff_task as st

    async def boom(*a, **k):
        raise RuntimeError("offline")
    _ai_module(monkeypatch, boom)
    r = run(st.from_command(Context(), "kuch bhi"))
    assert not r.ok and r.needs_input


# ------------------------------------------------------------------ Voice


def test_voice_normalization(office, monkeypatch):
    from agents import voice

    calls = {}

    class R:
        model, data = "gemini:gemini-2.0-flash", None

        def __init__(self, t):
            self.text = t

    said = {"t": "HDFC se rent 12 hazaar diya"}

    async def fake(agent, prompt, **k):
        calls["agent"], calls["audio"] = agent, k.get("audio")
        return R(said["t"])
    _ai_module(monkeypatch, fake)
    r = run(voice.transcribe(b"OggS", "audio/ogg"))
    assert calls["agent"] == "voice" and calls["audio"] == (b"OggS", "audio/ogg")
    assert r.text == "HDFC se rent 12000 diya"
    assert r.data["confirm"] == "12,000 ya 1,20,000?"
    said["t"] = "Shyam ko 1.2 lakh payment"
    r = run(voice.transcribe(b"x", "audio/ogg"))
    assert "120000" in r.text and r.data["confirm"] == "1,20,000 ya 12,000?"
    said["t"] = "ek lakh bees hazaar ka bill"
    r = run(voice.transcribe(b"x", "audio/ogg"))
    assert r.text == "120000 ka bill" and "confirm" not in r.data
    said["t"] = "rent 12000 diya"
    r = run(voice.transcribe(b"x", "audio/ogg"))
    assert r.text == "rent 12000 diya" and "confirm" not in r.data


def test_voice_ai_unavailable(office, monkeypatch):
    from agents import voice

    async def boom(*a, **k):
        raise RuntimeError("no keys")
    _ai_module(monkeypatch, boom)
    r = run(voice.transcribe(b"x", "audio/ogg"))
    assert not r.ok and r.needs_input


# ------------------------------------------------------------------ MIS


def test_mis_reports(office):
    from agents import mis_reports
    from core.tally_client import get_tally

    cid = _client(company="Demo Company")
    ctx = Context(client_id=cid)
    r = run(mis_reports.report(ctx, "balances"))
    assert r.ok, r.text
    assert r.data["total_cash"] == 48250 and r.data["total_bank"] == round(345600.75 + 128900, 2)
    assert r.files and load_workbook(r.files[0])
    r = run(mis_reports.report(ctx, "outstanding"))
    assert r.data["total_debtors"] == 177000 + 94400 + 35400
    assert r.data["total_creditors"] == 118000 + 236000 + 8260 + 15000
    assert r.data["debtors"][0]["name"] == "XYZ Enterprises"
    r = run(mis_reports.report(ctx, "ledgers"))
    assert len(r.data["ledgers"]) > 10
    t = get_tally()
    v = {"voucher_type": "Payment", "date": "2026-11-05", "party": "ABC Traders", "narration": "part payment",
         "lines": [{"ledger": "ABC Traders", "dr": 5000, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": 5000}]}
    assert run(t.post_voucher(v, "Demo Company"))["ok"]
    r = run(mis_reports.report(ctx, "ledger", name="ABC Traders", from_date="2026-04-01", to_date="2026-12-31"))
    assert r.ok, r.text
    assert r.data["total_dr"] == 5000 and len(r.data["vouchers"]) == 1
    assert "reports" in r.files[0]
    r = run(mis_reports.report(ctx, "monthly"))
    assert r.ok
    assert not run(mis_reports.report(ctx, "nonsense")).ok


# ------------------------------------------------------------------ Party follow-up


@pytest.fixture
def notified(monkeypatch):
    sent = []
    try:
        from core import notify
    except ImportError:
        notify = types.ModuleType("core.notify")
        monkeypatch.setitem(sys.modules, "core.notify", notify)

    async def fake_notify(text, **k):
        sent.append(text)
    monkeypatch.setattr(notify, "notify_owner", fake_notify, raising=False)
    return sent


def test_party_followup_file_and_text(office, monkeypatch, notified, tmp_path):
    from agents import party_followup as pf

    cid = _client()
    pid = execute("INSERT INTO parties(client_id,name,phone,role) VALUES(?,?,?,?)",
                  (cid, "ABC Traders", "919812345678", "party"))
    pf.add_pending(cid, pid, "2026-11", "purchase bills")
    assert pf.add_pending(cid, pid, "2026-11", "purchase bills") == pf.pending_list()[0]["id"]  # no dup
    assert len(pf.pending_list(cid)) == 1

    seen = {}

    async def fake_process(ctx, path, mime, *, source, sender, kind_hint=None):
        seen.update(ctx=ctx, path=path, source=source, sender=sender)
        return AgentResult(ok=True, text="Draft #7 ready", draft_ids=[7], data={"kind": "purchase_bill"})
    try:
        from core import pipeline
    except ImportError:
        pipeline = types.ModuleType("core.pipeline")
        monkeypatch.setitem(sys.modules, "core.pipeline", pipeline)
        import core
        monkeypatch.setattr(core, "pipeline", pipeline, raising=False)
    monkeypatch.setattr(pipeline, "process_document", fake_process, raising=False)

    f = tmp_path / "bill.pdf"
    f.write_bytes(b"%PDF-1.4")
    r = run(pf.on_incoming("+91 98123 45678", None, str(f), "application/pdf"))
    assert r.ok and r.draft_ids == [7] and r.data["received"] == 1
    assert seen["ctx"].is_owner is False and seen["ctx"].client_id == cid and seen["source"] == "whatsapp"
    assert pf.pending_list() == []
    assert notified and "ABC Traders" in notified[-1]

    async def boom(*a, **k):
        raise RuntimeError("offline")
    _ai_module(monkeypatch, boom)
    r = run(pf.on_incoming("919812345678", "Sir hamara ledger bhej do", None, None))
    assert r.data["intent"] == "ledger_request" and "party ko kya chahiye" in r.data["owner_text"]
    r = run(pf.on_incoming("919000000000", "hello ji", None, None))
    assert r.ok and r.data["intent"] == "other"


def test_reminder_drafts_only_approved(office):
    from agents import party_followup as pf

    cid = _client()
    pid = execute("INSERT INTO parties(client_id,name,phone,role) VALUES(?,?,?,?)",
                  (cid, "ABC Traders", "919812345678", "party"))
    pf.add_pending(cid, pid, "2026-11", "purchase bills")
    pf.add_pending(cid, pid, "2026-11", "bank statement")
    assert pf.seed_templates() == 2
    assert pf.seed_templates() == 0
    assert q1("SELECT COUNT(*) n FROM templates WHERE approved=0")["n"] == 2
    assert pf.reminder_drafts() == []                      # nothing approved -> no drafts
    execute("UPDATE templates SET approved=1 WHERE name='monthly_docs'")
    d = pf.reminder_drafts()
    assert len(d) == 1 and d[0]["phone"] == "919812345678" and d[0]["template"] == "monthly_docs"
    assert d[0]["text"].startswith("Namaste ABC Traders ji, November 2026 ke liye")
    assert "purchase bills, bank statement" in d[0]["text"]
