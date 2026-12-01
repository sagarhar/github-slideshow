"""Shared types for all agents.

VOUCHER SHAPE (normalized, every maker produces this; Checker + tally_client consume it):
{
  "voucher_type": "Purchase",          # Payment|Receipt|Contra|Journal|Purchase|Sales
  "date": "2026-11-28",                # ISO
  "voucher_no": "INV-123",             # party invoice no / reference (optional)
  "party": "ABC Traders",              # party ledger (exact Tally name) or null
  "narration": "Being purchase ...",
  "gstin": "06ABCDE1234F1Z5",          # party gstin (optional)
  "place_of_supply": "06",             # state code (optional)
  "lines": [                           # Dr positive, Cr negative is NOT used; use "dr"/"cr"
    {"ledger": "Purchase @18%", "dr": 10000.0, "cr": 0.0},
    {"ledger": "Input CGST @9%", "dr": 900.0, "cr": 0.0},
    {"ledger": "Input SGST @9%", "dr": 900.0, "cr": 0.0},
    {"ledger": "ABC Traders", "dr": 0.0, "cr": 11800.0}
  ],
  "items": [ {"hsn": "8471", "desc": "...", "qty": 1, "rate": 10000, "taxable": 10000, "gst_rate": 18} ],
  "tds": {"section": "194C", "rate": 1.0, "amount": 100.0} | null,
  "unmatched_ledgers": ["..."]          # ledgers not found in Tally (>= threshold match) -> ask user
}
Totals are ALWAYS computed in Python (round to 2 dp), never trusted from the AI.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Context:
    """Who is asking and in which client."""
    actor: str = "web"                  # phone number / telegram id / "web"
    channel: str = "web"                # web | whatsapp | telegram
    client_id: int | None = None        # active client
    is_owner: bool = True               # owner (CA) vs party/staff
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResult:
    ok: bool = True
    text: str = ""                                   # short human message (Hinglish OK)
    data: dict[str, Any] = field(default_factory=dict)
    draft_ids: list[int] = field(default_factory=list)   # drafts awaiting approval created by this step
    files: list[str] = field(default_factory=list)       # generated files (Excel etc.), absolute paths
    needs_input: str | None = None                   # question to ask user (client unclear, new ledger ...)
    model: str | None = None                         # model used
    agent: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "text": self.text, "data": self.data, "draft_ids": self.draft_ids,
            "files": self.files, "needs_input": self.needs_input, "model": self.model, "agent": self.agent,
        }


def r2(x: Any) -> float:
    try:
        return round(float(x or 0) + 0.0, 2)
    except (TypeError, ValueError):
        return 0.0
