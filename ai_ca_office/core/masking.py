"""Masking of sensitive identifiers before any cloud AI call (hard rule 7).

Masked:   PAN (ABCDE1234F -> XXXXXX234F), Aadhaar (12 digits, optionally 4-4-4 spaced -> XXXXXXXX1234),
          bank account numbers (9-18 digits -> XXXX1234), phone numbers (+91 98123 45678 -> XXXXXX5678).
Untouched: GSTIN (PAN embedded inside, no word boundary), amounts with commas/decimals (1,20,000.50),
          dates (28/11/2026, 2026-11-28), invoice numbers containing letters (INV-2024/123, HDFC0001234 IFSC).
Full data goes only to local Ollama.
"""
from __future__ import annotations

import re
from typing import Any

# Not preceded by a letter/digit or joiners that make the digits part of a bigger token
# (amount "1,20,000", invoice "INV-2024/123", decimal ".50").
_PRE = r"(?<![A-Za-z0-9,./\\-])"
# Not followed by digits, letters, "," + digit or "." + digit (amounts / decimals / tokens).
_POST = r"(?![A-Za-z0-9]|[,.]\d|[/\\-]\d)"

_PAN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{5}[0-9]{4}[A-Z])(?![A-Za-z0-9])")
_AADHAAR_SPACED_RE = re.compile(_PRE + r"(\d{4})[ -](\d{4})[ -](\d{4})" + _POST)
_PHONE_RE = re.compile(_PRE + r"(?:\+91[\s-]?|0091[\s-]?|91[\s-])?([6-9]\d{4})[\s-](\d{5})" + _POST)
_PLUS_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\+91[\s-]?|0091[\s-]?|91[\s-])([6-9]\d{9})" + _POST)
_DIGITS_RE = re.compile(_PRE + r"(\d{9,18})" + _POST)


def _mask_pan(m: re.Match) -> str:
    return "XXXXXX" + m.group(1)[-4:]


def _mask_aadhaar_spaced(m: re.Match) -> str:
    return "XXXXXXXX" + m.group(3)


def _mask_phone(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return "XXXXXX" + digits[-4:]


def _mask_digits(m: re.Match) -> str:
    d = m.group(1)
    if len(d) == 12:                       # Aadhaar-like
        return "XXXXXXXX" + d[-4:]
    if len(d) == 10 and d[0] in "6789":    # mobile number
        return "XXXXXX" + d[-4:]
    return "XXXX" + d[-4:]                 # bank account


def mask(text: str) -> str:
    """Return text with PAN / Aadhaar / bank a/c / phone numbers masked."""
    if not text or not isinstance(text, str):
        return text
    out = _PAN_RE.sub(_mask_pan, text)
    out = _AADHAAR_SPACED_RE.sub(_mask_aadhaar_spaced, out)
    out = _PLUS_PHONE_RE.sub(_mask_phone, out)
    out = _PHONE_RE.sub(_mask_phone, out)
    out = _DIGITS_RE.sub(_mask_digits, out)
    return out


def mask_obj(obj: Any) -> Any:
    """Recursive mask for dict / list / tuple / str (other types unchanged)."""
    if isinstance(obj, str):
        return mask(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(mask_obj(v) for v in obj)
    return obj
