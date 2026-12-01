import asyncio
import json
import xml.etree.ElementTree as ET

import httpx
import pytest

from core import ai_router, masking, tally_client
from core.config import cfg
from core.db import execute, q1
from core.tally_client import (DemoTally, TallyClient, build_voucher_xml, get_tally, match_ledger,
                               parse_import_response)


def run(coro):
    return asyncio.run(coro)


VOUCHER = {
    "voucher_type": "Purchase", "date": "2026-11-28", "voucher_no": "INV-2024/123", "party": "ABC Traders",
    "narration": "Being purchase of steel & bolts <bill>",
    "lines": [
        {"ledger": "Purchase @18%", "dr": 10000.0, "cr": 0.0},
        {"ledger": "Input CGST @9%", "dr": 900.0, "cr": 0.0},
        {"ledger": "Input SGST @9%", "dr": 900.0, "cr": 0.0},
        {"ledger": "ABC Traders", "dr": 0.0, "cr": 11800.0},
    ],
}


# ------------------------------------------------------------------ masking

@pytest.mark.parametrize("raw,expected", [
    ("PAN ABCDE1234F hai", "PAN XXXXXX234F hai"),
    ("Aadhaar 1234 5678 9012", "Aadhaar XXXXXXXX9012"),
    ("aadhaar 234567890123", "aadhaar XXXXXXXX0123"),
    ("A/c no 50100234567891 HDFC", "A/c no XXXX7891 HDFC"),
    ("mobile +91 98123 45678", "mobile XXXXXX5678"),
])
def test_mask_sensitive(raw, expected):
    assert masking.mask(raw) == expected


@pytest.mark.parametrize("raw", [
    "GSTIN 06ABCDE1234F1Z5",
    "Total Rs 1,20,000.50 only",
    "Amount 120000000.00",
    "Date 28/11/2026 or 2026-11-28 or 28-11-2026",
    "Invoice INV-2024/123 dated 01.04.2026",
    "IFSC HDFC0001234",
])
def test_mask_untouched(raw):
    assert masking.mask(raw) == raw


def test_mask_obj():
    obj = {"a": ["PAN ABCDE1234F", 5], "b": {"c": "ac 123456789012345"}}
    out = masking.mask_obj(obj)
    assert out == {"a": ["PAN XXXXXX234F", 5], "b": {"c": "ac XXXX2345"}}


# ------------------------------------------------------------------ parse_json_loose

def test_parse_json_loose():
    assert ai_router.parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert ai_router.parse_json_loose('Sure! Here: {"x": [1,2]} thanks') == {"x": [1, 2]}
    assert ai_router.parse_json_loose('result: [1, 2, 3]') == [1, 2, 3]
    with pytest.raises(ValueError):
        ai_router.parse_json_loose("no json here")


# ------------------------------------------------------------------ ai_router

@pytest.fixture
def keys(office):
    office["ai"]["keys"].update(groq="g-key", gemini="gm-key", openrouter="or-key", huggingface="hf-key")
    office["ai"]["chains"]["test_agent"] = ["groq:llama-a", "gemini:gemini-b", "ollama:qwen-c"]
    return office


def test_chain_fallback(keys, monkeypatch):
    calls = []

    async def fake(provider, model, payload):
        calls.append(f"{provider}:{model}")
        if provider == "groq":
            raise RuntimeError("rate limited")
        return '```json\n{"ok": true}\n```'

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    resp = run(ai_router.ask("test_agent", "hello", json_mode=True))
    assert calls == ["groq:llama-a", "gemini:gemini-b"]
    assert resp.model == "gemini:gemini-b" and resp.provider == "gemini"
    assert resp.data == {"ok": True}
    st = {s["provider"]: s for s in ai_router.providers_status()}
    assert st["groq"]["last_error"] and "rate limited" in st["groq"]["last_error"]
    assert st["gemini"]["last_ok"] and st["gemini"]["configured"]


def test_no_keys_unavailable(office, monkeypatch):
    async def fake(provider, model, payload):  # must never be reached
        raise AssertionError("called")

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    with pytest.raises(ai_router.AIUnavailable):
        run(ai_router.ask("office_manager", "hi"))


def test_sensitive_only_ollama(keys, monkeypatch):
    calls = []

    async def fake(provider, model, payload):
        calls.append((provider, payload["prompt"]))
        return "local answer"

    async def up(url):
        return True

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    monkeypatch.setattr(ai_router, "_ollama_up", up)
    resp = run(ai_router.ask("test_agent", "PAN ABCDE1234F", sensitive=True))
    assert calls == [("ollama", "PAN ABCDE1234F")]   # full data to local, unmasked
    assert resp.model == "ollama:qwen-c"


def test_sensitive_without_ollama_unavailable(keys, monkeypatch):
    async def fake(provider, model, payload):
        raise AssertionError("cloud must not be called")

    async def down(url):
        return False

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    monkeypatch.setattr(ai_router, "_ollama_up", down)
    with pytest.raises(ai_router.AIUnavailable):
        run(ai_router.ask("test_agent", "x", sensitive=True))


def test_exclude_models(keys, monkeypatch):
    calls = []

    async def fake(provider, model, payload):
        calls.append(f"{provider}:{model}")
        return "ok"

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    resp = run(ai_router.ask("test_agent", "x", exclude_models=["groq:llama-a"]))
    assert calls == ["gemini:gemini-b"] and resp.model == "gemini:gemini-b"


def test_masking_for_cloud(keys, monkeypatch):
    seen = {}

    async def fake(provider, model, payload):
        seen.update(payload)
        return "ok"

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    run(ai_router.ask("test_agent", "PAN ABCDE1234F a/c 50100234567891 GSTIN 06ABCDE1234F1Z5 amt 1,20,000.50",
                      system="Aadhaar 1234 5678 9012"))
    assert "ABCDE1234F " not in seen["prompt"] and "XXXXXX234F" in seen["prompt"]
    assert "XXXX7891" in seen["prompt"]
    assert "06ABCDE1234F1Z5" in seen["prompt"] and "1,20,000.50" in seen["prompt"]
    assert seen["system"] == "Aadhaar XXXXXXXX9012"
    assert set(seen) >= {"system", "prompt", "json_mode", "images", "audio", "timeout"}


def test_images_skip_non_vision(keys, monkeypatch):
    calls = []

    async def fake(provider, model, payload):
        calls.append(provider)
        return "ok"

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    run(ai_router.ask("test_agent", "read bill", images=[(b"\x89PNG", "image/png")]))
    assert calls == ["gemini"]          # groq skipped for images


def test_bad_json_falls_through(keys, monkeypatch):
    async def fake(provider, model, payload):
        return "not json" if provider == "groq" else '{"v": 2}'

    monkeypatch.setattr(ai_router, "_call_provider", fake)
    resp = run(ai_router.ask("test_agent", "x", json_mode=True))
    assert resp.data == {"v": 2} and resp.provider == "gemini"


# ------------------------------------------------------------------ XML builder

def test_build_voucher_xml():
    xml = build_voucher_xml(VOUCHER, "Sharma & Sons Pvt Ltd", guid="abc-guid")
    root = ET.fromstring(xml)
    assert root.tag == "ENVELOPE"
    assert root.findtext("HEADER/TALLYREQUEST") == "Import Data"
    assert root.findtext("BODY/IMPORTDATA/REQUESTDESC/REPORTNAME") == "Vouchers"
    assert root.findtext("BODY/IMPORTDATA/REQUESTDESC/STATICVARIABLES/SVCURRENTCOMPANY") == "Sharma & Sons Pvt Ltd"
    v = root.find("BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/VOUCHER")
    assert v.get("VCHTYPE") == "Purchase" and v.get("ACTION") == "Create" and v.get("REMOTEID") == "abc-guid"
    assert v.findtext("DATE") == "20261128"
    assert v.findtext("VOUCHERTYPENAME") == "Purchase"
    assert v.findtext("REFERENCE") == "INV-2024/123"
    assert v.findtext("PARTYLEDGERNAME") == "ABC Traders"
    assert v.findtext("NARRATION") == "Being purchase of steel & bolts <bill>"
    entries = v.findall("ALLLEDGERENTRIES.LIST")
    assert len(entries) == 4
    got = {e.findtext("LEDGERNAME"): (e.findtext("ISDEEMEDPOSITIVE"), float(e.findtext("AMOUNT"))) for e in entries}
    assert got["Purchase @18%"] == ("Yes", -10000.0)
    assert got["Input CGST @9%"] == ("Yes", -900.0)
    assert got["ABC Traders"] == ("No", 11800.0)
    assert round(sum(a for _, a in got.values()), 2) == 0


# ------------------------------------------------------------------ match_ledger

def test_match_ledger():
    names = [l["name"] for l in tally_client._seed_ledgers()]
    thr = cfg("app.ledger_match_threshold", 0.8)
    n, s = match_ledger("hdfc", names)
    assert n == "HDFC Bank" and s >= thr
    assert match_ledger("Purchase 18%", names) == ("Purchase @18%", 1.0)
    n, s = match_ledger("abc trader", names)
    assert n == "ABC Traders" and s >= 0.9
    assert match_ledger("bank", names)[1] < 0.8        # ambiguous HDFC/ICICI -> ask user
    assert match_ledger("zomato swiggy", names)[1] < 0.8
    assert match_ledger("x", []) == (None, 0.0)


# ------------------------------------------------------------------ DemoTally

def test_demo_tally_flow(office):
    t = get_tally()
    assert isinstance(t, DemoTally) and get_tally() is t
    execute("INSERT INTO clients(name, tally_company) VALUES(?,?)", ("Sharma", "Sharma & Sons Pvt Ltd"))
    comps = run(t.companies())
    assert comps[0] == "Demo Company" and "Sharma & Sons Pvt Ltd" in comps
    assert run(t.active_company("Sharma & Sons Pvt Ltd")) == "Sharma & Sons Pvt Ltd"
    co = "Sharma & Sons Pvt Ltd"
    leds = run(t.ledgers(co))
    names = {l["name"] for l in leds}
    for need in ("Cash", "HDFC Bank", "ICICI Bank", "Purchase @28%", "Sales @18%", "Input IGST @12%",
                 "Output SGST @2.5%", "TDS Payable 194J", "Shree Ram Steels", "XYZ Enterprises", "Freight Inward"):
        assert need in names
    before = {l["name"]: l["closing"] for l in leds}

    res = run(t.post_voucher(VOUCHER, co))
    assert res["ok"] and res["created"] == 1 and res["guid"] and res["voucher_no"] == "1"
    after = {l["name"]: l["closing"] for l in run(t.ledgers(co))}
    assert after["ABC Traders"] == round(before["ABC Traders"] - 11800, 2)

    vs = run(t.ledger_vouchers(co, "ABC Traders", "2026-04-01", "2027-03-31"))
    assert len(vs) == 1 and vs[0]["cr"] == 11800 and vs[0]["guid"] == res["guid"]
    assert run(t.ledger_vouchers(co, "ABC Traders", "2026-12-01", "2027-03-31")) == []

    bad = dict(VOUCHER, lines=[{"ledger": "Cash", "dr": 100, "cr": 0}, {"ledger": "Rent", "dr": 0, "cr": 90}])
    r = run(t.post_voucher(bad, co))
    assert not r["ok"] and "match" in r["message"]
    bad2 = dict(VOUCHER, lines=[{"ledger": "Nope Ledger", "dr": 100, "cr": 0}, {"ledger": "Cash", "dr": 0, "cr": 100}])
    r = run(t.post_voucher(bad2, co))
    assert not r["ok"] and "Nope Ledger" in r["message"]

    d = run(t.delete_voucher(res["guid"], co, "Purchase", "2026-11-28"))
    assert d["ok"]
    assert run(t.ledger_vouchers(co, "ABC Traders", "2026-04-01", "2027-03-31")) == []
    assert {l["name"]: l["closing"] for l in run(t.ledgers(co))}["ABC Traders"] == before["ABC Traders"]
    assert not run(t.delete_voucher(res["guid"], co, "Purchase", "2026-11-28"))["ok"]


# ------------------------------------------------------------------ real TallyClient with MockTransport

LEDGER_RESP = """<ENVELOPE><BODY><DATA><COLLECTION>
<LEDGER NAME="Cash" RESERVEDNAME=""><PARENT TYPE="String">Cash-in-Hand</PARENT>
<CLOSINGBALANCE TYPE="Amount">-25000.00</CLOSINGBALANCE></LEDGER>
<LEDGER NAME="ABC Traders &amp; Co"><PARENT TYPE="String">Sundry Creditors</PARENT>
<CLOSINGBALANCE TYPE="Amount">11800.00</CLOSINGBALANCE></LEDGER>&#4;
</COLLECTION></DATA></BODY></ENVELOPE>"""

COMPANY_RESP = """<ENVELOPE><BODY><DATA><COLLECTION>
<COMPANY NAME="Sharma &amp; Sons Pvt Ltd"><NAME>Sharma &amp; Sons Pvt Ltd</NAME></COMPANY>
<COMPANY NAME="Demo Co 2"/></COLLECTION></DATA></BODY></ENVELOPE>"""

IMPORT_OK = """<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA><IMPORTRESULT>
<CREATED>1</CREATED><ALTERED>0</ALTERED><DELETED>0</DELETED><LASTVCHID>4521</LASTVCHID><LASTMID>0</LASTMID>
<COMBINED>0</COMBINED><IGNORED>0</IGNORED><ERRORS>0</ERRORS><CANCELLED>0</CANCELLED></IMPORTRESULT></DATA></BODY></ENVELOPE>"""

IMPORT_ERR = """<RESPONSE><CREATED>0</CREATED><ALTERED>0</ALTERED><LASTVCHID>0</LASTVCHID><ERRORS>1</ERRORS>
<LINEERROR>Ledger 'Purchase @18%' does not exist!</LINEERROR></RESPONSE>"""

VCH_RESP = """<ENVELOPE><BODY><DATA><COLLECTION><VOUCHER VCHTYPE="Purchase">
<DATE TYPE="Date">20261128</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME><VOUCHERNUMBER>17</VOUCHERNUMBER>
<GUID>real-guid-17</GUID><NARRATION>Being purchase</NARRATION><PARTYLEDGERNAME>ABC Traders</PARTYLEDGERNAME>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>Purchase @18%</LEDGERNAME><AMOUNT>-10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>ABC Traders</LEDGERNAME><AMOUNT>10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
</VOUCHER></COLLECTION></DATA></BODY></ENVELOPE>"""


def test_parse_import_response():
    ok = parse_import_response(IMPORT_OK)
    assert ok["ok"] and ok["created"] == 1 and ok["last_vch_id"] == "4521"
    err = parse_import_response(IMPORT_ERR)
    assert not err["ok"] and err["errors"] == 1 and "does not exist" in err["message"]


def test_real_client_mock_transport(office):
    office["tally"]["enabled"] = True
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        sent.append(body)
        if "AICACompanies" in body:
            return httpx.Response(200, text=COMPANY_RESP)
        if "AICALedgers" in body:
            return httpx.Response(200, text=LEDGER_RESP)
        if "AICAVchById" in body or "AICAVouchers" in body:
            return httpx.Response(200, text=VCH_RESP)
        if 'ACTION="Delete"' in body:
            return httpx.Response(200, text=IMPORT_OK.replace("<CREATED>1", "<CREATED>0").replace(
                "<DELETED>0", "<DELETED>1"))
        if 'ACTION="Create"' in body:
            return httpx.Response(200, text=IMPORT_ERR if "Bad" in body else IMPORT_OK)
        return httpx.Response(200, text="<RESPONSE>Tally.ERP 9 Server is Running</RESPONSE>")

    t = TallyClient("http://tally:9000", transport=httpx.MockTransport(handler))
    assert run(t.ping())
    assert run(t.companies()) == ["Sharma & Sons Pvt Ltd", "Demo Co 2"]
    assert run(t.active_company("Demo Co 2")) == "Demo Co 2"
    assert run(t.active_company()) == "Sharma & Sons Pvt Ltd"

    leds = run(t.ledgers("Sharma & Sons Pvt Ltd"))
    assert leds == [{"name": "Cash", "parent": "Cash-in-Hand", "closing": 25000.0},
                    {"name": "ABC Traders & Co", "parent": "Sundry Creditors", "closing": -11800.0}]
    row = q1("SELECT payload FROM ledger_cache WHERE company=?", ("Sharma & Sons Pvt Ltd",))
    assert json.loads(row["payload"]) == leds
    n = len(sent)
    run(t.ledgers("Sharma & Sons Pvt Ltd"))          # cached -> no request
    assert len(sent) == n
    run(t.ledgers("Sharma & Sons Pvt Ltd", refresh=True))
    assert len(sent) == n + 1

    res = run(t.post_voucher(VOUCHER, "Sharma & Sons Pvt Ltd"))
    assert res["ok"] and res["created"] == 1 and res["voucher_no"] == "17" and res["guid"] == "real-guid-17"
    assert q1("SELECT * FROM ledger_cache WHERE company=?", ("Sharma & Sons Pvt Ltd",)) is None  # invalidated

    bad = run(t.post_voucher(dict(VOUCHER, narration="Bad"), "Sharma & Sons Pvt Ltd"))
    assert not bad["ok"] and "does not exist" in bad["message"]

    d = run(t.delete_voucher("real-guid-17", "Sharma & Sons Pvt Ltd", "Purchase", "2026-11-28"))
    assert d["ok"]
    assert 'TAGNAME="GUID"' in sent[-1] and 'TAGVALUE="real-guid-17"' in sent[-1]

    vs = run(t.ledger_vouchers("Sharma & Sons Pvt Ltd", "ABC Traders", "2026-04-01", "2027-03-31"))
    assert vs[0]["cr"] == 10000.0 and vs[0]["voucher_no"] == "17" and vs[0]["date"] == "2026-11-28"


def test_real_client_unreachable(office):
    def handler(request):
        raise httpx.ConnectError("refused")

    t = TallyClient("http://tally:9000", transport=httpx.MockTransport(handler))
    assert run(t.ping()) is False
    with pytest.raises(tally_client.TallyError):
        run(t.companies())
    r = run(t.post_voucher(VOUCHER, "X"))
    assert r["ok"] is False and r["guid"] is None
