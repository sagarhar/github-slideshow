"""Staff tasks — assign / list / done / evening report; parse Hinglish commands like
"Ramesh ko Shaktiman ka GST 3B 25 tak" (rule-based first, AI only if rules fail and AI is available).
"""
from __future__ import annotations

import difflib
import re
from datetime import date, datetime, timedelta

from agents.base import AgentResult, Context
from core.db import audit, execute, now_iso, q, q1

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                        "dec"], 1)}


def assign(title: str, assignee: str, deadline: str | None, client_id: int | None = None, created_by: str = "owner",
           assignee_phone: str | None = None) -> int:
    if not assignee_phone and assignee:
        p = q1("SELECT phone FROM parties WHERE role='staff' AND lower(name)=lower(?) LIMIT 1", (assignee,))
        assignee_phone = (p or {}).get("phone")
    tid = execute("INSERT INTO tasks(client_id, title, assignee, assignee_phone, deadline, status, created_by, "
                  "created_at, updated_at) VALUES(?,?,?,?,?, 'open', ?,?,?)",
                  (client_id, title, assignee, assignee_phone, deadline, created_by, now_iso(), now_iso()))
    audit("info", client_id=client_id, actor=created_by, detail={"task_assigned": tid, "title": title,
                                                                  "assignee": assignee, "deadline": deadline})
    return tid


def list_tasks(status: str | None = "open") -> list[dict]:
    sql = "SELECT t.*, c.name AS client_name FROM tasks t LEFT JOIN clients c ON c.id=t.client_id"
    params: list = []
    if status:
        sql += " WHERE t.status=?"
        params.append(status)
    return q(sql + " ORDER BY COALESCE(t.deadline,'9999'), t.id", params)


def done(task_id: int) -> None:
    execute("UPDATE tasks SET status='done', updated_at=? WHERE id=?", (now_iso(), task_id))
    audit("info", actor="owner", detail={"task_done": task_id})


def evening_report(*, today: date | None = None) -> str:
    t = (today or date.today()).isoformat()
    done_today = q("SELECT * FROM tasks WHERE status='done' AND substr(updated_at,1,10)=?", (t,))
    open_ = list_tasks("open")
    overdue = [x for x in open_ if x["deadline"] and x["deadline"] < t]
    lines = [f"🌇 Evening report ({t}): aaj {len(done_today)} task complete, {len(open_)} open, {len(overdue)} overdue."]
    for x in done_today[:10]:
        lines.append(f"✅ {x['assignee'] or '-'}: {x['title']}")
    for x in overdue[:10]:
        lines.append(f"⚠️ {x['assignee'] or '-'}: {x['title']} (deadline {x['deadline']})")
    by: dict[str, int] = {}
    for x in open_:
        by[x["assignee"] or "-"] = by.get(x["assignee"] or "-", 0) + 1
    if by:
        lines.append("Open: " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
    return "\n".join(lines)


def _deadline(spec: str, today: date) -> str | None:
    s = (spec or "").strip().lower()
    if not s:
        return None
    if s in ("aaj", "today"):
        return today.isoformat()
    if s in ("kal", "tomorrow"):
        return (today + timedelta(days=1)).isoformat()
    if s in ("parso", "parson"):
        return (today + timedelta(days=2)).isoformat()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})$", s)
    if m:
        return m.group(1)
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$", s)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else today.year
        y = y + 2000 if y < 100 else y
        try:
            dt = date(y, mo, d)
        except ValueError:
            return None
        if not m.group(3) and dt < today:
            dt = date(y + 1, mo, d)
        return dt.isoformat()
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s*([a-z]{3})?[a-z]*$", s)
    if m:
        d = int(m.group(1))
        mo = _MONTHS.get(m.group(2) or "", None)
        y = today.year
        if mo is None:
            mo = today.month
            if d < today.day:
                y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        try:
            dt = date(y, mo, d)
        except ValueError:
            return None
        if dt < today and m.group(2):
            dt = date(y + 1, mo, d)
        return dt.isoformat()
    return None


_CMD = re.compile(
    r"^\s*(?:task\s*[:\-]?\s*)?(?P<who>[A-Za-z][A-Za-z.]*(?:\s+[A-Za-z][A-Za-z.]*)?)\s+ko\s+(?P<rest>.+?)"
    r"(?:\s+(?:by\s+|tak\s+)?(?P<dl>\d{1,2}(?:st|nd|rd|th)?(?:\s*(?!tak\b|tarikh|tareekh|date\b|by\b)[A-Za-z]{3,9})?|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|"
    r"\d{4}-\d{2}-\d{2}|aaj|kal|parso|today|tomorrow)\s*(?:tarikh|tareekh|date)?\s*(?:tak|by)?)?"
    r"\s*(?:(?:de\s*do|dedo|karna\s*hai|karwa\s*do|assign\s*karo|assign)\s*)?[.!]?\s*$", re.I)


def _find_client(rest: str) -> tuple[int | None, str | None]:
    clients = q("SELECT id, name FROM clients")
    if not clients:
        return None, None
    low = rest.lower()
    for c in sorted(clients, key=lambda c: -len(c["name"])):
        if c["name"].lower() in low:
            return c["id"], c["name"]
    m = re.search(r"([A-Za-z][\w&.]*(?:\s+[A-Za-z][\w&.]*){0,2})\s+(?:ka|ki|ke)\b", rest, re.I)
    if m:
        cand = m.group(1).lower()
        names = {c["name"].lower(): c for c in clients}
        best = difflib.get_close_matches(cand, list(names), n=1, cutoff=0.6)
        if not best:
            first = {c["name"].lower().split()[0]: c for c in clients}
            best_first = difflib.get_close_matches(cand.split()[-1], list(first), n=1, cutoff=0.75)
            if best_first:
                c = first[best_first[0]]
                return c["id"], c["name"]
        if best:
            c = names[best[0]]
            return c["id"], c["name"]
    return None, None


def parse_command(text: str, today: date | None = None) -> dict | None:
    """Rule-based. -> {assignee, title, deadline, client_id, client_name} or None."""
    today = today or date.today()
    m = _CMD.match(text or "")
    if not m:
        return None
    who = m.group("who").strip().title()
    rest = m.group("rest").strip(" ,.")
    rest = re.sub(r"\s+(ka|ki|ke)\s+(task|kaam)\s*(do|de\s*do|dena|assign\s*karo)?$", "", rest, flags=re.I).strip(" ,.")
    dl = _deadline(m.group("dl") or "", today) if m.group("dl") else None
    if not rest:
        return None
    cid, cname = _find_client(rest)
    return {"assignee": who, "title": rest, "deadline": dl, "client_id": cid, "client_name": cname}


async def from_command(ctx: Context, text: str) -> AgentResult:
    parsed = parse_command(text)
    model = None
    if not parsed:
        try:
            from core import ai_router

            r = await ai_router.ask(
                "staff_task",
                f"Today {date.today().isoformat()}. Owner command: {text}\nReturn JSON {{\"assignee\": staff name, "
                "\"title\": task, \"deadline\": YYYY-MM-DD or null, \"client\": client name or null}}",
                json_mode=True)
            d = r.data if isinstance(r.data, dict) else None
            if d and d.get("assignee") and d.get("title"):
                cid, cname = _find_client(f"{d.get('client') or ''} ka {d['title']}")
                parsed = {"assignee": str(d["assignee"]).title(), "title": d["title"],
                          "deadline": d.get("deadline"), "client_id": cid, "client_name": cname}
                model = r.model
        except Exception:  # noqa: BLE001
            parsed = None
    if not parsed:
        return AgentResult(ok=False, agent="staff_task",
                           text="Task samajh nahi aaya.",
                           needs_input="Aise likhein: 'Ramesh ko Shaktiman ka GST 3B 25 tak'")
    cid = parsed["client_id"] or ctx.client_id
    tid = assign(parsed["title"], parsed["assignee"], parsed["deadline"], client_id=cid, created_by=ctx.actor)
    dl = datetime.strptime(parsed["deadline"], "%Y-%m-%d").strftime("%d %b") if parsed["deadline"] else "no deadline"
    return AgentResult(ok=True, agent="staff_task", model=model,
                       text=f"✅ Task #{tid}: {parsed['assignee']} — {parsed['title']} ({dl})",
                       data={"task_id": tid, **parsed, "client_id": cid})
