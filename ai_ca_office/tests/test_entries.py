"""ENTRIES: invoice_reader, tally_accountant, checker, approval, pipeline, bank_statement (DemoTally, no AI)."""
import asyncio
import csv
from datetime import datetime, timedelta

import pytest

from agents.base import Context
from agents.invoice_reader import gstin_checksum


def run(coro):
    return asyncio.run(coro)


def gst(first14: str) -> str:
    return first14 + gstin_checksum(first14)


CLIENT_GSTIN = gst("06AAACK1234M1Z")      # Haryana client
PARTY_GSTIN = gst("06ABCDE1234F1Z")       # Haryana party -> intra-state
MH_GSTIN = gst("27AAPFU0939F1Z")          # Maharashtra party -> inter-state


def make_pdf(path, lines):
    """Tiny hand-made PDF (Helvetica text lines) — no reportlab needed."""
    def esc(s):
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = "BT /F1 10 Tf 14 TL 50 800 Td\n" + "".join(f"({esc(l)}) Tj T*\n" for l in lines) + "ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


def invoice_lines(party_gstin=PARTY_GSTIN, inv_no="ABC/2026/0457", igst=False, taxable="10,000.00",
                  total="11,800.00"):
    head = ["ABC Traders", "Shop 12, Main Market, Gurugram", f"GSTIN: {party_gstin}", "TAX INVOICE",
            f"Invoice No: {inv_no}", "Invoice Date: 15-11-2026", "Bill To: Kapoor Industries",
            f"GSTIN: {CLIENT_GSTIN}", "Place of Supply: 06-Haryana",
            "Sr Description HSN Qty Rate Amount", "1 Steel Almirah 9403 2 5,000.00 10,000.00"]
    tax = (["IGST @ 18% 1,800.00"] if igst else ["CGST @ 9% 900.00", "SGST @ 9% 900.00"])
    return head + [f"Taxable Value {taxable}"] + tax + [f"Grand Total {total}",
                                                         "Rupees Eleven Thousand Eight Hundred Only"]


@pytest.fixture
def ca(office, monkeypatch):
    from core import ai_router, tally_client
    from core.db import execute

    async def down(url):
        return False
    monkeypatch.setattr(ai_router, "_ollama_up", down)
    tally = tally_client.DemoTally()
    monkeypatch.setattr(tally_client, "get_tally", lambda: tally)
    cid = execute("INSERT INTO clients(name,gstin,pan,tally_company,state,fy,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("Kapoor Industries", CLIENT_GSTIN, "AAACK1234M", "Kapoor Industries Pvt Ltd", "Haryana",
                   "2026-27", "2026-11-01T00:00:00"))
    return {"ctx": Context(actor="919999999999", channel="whatsapp", client_id=cid), "tally": tally,
            "cid": cid, "office": office}


# ---------------------------------------------------------------- invoice reader
def test_gstin_checksum():
    from agents.invoice_reader import validate_gstin
    assert validate_gstin("27AAPFU0939F1ZV")
    assert validate_gstin(PARTY_GSTIN)
    assert not validate_gstin(PARTY_GSTIN[:-1] + ("A" if PARTY_GSTIN[-1] != "A" else "B"))
    assert not validate_gstin("12345")


def test_dates():
    from agents.invoice_reader import parse_date
    assert parse_date("15-11-2026") == "2026-11-15"
    assert parse_date("15/11/2026") == "2026-11-15"
    assert parse_date("15-Nov-2026") == "2026-11-15"
    assert parse_date("5 Nov 2026") == "2026-11-05"
    assert parse_date("2026-11-15") == "2026-11-15"


def test_pdf_extract_regex_no_ai(ca, tmp_path):
    from agents import invoice_reader
    pdf = make_pdf(tmp_path / "bill.pdf", invoice_lines())
    res = run(invoice_reader.extract(str(pdf), "application/pdf", ca["ctx"]))
    assert res.ok, res.text
    inv = res.data["invoice"]
    assert inv["party_gstin"] == PARTY_GSTIN
    assert inv["buyer_gstin"] == CLIENT_GSTIN
    assert inv["party_name"] == "ABC Traders"
    assert inv["invoice_no"] == "ABC/2026/0457"
    assert inv["invoice_date"] == "2026-11-15"
    assert (inv["taxable_value"], inv["cgst"], inv["sgst"], inv["igst"], inv["total"]) == (10000, 900, 900, 0, 11800)
    assert inv["doc_kind"] == "purchase"
    assert inv["items"][0]["hsn"] == "9403" and inv["items"][0]["gst_rate"] == 18
    assert res.data["uncertain"] == []


def test_pdf_total_mismatch_flags_uncertain(ca, tmp_path):
    from agents import invoice_reader
    pdf = make_pdf(tmp_path / "bad.pdf", invoice_lines(total="12,800.00"))
    res = run(invoice_reader.extract(str(pdf), "application/pdf", ca["ctx"]))
    assert "total" in res.data["uncertain"]


def test_image_without_ai(ca, tmp_path):
    from agents import invoice_reader
    img = tmp_path / "bill.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    res = run(invoice_reader.extract(str(img), "image/jpeg", ca["ctx"]))
    assert not res.ok and "AI" in res.text


def test_xlsx_purchase_register(ca, tmp_path):
    import openpyxl
    from agents import invoice_reader
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Supplier Name", "GSTIN", "Invoice No", "Invoice Date", "Taxable Value", "IGST", "CGST", "SGST", "Total"])
    ws.append(["Shree Ram Steels", MH_GSTIN, "SRS-88", "20/11/2026", 50000, 9000, 0, 0, 59000])
    ws.append(["ABC Traders", PARTY_GSTIN, 457, "21-11-2026", 1000, 0, 25, 25, 1050])
    p = tmp_path / "purchases.xlsx"
    wb.save(p)
    res = run(invoice_reader.extract(str(p), "", ca["ctx"]))
    assert res.ok
    invs = res.data["invoices"]
    assert len(invs) == 2
    assert invs[0]["party_gstin"] == MH_GSTIN and invs[0]["items"][0]["gst_rate"] == 18
    assert invs[1]["invoice_no"] == "457" and invs[1]["items"][0]["gst_rate"] == 5


# ---------------------------------------------------------------- tally accountant
def test_purchase_voucher_intra_and_inter(ca):
    from agents import tally_accountant
    inv = {"party_name": "ABC Traders", "party_gstin": PARTY_GSTIN, "invoice_no": "X1", "invoice_date": "2026-11-15",
           "taxable_value": 10000, "cgst": 900, "sgst": 900, "igst": 0, "total": 11800, "doc_kind": "purchase",
           "items": [{"taxable": 10000, "gst_rate": 18, "hsn": "9403"}]}
    res = run(tally_accountant.draft_from_invoice(ca["ctx"], inv))
    assert res.ok, res.needs_input
    lines = {l["ledger"]: (l["dr"], l["cr"]) for l in res.data["voucher"]["lines"]}
    assert lines == {"Purchase @18%": (10000, 0), "Input CGST @9%": (900, 0), "Input SGST @9%": (900, 0),
                     "ABC Traders": (0, 11800)}
    inv2 = dict(inv, party_name="Shree Ram Steels", party_gstin=MH_GSTIN, cgst=0, sgst=0, igst=1800)
    res = run(tally_accountant.draft_from_invoice(ca["ctx"], inv2))
    lines = {l["ledger"]: (l["dr"], l["cr"]) for l in res.data["voucher"]["lines"]}
    assert lines == {"Purchase @18%": (10000, 0), "Input IGST @18%": (1800, 0), "Shree Ram Steels": (0, 11800)}


def test_unknown_party_needs_input(ca):
    from agents import tally_accountant
    inv = {"party_name": "Zebra Unknown Co", "party_gstin": PARTY_GSTIN, "invoice_no": "Z1",
           "invoice_date": "2026-11-15", "taxable_value": 1000, "cgst": 90, "sgst": 90, "total": 1180}
    res = run(tally_accountant.draft_from_invoice(ca["ctx"], inv))
    assert not res.ok and res.needs_input and "Zebra" in res.needs_input
    assert "Suspense" not in str(res.data["voucher"]["lines"])
    tally_accountant.remember_ledger(ca["cid"], PARTY_GSTIN, "ABC Traders", "party")
    res = run(tally_accountant.draft_from_invoice(ca["ctx"], inv))
    assert res.ok and res.data["voucher"]["party"] == "ABC Traders"


@pytest.mark.parametrize("text,vtype,dr,cr,amount", [
    ("HDFC se rent 12000", "Payment", "Rent", "HDFC Bank", 12000),
    ("aaj HDFC se office rent 12,000 ki payment", "Payment", "Rent", "HDFC Bank", 12000),
    ("cash se ABC Traders ko 5000 payment", "Payment", "ABC Traders", "Cash", 5000),
    ("XYZ Enterprises se 25000 receipt HDFC mein", "Receipt", "HDFC Bank", "XYZ Enterprises", 25000),
    ("cash 10000 HDFC mein jama", "Contra", "HDFC Bank", "Cash", 10000),
    ("HDFC se 20000 cash nikala", "Contra", "Cash", "HDFC Bank", 20000),
])
def test_command_drafts_no_ai(ca, text, vtype, dr, cr, amount):
    from agents import tally_accountant
    res = run(tally_accountant.draft_from_command(ca["ctx"], text))
    assert res.ok, res.needs_input
    v = res.data["voucher"]
    assert v["voucher_type"] == vtype
    assert [(l["ledger"], l["dr"], l["cr"]) for l in v["lines"]] == [(dr, amount, 0), (cr, 0, amount)]


def test_command_unknown_ledger_asks(ca):
    from agents import tally_accountant
    res = run(tally_accountant.draft_from_command(ca["ctx"], "HDFC se Gadbad Wala 5000"))
    assert not res.ok and res.needs_input
    res = run(tally_accountant.draft_from_command(ca["ctx"], "ABC Traders ko 5000 diya"))
    assert not res.ok and "bank/cash" in res.needs_input
    res = run(tally_accountant.draft_from_command(ca["ctx"], "kuch bhi likh diya"))
    assert not res.ok and res.needs_input


# ---------------------------------------------------------------- checker
def test_checker_rules(ca):
    from agents import checker
    ctx = ca["ctx"]
    good = {"voucher_type": "Payment", "date": "2026-11-20", "lines": [
        {"ledger": "Rent", "dr": 12000, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": 12000}]}
    assert run(checker.check(good, ctx))["passed"]
    bad = {**good, "lines": [{"ledger": "Rent", "dr": 12000, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": 11000}]}
    r = run(checker.check(bad, ctx))
    assert not r["passed"] and any("Dr" in i for i in r["issues"])
    r = run(checker.check({**good, "lines": [{"ledger": "Nope", "dr": 1, "cr": 0},
                                              {"ledger": "HDFC Bank", "dr": 0, "cr": 1}]}, ctx))
    assert any("nahi hai" in i for i in r["issues"])
    r = run(checker.check({**good, "date": "2025-11-20"}, ctx))
    assert any("FY" in i for i in r["issues"])
    wrong_gst = {"voucher_type": "Purchase", "date": "2026-11-15", "gstin": PARTY_GSTIN, "party": "ABC Traders",
                 "lines": [{"ledger": "Purchase @18%", "dr": 10000, "cr": 0},
                           {"ledger": "Input IGST @18%", "dr": 1800, "cr": 0},
                           {"ledger": "ABC Traders", "dr": 0, "cr": 11800}]}
    r = run(checker.check(wrong_gst, ctx))
    assert any("IGST" in i for i in r["issues"])


def test_checker_ai_second_opinion_excludes_maker(ca, monkeypatch):
    from agents import checker
    from core import ai_router
    seen = {}

    async def fake_ask(agent, prompt, **kw):
        seen.update(kw, agent=agent)
        return ai_router.AIResponse(text="{}", model="groq:llama", provider="groq",
                                    data={"ok": False, "issues": ["narration weak"]})
    monkeypatch.setattr(ai_router, "ask", fake_ask)
    good = {"voucher_type": "Payment", "date": "2026-11-20", "lines": [
        {"ledger": "Rent", "dr": 1000, "cr": 0}, {"ledger": "HDFC Bank", "dr": 0, "cr": 1000}]}
    r = run(checker.check(good, ca["ctx"], maker_model="gemini:gemini-2.0-flash"))
    assert seen["agent"] == "checker" and seen["exclude_models"] == ["gemini:gemini-2.0-flash"]
    assert seen["json_mode"] is True
    assert r["passed"] and r["model"] == "groq:llama" and any("AI:" in w for w in r["warnings"])


# ---------------------------------------------------------------- full pipeline
def test_full_pipeline_invoice_to_tally_and_undo(ca, tmp_path):
    from core import approval, pipeline
    from core.db import q, q1
    pdf = make_pdf(tmp_path / "abc_bill.pdf", invoice_lines())
    res = run(pipeline.process_document(ca["ctx"], str(pdf), "application/pdf", source="whatsapp",
                                        sender="919811111111"))
    assert res.ok, (res.text, res.needs_input)
    assert len(res.draft_ids) == 1
    did = res.draft_ids[0]
    d = approval.get_draft(did)
    assert d["status"] == "awaiting_approval" and d["voucher_type"] == "Purchase"
    assert d["amount"] == 11800 and d["checker_result"]["passed"]
    assert q1("SELECT status FROM documents WHERE id=?", (res.data["document_id"],))["status"] == "drafted"
    # owner got notified with approve buttons
    msgs = q("SELECT * FROM messages")
    assert any(str(did) in (m["text"] or "") for m in msgs)
    prev = approval.preview_text(d)
    assert "ABC Traders" in prev and "11,800" in prev and "✅" in prev

    # unauthorised actor cannot approve
    assert not run(approval.approve(did, "918888888888")).ok
    out = run(approval.approve(did, "919999999999"))
    assert out.ok, out.text
    assert "backup" in out.text.lower()
    assert approval.get_draft(did)["status"] == "posted"
    assert len(ca["tally"].posted) == 1
    actions = [r["action"] for r in q("SELECT action FROM audit_log WHERE draft_id=? AND action!='info' ORDER BY id",
                                            (did,))]
    assert "info" in [r["action"] for r in q("SELECT action FROM audit_log WHERE draft_id=?", (did,))]
    assert actions[:4] == ["created", "checked", "approved", "posted"]
    assert q1("SELECT tally_guid FROM audit_log WHERE draft_id=? AND action='posted'", (did,))["tally_guid"]
    assert q1("SELECT status FROM documents WHERE id=?", (res.data["document_id"],))["status"] == "entered"
    # second approval same day: no backup reminder, and posted draft can't be approved again
    assert not run(approval.approve(did, "web")).ok

    # undo needs explicit confirm
    u = run(approval.undo(did, "web"))
    assert u.needs_input and approval.get_draft(did)["status"] == "posted"
    u = run(approval.undo(did, "web", confirm=True))
    assert u.ok, u.text
    assert approval.get_draft(did)["status"] == "undone"
    assert ca["tally"].posted == {}
    assert q1("SELECT * FROM audit_log WHERE draft_id=? AND action='undo'", (did,))

    # same bill again -> duplicate
    pdf2 = make_pdf(tmp_path / "abc_bill_again.pdf", invoice_lines())
    run(pipeline.process_document(ca["ctx"], str(pdf), "application/pdf", source="web", sender="web"))  # undone -> allowed
    res3 = run(pipeline.process_document(ca["ctx"], str(pdf2), "application/pdf", source="web", sender="web"))
    assert not res3.ok and res3.data["duplicate"] and not res3.draft_ids
    assert "Duplicate" in res3.text
    assert q1("SELECT status FROM documents WHERE id=?", (res3.data["document_id"],))["status"] == "duplicate"


def test_pipeline_finds_client_by_gstin(ca, tmp_path):
    from core import pipeline
    pdf = make_pdf(tmp_path / "bill.pdf", invoice_lines(party_gstin=MH_GSTIN, inv_no="MH-9", igst=True))
    ctx = Context(actor="919811111111", channel="whatsapp", client_id=None, is_owner=False)
    from core.db import execute
    execute("UPDATE ledger_map SET ledger=ledger")  # no-op
    from agents.tally_accountant import remember_ledger
    remember_ledger(ca["cid"], MH_GSTIN, "Shree Ram Steels", "party")
    res = run(pipeline.process_document(ctx, str(pdf), "application/pdf", source="whatsapp", sender="919811111111"))
    assert res.ok, (res.text, res.needs_input)
    from core import approval
    v = approval.get_draft(res.draft_ids[0])["voucher"]
    assert {l["ledger"] for l in v["lines"]} == {"Purchase @18%", "Input IGST @18%", "Shree Ram Steels"}


def test_command_pipeline_big_amount_needs_yes(ca):
    from core import approval, pipeline
    res = run(pipeline.process_command_draft(ca["ctx"], "HDFC se rent 1,50,000"))
    assert res.ok, res.text
    did = res.draft_ids[0]
    d = approval.get_draft(did)
    assert d["needs_big_confirm"] == 1
    out = run(approval.approve(did, "web"))
    assert not out.ok and out.needs_input and "YES" in out.needs_input
    assert approval.get_draft(did)["status"] == "awaiting_approval"
    out = run(approval.approve(did, "web", confirm="YES"))
    assert out.ok, out.text
    assert approval.get_draft(did)["status"] == "posted"


def test_expiry(ca):
    from core import approval, pipeline
    from core.db import execute
    res = run(pipeline.process_command_draft(ca["ctx"], "cash se ABC Traders ko 5000 payment"))
    did = res.draft_ids[0]
    past = (datetime.now() - timedelta(hours=1)).replace(microsecond=0).isoformat()
    execute("UPDATE drafts SET expires_at=? WHERE id=?", (past, did))
    out = run(approval.approve(did, "web"))
    assert not out.ok and "expire" in out.text
    assert approval.get_draft(did)["status"] == "expired"
    res2 = run(pipeline.process_command_draft(ca["ctx"], "HDFC se rent 12000"))
    execute("UPDATE drafts SET expires_at=? WHERE id=?", (past, res2.draft_ids[0]))
    assert approval.expire_old() == 1
    assert approval.get_draft(res2.draft_ids[0])["status"] == "expired"


def test_checker_fail_path(ca, monkeypatch):
    from agents import tally_accountant
    from agents.base import AgentResult
    from core import approval, pipeline
    calls = {"n": 0}

    async def bad_maker(ctx, text):
        calls["n"] += 1
        v = {"voucher_type": "Payment", "date": "2026-11-20", "party": None, "narration": "x",
             "lines": [{"ledger": "Rent", "dr": 12000 + calls["n"], "cr": 0},
                       {"ledger": "HDFC Bank", "dr": 0, "cr": 12000}], "unmatched_ledgers": []}
        return AgentResult(data={"voucher": v}, model="gemini:x")
    monkeypatch.setattr(tally_accountant, "draft_from_command", bad_maker)
    res = run(pipeline.process_command_draft(ca["ctx"], "something"))
    assert calls["n"] == 3  # 1 + 2 retries
    assert not res.ok and not res.draft_ids
    did = res.data["draft_id"]
    assert approval.get_draft(did)["status"] == "checker_failed"
    out = run(approval.approve(did, "web"))
    assert not out.ok and "checker" in out.text.lower()
    # owner fixes via edit -> recheck -> awaiting
    v = approval.get_draft(did)["voucher"]
    v["lines"][0]["dr"] = 12000
    approval.update_voucher(did, v, "web")
    assert approval.get_draft(did)["status"] == "draft"
    rr = run(pipeline.recheck_draft(did, "web"))
    assert rr.ok and approval.get_draft(did)["status"] == "awaiting_approval"


def test_company_lock_blocks(ca, monkeypatch):
    from core import approval, pipeline
    res = run(pipeline.process_command_draft(ca["ctx"], "HDFC se rent 12000"))
    did = res.draft_ids[0]

    async def companies():
        return ["Some Other Company"]
    monkeypatch.setattr(ca["tally"], "companies", companies)
    out = run(approval.approve(did, "web"))
    assert not out.ok and "lock" in out.text.lower()
    assert approval.get_draft(did)["status"] == "awaiting_approval"
    assert ca["tally"].posted == {}


def test_reject(ca):
    from core import approval, pipeline
    res = run(pipeline.process_command_draft(ca["ctx"], "HDFC se rent 12000"))
    did = res.draft_ids[0]
    assert approval.reject(did, "web", "galat").ok
    assert approval.get_draft(did)["status"] == "rejected"
    assert approval.list_drafts(status="rejected")[0]["id"] == did


# ---------------------------------------------------------------- bank statement
def test_bank_statement_csv(ca, tmp_path):
    from agents.tally_accountant import remember_ledger
    from core import approval, pipeline
    p = tmp_path / "hdfc_statement_nov.csv"
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Narration", "Chq/Ref No", "Withdrawal Amt", "Deposit Amt", "Closing Balance"])
        w.writerow(["02/11/2026", "NEFT-ABC TRADERS-HDFC0001234", "N123", "5,000.00", "", "100000"])
        w.writerow(["03/11/2026", "ATM CASH WDL GURUGRAM", "", "10000", "", "90000"])
        w.writerow(["04/11/2026", "NEFT CR-XYZ ENTERPRISES-SBIN000", "N456", "", "25000", "115000"])
        w.writerow(["05/11/2026", "SMS CHARGES QTR", "", "17.70", "", "114982.30"])
        w.writerow(["06/11/2026", "UPI-RANDOM PERSON-okaxis", "U789", "1200", "", "113782.30"])
    res = run(pipeline.process_document(ca["ctx"], str(p), "text/csv", source="web", sender="web"))
    assert res.ok, res.text
    assert res.data["bank_ledger"] == "HDFC Bank"
    assert len(res.draft_ids) == 4
    assert [u["narration"] for u in res.data["unmatched"]] == ["UPI-RANDOM PERSON-okaxis"]
    vs = {approval.get_draft(i)["voucher"]["lines"][0]["ledger"]: approval.get_draft(i)["voucher"]
          for i in res.draft_ids}
    assert vs["ABC Traders"]["voucher_type"] == "Payment"
    assert vs["Cash"]["voucher_type"] == "Contra"
    assert vs["Bank Charges"]["lines"][0]["dr"] == 17.7
    rcpt = [v for v in vs.values() if v["voucher_type"] == "Receipt"][0]
    assert rcpt["lines"][1]["ledger"] == "XYZ Enterprises"
    # learn the unknown narration -> next time it maps
    remember_ledger(ca["cid"], "random person", "Office Expenses", "narration")
    p2 = tmp_path / "hdfc_statement_dec.csv"
    p2.write_text("Date,Narration,Withdrawal Amt,Deposit Amt,Balance\n"
                  "07/11/2026,UPI-RANDOM PERSON-okaxis,1200,,1000\n")
    res2 = run(pipeline.process_document(ca["ctx"], str(p2), "text/csv", source="web", sender="web",
                                         kind_hint="bank_statement"))
    assert len(res2.draft_ids) == 1 and res2.data["unmatched"] == []
    assert approval.get_draft(res2.draft_ids[0])["voucher"]["lines"][0]["ledger"] == "Office Expenses"
