# AI CA Office — Module Contracts (source of truth for every builder agent)

Blueprint v2 ("AI Office") + changes requested by owner:
* **WhatsApp is the main channel** — parties/clients send bills on WhatsApp; owner commands + approves on WhatsApp too.
  Telegram remains optional.
* **Installable app on PC and phone** — FastAPI server on the Windows laptop serves a **PWA** (installable from
  Chrome/Edge on PC and "Add to Home screen" on Android/iPhone). Phone reaches laptop on LAN or through a
  Cloudflare tunnel (HTTPS, also used as WhatsApp webhook URL).

Python 3.10+, run from inside `ai_ca_office/` (imports are `from core.db import q`, `from agents.base import ...`).
Libraries allowed: fastapi, uvicorn, httpx, pyyaml, pdfplumber, openpyxl, python-multipart, pandas (optional,
avoid if openpyxl is enough), stdlib. **Every external call (AI, Tally, WhatsApp) must be mockable and the whole app
must run with ZERO API keys and NO Tally** (demo mode) — rule-based fallbacks where AI is unavailable.

## Hard rules (code, not prompt)
1. No Tally create/alter/delete without owner approval (`core/approval.approve`). Approval expires after
   `app.approval_expiry_hours` (24h).
2. Only owner numbers (`whatsapp.owner_numbers`), telegram `allowed_user_ids`, or web session with PIN can command/approve.
   Others (parties) can only *send documents/messages* that go to Party Follow-up.
3. Maker ≠ Checker model. Checker failure → back to maker (max 2 retries) → still fail → status `checker_failed`,
   owner is told briefly but cannot approve it.
4. amount > `app.big_amount_limit` → `needs_big_confirm=1`; approve requires `confirm="YES"`.
5. Audit log for everything (`core.db.audit`).
6. Undo: posted voucher GUID saved; undo needs explicit confirm.
7. Masking: PAN/Aadhaar/bank a/c masked before any cloud AI (`core.masking`), full data only to Ollama.
8. Company lock: before post, active Tally company must equal client.tally_company else block.
9. Totals/tax/reco differences computed in Python only.
10. Backup reminder before first posting of the day.

## Already written (do not rewrite, you may add small helpers at the bottom)
* `core/config.py` — `load_config()`, `cfg("a.b", default)`, `set_config(dict)`, `data_dir()`, `BASE_DIR`.
* `core/db.py` — schema + `db() q() q1() execute() now_iso() audit() get_setting() set_setting() set_db_path() init_db()`.
* `agents/base.py` — `Context`, `AgentResult`, `r2()`, VOUCHER SHAPE docstring.
* `config.example.yaml`.

## core/ai_router.py  (builder: CORE)
```python
class AIUnavailable(Exception): ...
@dataclass
class AIResponse: text: str; model: str; provider: str; data: Any | None  # data = parsed JSON when json_mode
async def ask(agent: str, prompt: str, *, system: str = "", json_mode: bool = False,
              images: list[tuple[bytes, str]] | None = None,   # (bytes, mime)
              audio: tuple[bytes, str] | None = None,
              sensitive: bool = False,        # True -> only ollama (local)
              exclude_models: list[str] | None = None,  # checker passes maker's model here
              timeout: float = 60) -> AIResponse        # raises AIUnavailable if whole chain fails / no keys
def providers_status() -> list[dict]   # [{provider, configured: bool, last_ok: iso|None, last_error: str|None}]
def parse_json_loose(text: str) -> Any  # strips ```json fences, finds first {...} or [...]
```
Chain from `cfg("ai.chains.<agent>")`, items `"provider:model"`. Providers: groq (OpenAI-compatible),
gemini (generativelanguage REST, supports images/audio inline_data), openrouter (OpenAI-compatible),
huggingface (router.huggingface.co OpenAI-compatible), ollama (`/api/chat`). Skip providers without key
(ollama: skip if not reachable, 2s connect timeout). Mask prompt with `core.masking.mask` for non-ollama when
`ai.mask_for_cloud`. Tests can monkeypatch `ai_router._call_provider` (async (provider, model, payload) -> str).

## core/masking.py  (builder: CORE)
`mask(text) -> str` (PAN `ABCDE1234F` → `XXXXXX234F`-style keep last 4, Aadhaar 12 digits → `XXXXXXXX1234`,
bank a/c 9-18 digits → `XXXX` + last4; must NOT mask GSTIN, amounts with commas/decimals, dates, invoice numbers
that contain letters, phone numbers are masked too), `mask_obj(obj)` recursive for dict/list/str.

## core/tally_client.py  (builder: CORE)
```python
class TallyError(Exception): ...
class TallyClient:                       # async, httpx to cfg("tally.url")
    async def ping(self) -> bool
    async def companies(self) -> list[str]
    async def active_company(self) -> str | None        # currently loaded/first company
    async def ledgers(self, company: str, refresh: bool = False) -> list[dict]  # [{name,parent,closing}]; cached in ledger_cache for app.ledger_cache_minutes
    async def post_voucher(self, voucher: dict, company: str) -> dict  # {ok, created:int, errors:int, voucher_no, guid, message}
    async def delete_voucher(self, guid: str, company: str, voucher_type: str, date: str) -> dict  # {ok, message}
    async def ledger_vouchers(self, company: str, ledger: str, from_date: str, to_date: str) -> list[dict]
class DemoTally(TallyClient)            # in-memory, used when tally.enabled is false; seeded with realistic ledgers
                                        # (Cash, HDFC Bank, Purchase @18%, Input CGST @9% ..., Sundry parties), persists posted vouchers in memory
def get_tally() -> TallyClient          # DemoTally when cfg("tally.enabled") is false
def build_voucher_xml(voucher: dict, company: str) -> str   # Tally Prime import XML (ENVELOPE/IMPORTDATA/VOUCHER, ALLLEDGERENTRIES.LIST, ISDEEMEDPOSITIVE, Dr amounts negative per Tally convention), escape XML
def match_ledger(name: str, ledgers: list[str]) -> tuple[str | None, float]  # difflib+token fuzzy, 0..1
```

## core/approval.py  (builder: ENTRIES)
```python
def create_draft(ctx: Context, voucher: dict, *, document_id=None, command="", maker_model=None) -> int   # status 'draft', computes amount (sum dr), expires_at, needs_big_confirm
def set_checker_result(draft_id, result: dict, checker_model: str | None) -> None   # passed -> 'awaiting_approval' else 'checker_failed'
def update_voucher(draft_id, voucher: dict, actor: str) -> None                     # edit -> back to 'draft', audit 'edited'
async def approve(draft_id: int, actor: str, confirm: str | None = None) -> AgentResult   # all hard rules; posts via get_tally(); saves guid/voucher_no; audit
def reject(draft_id: int, actor: str, reason: str = "") -> AgentResult
async def undo(draft_id: int, actor: str, confirm: bool = False) -> AgentResult         # confirm False -> returns needs_input question
def expire_old() -> int
def get_draft(draft_id) -> dict | None   # voucher/checker_result decoded to dict
def list_drafts(status: str | None = None, client_id: int | None = None, limit=100) -> list[dict]
def preview_text(draft: dict) -> str      # short WhatsApp-friendly preview: client, type, party, lines Dr/Cr, total, checker ✅/❌
def backup_reminder_due() -> bool         # True if no posting yet today (and mark shown)
```

## Agents (each file exposes module-level async functions; all return AgentResult unless stated)
ENTRIES builder:
* `agents/invoice_reader.py`: `async extract(path: str, mime: str, ctx) -> AgentResult` data={"invoice": {...}, "uncertain": [field,...]}.
  Invoice dict: party_name, party_gstin, invoice_no, invoice_date (ISO), place_of_supply, items[{desc,hsn,qty,rate,taxable,gst_rate}],
  taxable_value, cgst, sgst, igst, cess, total, buyer_gstin, doc_kind ("purchase"/"sales" vs client gstin).
  PDF via pdfplumber text (+regex fallback parser works without AI), image via vision AI, xlsx via openpyxl.
  `validate_gstin(g) -> bool` (checksum), `is_duplicate(client_id, party_gstin_or_name, invoice_no) -> bool`.
* `agents/tally_accountant.py`: `async draft_from_invoice(ctx, invoice: dict) -> AgentResult` (data={"voucher"}),
  `async draft_from_command(ctx, text: str) -> AgentResult` (e.g. "HDFC se rent 12000" → Payment), uses ledger_map +
  `match_ledger`; below threshold → `needs_input` asking for ledger (never Suspense). `def remember_ledger(client_id, pattern, ledger, kind)`.
  GST split: intra-state (party state == client state) CGST+SGST else IGST. Uses skills/*.md as prompt rules.
* `agents/checker.py`: `async check(voucher: dict, ctx, maker_model: str | None = None) -> dict`
  {"passed": bool, "issues": [str], "model": str|None}. Rule checks in code: Dr==Cr, ledgers exist, GST rate vs HSN plausibility,
  IGST vs CGST+SGST by state, date within client FY, duplicate voucher, TDS applicability hint (via tds_agent.suggest).
  Optional AI second opinion with `exclude_models=[maker_model]`; AI unavailable → rules only.
* `agents/bank_statement.py`: `async process(ctx, path: str, mime: str) -> AgentResult` CSV/XLSX/PDF rows → narration mapping via ledger_map
  → Payment/Receipt/Contra drafts (via approval.create_draft + checker) + data={"unmatched": [...]}.
* `core/pipeline.py`: `async process_document(ctx, path, mime, *, source, sender, kind_hint=None) -> AgentResult` — save documents row,
  detect kind (bank statement vs bill vs 2B), invoice_reader → duplicate check → gst_agent.itc_check → tds_agent.suggest →
  tally_accountant → checker loop → status awaiting_approval → returns AgentResult with draft_ids.
  `async process_command_draft(ctx, text) -> AgentResult` same maker→checker loop for typed/voice commands.

TAX/OFFICE builder:
* `agents/gst_agent.py`: `def itc_check(invoice: dict) -> dict` {eligible: bool, reason, section} (17(5) blocked list: motor vehicle, food,
  club, personal etc.), `def is_rcm(invoice) -> bool`, `async reco_2b(client_id, month, gstr2b_path) -> AgentResult` (2B JSON/Excel vs
  purchase drafts/documents of that month; Excel in data/clients/<client>/<FY>/<month>/reco_*.xlsx with sheets Matched, Books-not-2B,
  2B-not-Books, Amount-diff; summary text "₹12,400 ITC 2B mein nahi — 5 parties"), `async answer(ctx, question) -> AgentResult` (law Q with section, "verify karein").
* `agents/tds_agent.py`: rate table from `skills/tds_rates_2026-27.md` (parse markdown table) ; `def suggest(voucher_or_payment: dict, client_id=None) -> dict|None`
  {section, rate, amount, reason} with thresholds (194C 30k single/1L agg, 194J 30k, 194I rent 50k/month (FY26-27 limit), 194Q 50L...),
  `def check_40a3(amount, mode) -> str|None`, `async match_26as(client_id, path) -> AgentResult`.
* `agents/compliance_calendar.py`: `def generate(client_id, fy) -> int` (GSTR-1 11th, GSTR-3B 20th, TDS returns quarterly, adv tax 15 Jun/Sep/Dec/Mar,
  ITR 31 Jul / 31 Oct audit), `def upcoming(days=7, client_id=None) -> list[dict]`, `def mark(due_id, status) -> None`, `def morning_summary() -> str`,
  `def alerts_due() -> list[dict]` (3 days before + on day).
* `agents/party_followup.py`: `async on_incoming(phone: str, text: str | None, file_path: str | None, mime: str | None) -> AgentResult`
  (unknown/party sender: file → pipeline.process_document with ctx.is_owner False, marks pending_docs received; text request → classify and
  tell owner "party ko kya chahiye"), `def pending_list(client_id=None) -> list[dict]`, `def reminder_drafts() -> list[dict]` ({party, phone, text}
  using only `templates.approved=1`), `def add_pending(client_id, party_id, month, doc_type)`.
* `agents/staff_task.py`: `def assign(title, assignee, deadline, client_id=None, created_by="owner", assignee_phone=None) -> int`,
  `def list_tasks(status="open") -> list[dict]`, `def done(task_id) -> None`, `def evening_report() -> str`, `async from_command(ctx, text) -> AgentResult`.
* `agents/voice.py`: `async transcribe(audio: bytes, mime: str) -> AgentResult` (text in .text; data={"confirm": "12,000 ya 1,20,000?"} when amounts ambiguous).
* `agents/mis_reports.py`: `async report(ctx, kind: str, **kw) -> AgentResult` kinds: balances (cash/bank), outstanding (debtors/creditors top 10),
  ledger (name, from, to), ledgers (list with closing), monthly (sales/purchase by month). Writes Excel to data/reports/, returns path in files.
  Numbers from code; AI only for 1-2 line summary (optional).

SERVER builder:
* `agents/office_manager.py`: `async handle(ctx: Context, text: str | None = None, file_path: str | None = None, mime: str | None = None,
  audio: tuple[bytes,str] | None = None) -> AgentResult`. Slash commands (`/client <naam>`, `/ledgers`, `/pending`, `/undo <id>`, `/reco <client> <month>`,
  `/docs <client>`, `/due`, `/tasks`, `/ai`, `/log`, `/help`, `approve <id>`, `reject <id>`, `YES <id>`) parsed in code; free text → AI intent
  classification (fallback: keyword rules) → routes to agents. Client unclear → ask, never guess. Active client per actor stored via set_setting(f"active_client:{actor}").
* `core/notify.py`: `register_sender(channel, async fn(peer, text, buttons: list[dict]|None, file_path|None))`,
  `async notify_owner(text, *, draft_id=None, file_path=None)` → stores in messages table (channel 'web', direction out) + sends to every
  owner on enabled channels; buttons for draft approval: [{"id": f"approve:{id}", "title": "✅ Approve"}, {"id": f"reject:{id}", "title": "❌ Reject"}, {"id": f"edit:{id}", "title": "✏️ Edit"}].
  `async send(channel, peer, text, buttons=None, file_path=None)`; `def log_message(channel, direction, peer, text, meta=None) -> int`.
* `channels/whatsapp.py`: Meta WhatsApp Cloud API v21.0. Webhook GET verify (hub.mode/hub.verify_token/hub.challenge), POST receive
  (verify X-Hub-Signature-256 with app_secret if set), message types text/document/image/audio/interactive(button_reply). Download media
  (GET /{media_id} → url → bytes with bearer), save to data/clients/<client or _inbox>/<FY>/<month>/. Owner number → office_manager.handle;
  other numbers → party_followup.on_incoming. Send text, interactive reply buttons (max 3, title ≤20 chars), document upload. Mark as read.
  `router` = FastAPI APIRouter mounted at /webhook/whatsapp.
* `channels/telegram.py`: optional long-polling bot (httpx), same routing, inline keyboard buttons; started only if telegram.enabled.
* `core/auth.py`: PIN login → random token stored in settings (`web_tokens`), FastAPI dependency `require_auth` reading `X-Auth-Token` header or `token` query.
* `core/scheduler.py`: asyncio loop: every 15 min expire_old + ledger cache refresh; 9:00 morning summary (due dates + pending drafts + backup reminder);
  19:00 evening task report; compliance alerts; party reminder drafts to owner for approval (never auto-send to party without approved template).
* `server.py`: FastAPI `app`; serves `web/static` at `/` (index.html, manifest.webmanifest, sw.js with correct content-type and no-cache for sw.js).
  `main.py`: init_db, start uvicorn (host/port from config) + telegram polling + scheduler; prints LAN URL + QR hint.

### REST API (all JSON, prefix /api, auth header `X-Auth-Token` except /api/login, /api/health)
| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | /api/health | | {ok, version, demo_mode} |
| POST | /api/login | {pin} | {token} / 401 |
| GET | /api/dashboard | | {pending_drafts:int, checker_failed:int, due_week:[due], open_tasks:int, docs_today:int, tally:{ok, company, demo}, ai:[providers_status], active_client:{...}|null, backup_reminder:bool} |
| GET | /api/clients | | [client] |
| POST | /api/clients | {name,gstin,pan,tally_company,state,fy,whatsapp} | client |
| PUT | /api/clients/{id} | same | client |
| POST | /api/clients/{id}/activate | | {ok} (active client for actor "web") |
| GET | /api/parties | ?client_id | [party] |
| POST | /api/parties | {client_id,name,phone,gstin,pan,role} | party |
| DELETE | /api/parties/{id} | | {ok} |
| GET | /api/drafts | ?status&client_id | [draft] (voucher, checker_result decoded; client_name) |
| GET | /api/drafts/{id} | | draft + preview_text |
| PUT | /api/drafts/{id} | {voucher} | AgentResult (re-checked) |
| POST | /api/drafts/{id}/approve | {confirm?} | AgentResult |
| POST | /api/drafts/{id}/reject | {reason?} | AgentResult |
| POST | /api/drafts/{id}/undo | {confirm: bool} | AgentResult |
| POST | /api/chat | {text} | AgentResult |
| POST | /api/upload | multipart file, client_id?, kind? | AgentResult |
| POST | /api/voice | multipart audio | AgentResult (text = transcript + handled reply in data.reply) |
| GET | /api/messages | ?since_id&limit | [message] (all channels, newest last) |
| GET | /api/documents | ?client_id&status | [document] |
| GET | /api/ledgers | ?client_id&refresh | {company, ledgers:[{name,parent,closing}]} |
| GET | /api/ledger-map | ?client_id | [map rows] ; POST {client_id,pattern,ledger,kind}; DELETE /api/ledger-map/{id} |
| GET | /api/due | ?days=30&client_id | [due] ; POST /api/due/generate {client_id, fy}; POST /api/due/{id} {status} |
| GET | /api/tasks | ?status | [task] ; POST {title,assignee,assignee_phone,deadline,client_id}; POST /api/tasks/{id}/done |
| GET | /api/pending-docs | ?client_id | [row]; POST {client_id,party_id,month,doc_type} |
| GET | /api/reminders | | reminder drafts; POST /api/reminders/send {party_id, text} (owner-approved send via WhatsApp) |
| GET | /api/templates | | [template]; POST {name, body, approved} |
| GET | /api/log | ?date=YYYY-MM-DD | [audit rows] ; GET /api/log/export → xlsx file |
| GET | /api/reports/{kind} | ?client_id&ledger&from&to | AgentResult (files → /api/files?path=) |
| POST | /api/reco | multipart file, client_id, month | AgentResult |
| GET | /api/files | ?path (must be inside data_dir) | file download |
| GET | /api/ai/status | | providers_status() |
| GET | /api/settings | | non-secret config view + which keys set (bool) |
| PUT | /api/settings | partial config dict | writes config.yaml (merge), reload | 

Draft JSON: {id, client_id, client_name, document_id, voucher_type, voucher{..}, amount, status, checker_result{passed,issues}, maker_model,
checker_model, needs_big_confirm, big_confirmed, expires_at, created_at, command, preview}
Message JSON: {id, channel, direction, peer, text, meta{draft_id?, buttons?, file?}, created_at}

### Tests
pytest in `tests/`, run `cd ai_ca_office && python -m pytest -q`. Use `tmp_path` + `core.db.set_db_path`, `set_config` with
`tally.enabled=false`, monkeypatch AI. Shared fixture `office` in `tests/conftest.py` (already written: temp db + demo config, AI disabled by default).
Don't edit conftest.py; add extra fixtures inside your own test files. Name test files after your module (test_<module>.py).
