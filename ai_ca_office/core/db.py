"""office.db — SQLite. Saara data laptop par. Shared by every agent.

Use:
    from core.db import db, q, q1, execute, now_iso
    rows = q("SELECT * FROM clients")            # list[dict]
    row  = q1("SELECT * FROM clients WHERE id=?", (1,))  # dict | None
    new_id = execute("INSERT INTO ...", (...))   # lastrowid
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from core.config import data_dir

_local = threading.local()
_db_path: Path | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    gstin TEXT,
    pan TEXT,
    tally_company TEXT,          -- exact company name in Tally
    state TEXT,                  -- e.g. "Haryana"; state code = gstin[:2]
    fy TEXT,                     -- "2026-27"
    whatsapp TEXT,               -- client's own number (optional)
    created_at TEXT
);

-- Parties (vendors/customers/client contacts) jo WhatsApp par bill bhejte hain
CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    name TEXT NOT NULL,
    phone TEXT,                  -- E.164 without '+', e.g. 919812345678
    gstin TEXT,
    pan TEXT,
    role TEXT DEFAULT 'party',   -- party | client_contact | staff
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS ledger_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    pattern TEXT NOT NULL,       -- party name / narration pattern (lowercase)
    ledger TEXT NOT NULL,        -- exact Tally ledger name
    kind TEXT DEFAULT 'party',   -- party | narration | expense
    created_at TEXT,
    UNIQUE(client_id, pattern, kind)
);

CREATE TABLE IF NOT EXISTS ledger_cache (
    client_id INTEGER,
    company TEXT,
    payload TEXT,                -- JSON list of {name, parent, closing}
    fetched_at TEXT,
    PRIMARY KEY(company)
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    month TEXT,                  -- "2026-11"
    kind TEXT,                   -- purchase_bill | sales_bill | bank_statement | gstr2b | other
    file_path TEXT,
    source TEXT,                 -- whatsapp | telegram | web
    sender TEXT,                 -- phone / user id
    extracted TEXT,              -- JSON from Invoice Reader
    status TEXT DEFAULT 'pending', -- pending | extracted | drafted | entered | rejected | duplicate | error
    note TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS pending_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    party_id INTEGER REFERENCES parties(id),
    month TEXT,
    doc_type TEXT,               -- "purchase bills", "bank statement", ...
    status TEXT DEFAULT 'awaited', -- awaited | received
    last_reminder_at TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    document_id INTEGER REFERENCES documents(id),
    voucher_type TEXT,           -- Payment | Receipt | Contra | Journal | Purchase | Sales
    voucher JSON,                -- normalized voucher JSON (see agents/base.py VOUCHER SHAPE)
    xml TEXT,                    -- Tally import XML
    amount REAL,
    maker_model TEXT,
    checker_model TEXT,
    checker_result TEXT,         -- JSON {passed: bool, issues: [..]}
    status TEXT DEFAULT 'draft', -- draft | checker_failed | awaiting_approval | approved | posted | rejected | expired | undone | post_failed
    command TEXT,                -- original user command
    requested_by TEXT,
    needs_big_confirm INTEGER DEFAULT 0,
    big_confirmed INTEGER DEFAULT 0,
    expires_at TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER,
    client_id INTEGER,
    action TEXT,                 -- created | checked | approved | rejected | posted | post_failed | undo | expired | edited | info
    actor TEXT,                  -- who (phone / web / system)
    model TEXT,
    tally_voucher_no TEXT,
    tally_guid TEXT,
    detail TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER,
    title TEXT NOT NULL,
    assignee TEXT,               -- staff name
    assignee_phone TEXT,
    deadline TEXT,               -- YYYY-MM-DD
    status TEXT DEFAULT 'open',  -- open | done | cancelled
    created_by TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS due_dates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER REFERENCES clients(id),
    return_type TEXT,            -- GSTR-1 | GSTR-3B | TDS-24Q | TDS-26Q | ADV-TAX | ITR ...
    period TEXT,                 -- "2026-11" / "Q3 2026-27"
    due_date TEXT,               -- YYYY-MM-DD
    status TEXT DEFAULT 'pending', -- pending | filed | docs_awaited
    filed_on TEXT,
    UNIQUE(client_id, return_type, period)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT,                -- web | whatsapp | telegram
    direction TEXT,              -- in | out
    peer TEXT,                   -- phone / user id / 'web'
    text TEXT,
    meta TEXT,                   -- JSON (buttons, file, draft_id ...)
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE,
    body TEXT,                   -- with {party} {month} {docs} placeholders
    approved INTEGER DEFAULT 0
);
"""


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def set_db_path(path: str | Path | None) -> None:
    """Tests: set_db_path(tmp/'t.db'). Resets thread connection."""
    global _db_path
    _db_path = Path(path) if path else None
    if getattr(_local, "conn", None) is not None:
        _local.conn.close()
        _local.conn = None
    _local.path = None
    init_db()


def _path() -> Path:
    return _db_path or (data_dir() / "office.db")


def db() -> sqlite3.Connection:
    p = _path()
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "path", None) != p:
        conn = sqlite3.connect(p, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
        _local.path = p
    return conn


def init_db() -> None:
    db().executescript(SCHEMA)
    db().commit()


def q(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    return [dict(r) for r in db().execute(sql, tuple(params)).fetchall()]


def q1(sql: str, params: Iterable[Any] = ()) -> dict | None:
    r = db().execute(sql, tuple(params)).fetchone()
    return dict(r) if r else None


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    cur = db().execute(sql, tuple(params))
    db().commit()
    return cur.lastrowid


def get_setting(key: str, default: Any = None) -> Any:
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(r["value"]) if r else default


def set_setting(key: str, value: Any) -> None:
    execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)))


def audit(action: str, *, draft_id: int | None = None, client_id: int | None = None, actor: str = "system",
          model: str | None = None, voucher_no: str | None = None, guid: str | None = None, detail: Any = None) -> int:
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, default=str)
    return execute(
        "INSERT INTO audit_log(draft_id,client_id,action,actor,model,tally_voucher_no,tally_guid,detail,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (draft_id, client_id, action, actor, model, voucher_no, guid, detail, now_iso()))
