"""Voice notes -> text (AI transcription) + Hindi/Hinglish amount normalization.

"12 hazaar" -> 12000, "1.2 lakh" -> 120000, "ek lakh bees hazaar" -> 120000. Because "barah hazaar" and
"1.2 lakh" are easily confused in speech, when an amount came from lakh/hazaar words we ask the owner to confirm
("12,000 ya 1,20,000?") before any entry is drafted.
"""
from __future__ import annotations

import re

from agents.base import AgentResult

PROMPT = ("Transcribe Hindi/Hinglish exactly as spoken, in Roman script (Hinglish). Keep numbers and amounts exactly as "
          "said (e.g. '12 hazaar', 'ek lakh bees hazaar'); do not translate or summarize. Output only the transcript.")

UNITS = {
    "ek": 1, "one": 1, "do": 2, "two": 2, "teen": 3, "three": 3, "char": 4, "chaar": 4, "four": 4, "paanch": 5,
    "panch": 5, "five": 5, "chhe": 6, "chhah": 6, "che": 6, "six": 6, "saat": 7, "seven": 7, "aath": 8, "eight": 8,
    "nau": 9, "nine": 9, "das": 10, "ten": 10, "gyarah": 11, "gyaarah": 11, "eleven": 11, "barah": 12, "baarah": 12,
    "twelve": 12, "terah": 13, "thirteen": 13, "chaudah": 14, "fourteen": 14, "pandrah": 15, "fifteen": 15,
    "solah": 16, "sixteen": 16, "satrah": 17, "seventeen": 17, "atharah": 18, "athaarah": 18, "eighteen": 18,
    "unnis": 19, "unees": 19, "nineteen": 19, "bees": 20, "twenty": 20, "pachchis": 25, "pachees": 25, "pachis": 25,
    "tees": 30, "thirty": 30, "chalis": 40, "chaalis": 40, "forty": 40, "pachas": 50, "pachaas": 50, "fifty": 50,
    "sattar": 70, "seventy": 70, "assi": 80, "eighty": 80, "nabbe": 90, "nabbe": 90, "ninety": 90,
    "dedh": 1.5, "dhai": 2.5, "dhaai": 2.5, "sixty": 60,
}
MULT = {"sau": 100, "hundred": 100, "hazaar": 1000, "hazar": 1000, "hajar": 1000, "hajaar": 1000, "thousand": 1000,
        "k": 1000, "lakh": 100000, "lakhs": 100000, "lac": 100000, "lacs": 100000, "crore": 10000000, "cr": 10000000,
        "karod": 10000000, "karor": 10000000}
_SMALL_MULT = {"sau", "hundred"}


def fmt_inr(n: float) -> str:
    from agents.gst_agent import fmt_inr as f

    return f(n)


def _tok_value(tok: str) -> float | None:
    t = tok.lower().replace(",", "")
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return float(t)
    return UNITS.get(t)


def normalize_amounts(text: str) -> tuple[str, list[dict]]:
    """-> (normalized text, [{said, value, alt, unit}]) ; only sequences containing a multiplier word are changed."""
    tokens = re.findall(r"\S+", text or "")
    out: list[str] = []
    found: list[dict] = []
    i = 0
    while i < len(tokens):
        j = i
        seq: list[tuple[str, str]] = []  # (kind, token)
        while j < len(tokens):
            raw = tokens[j]
            core = re.sub(r"^[^\w.]+|[^\w.]+$", "", raw).lower()
            core = core.rstrip(".")
            if core in ("rs", "rupaye", "rupees", "rupay", "₹") and not seq:
                break
            if _tok_value(core) is not None:
                if seq and seq[-1][0] == "num":
                    break  # "paise do 12 hazaar": 'do' is a verb, not part of 12 hazaar
                seq.append(("num", core))
            elif core in MULT:
                if not seq:
                    break
                seq.append(("mult", core))
            elif core in ("aur", "and") and seq and j + 1 < len(tokens) and _tok_value(tokens[j + 1].lower()) is not None:
                seq.append(("skip", core))
            else:
                break
            j += 1
        # trim trailing nums after last multiplier? keep: "12 hazaar 500" -> 12500
        mults = [t for k, t in seq if k == "mult"]
        if not seq or not mults:
            out.append(tokens[i])
            i += 1
            continue
        total = 0.0
        cur = 0.0
        for kind, tok in seq:
            if kind == "num":
                cur += _tok_value(tok) or 0
            elif kind == "mult":
                m = MULT[tok]
                if tok in _SMALL_MULT:
                    cur = (cur or 1) * m
                else:
                    total += (cur or 1) * m
                    cur = 0.0
        value = round(total + cur, 2)
        if value == int(value):
            value = int(value)
        big = [t for t in mults if t not in _SMALL_MULT]
        unit = MULT[big[-1]] if big else 100
        alt = None
        if unit == 1000 and value < 100000:
            alt = value * 10          # "12 hazaar" may have been "1.2 lakh"
        elif unit == 100000:
            alt = value / 10          # "1.2 lakh" may have been "12 hazaar"
        if alt is not None and alt == int(alt):
            alt = int(alt)
        said = " ".join(tokens[i:j])
        trail = re.sub(r"^.*?([^\w.]*)$", r"\1", tokens[j - 1])
        found.append({"said": said, "value": value, "alt": alt, "unit": unit})
        out.append(str(value) + trail)
        i = j
    return " ".join(out), found


async def transcribe(audio: bytes, mime: str) -> AgentResult:
    try:
        from core import ai_router

        resp = await ai_router.ask("voice", PROMPT, audio=(audio, mime or "audio/ogg"))
    except Exception as e:  # noqa: BLE001 — AIUnavailable etc.
        return AgentResult(ok=False, agent="voice", text="",
                           needs_input="Voice note samajh nahi paya (AI offline). Kripya type karke bhejein.",
                           data={"error": str(e)[:200]})
    raw = (resp.text or "").strip().strip('"')
    norm, amounts = normalize_amounts(raw)
    data: dict = {"transcript": raw, "normalized": norm, "amounts": amounts}
    needs = None
    amb = [a for a in amounts if a.get("alt")]
    if amb:
        a = amb[0]
        data["confirm"] = f"{fmt_inr(a['value'])} ya {fmt_inr(a['alt'])}?"
        needs = f"Amount confirm karein: ₹{data['confirm']}"
    return AgentResult(ok=bool(raw), agent="voice", text=norm, data=data, model=resp.model, needs_input=needs)
