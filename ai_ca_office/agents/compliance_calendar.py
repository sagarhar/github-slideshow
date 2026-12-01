"""Compliance calendar — statutory due dates per client per FY (stored in due_dates), alerts, morning summary.

Dates are the standard statutory dates (no extensions). Verify CBDT/CBIC extensions every year.
QRMP option ignored (monthly GSTR-1 / GSTR-3B for everyone).
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from core.db import db, execute, get_setting, now_iso, q, q1

MONTHS_HI = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fy_start(fy: str) -> int:
    return int(str(fy).strip()[:4])


def _next_month(y: int, m: int) -> tuple[int, int]:
    return (y + 1, 1) if m == 12 else (y, m + 1)


def schedule(fy: str, *, audit: bool = False) -> list[tuple[str, str, str]]:
    """[(return_type, period, due_date ISO)] for FY like '2026-27'."""
    s = _fy_start(fy)
    out: list[tuple[str, str, str]] = []
    for i in range(12):
        m = (4 + i - 1) % 12 + 1
        y = s if m >= 4 else s + 1
        period = f"{y}-{m:02d}"
        ny, nm = _next_month(y, m)
        out.append(("GSTR-1", period, date(ny, nm, 11).isoformat()))
        out.append(("GSTR-3B", period, date(ny, nm, 20).isoformat()))
        tds_due = date(ny, 4, 30) if m == 3 else date(ny, nm, 7)
        out.append(("TDS-PAY", period, tds_due.isoformat()))
    quarters = [("Q1", date(s, 7, 31)), ("Q2", date(s, 10, 31)), ("Q3", date(s + 1, 1, 31)), ("Q4", date(s + 1, 5, 31))]
    for qn, d in quarters:
        out.append(("TDS-24Q", f"{qn} {fy}", d.isoformat()))
        out.append(("TDS-26Q", f"{qn} {fy}", d.isoformat()))
    for n, d in enumerate([date(s, 6, 15), date(s, 9, 15), date(s, 12, 15), date(s + 1, 3, 15)], 1):
        out.append(("ADV-TAX", f"Inst{n} {fy}", d.isoformat()))
    ay = f"AY {s + 1}-{(s + 2) % 100:02d}"
    if audit:
        out.append(("TAX-AUDIT", ay, date(s + 1, 9, 30).isoformat()))
        out.append(("ITR", ay, date(s + 1, 10, 31).isoformat()))
    else:
        out.append(("ITR", ay, date(s + 1, 7, 31).isoformat()))
    out.append(("GSTR-9", fy, date(s + 1, 12, 31).isoformat()))
    return out


def generate(client_id: int | None, fy: str, *, audit: bool | None = None) -> int:
    """Insert due dates (UNIQUE ignore). Returns number of new rows. audit=None -> setting 'client_audit:<id>'."""
    if audit is None:
        audit = bool(get_setting(f"client_audit:{client_id}", False))
    conn = db()
    n = 0
    for rt, period, due in schedule(fy, audit=audit):
        cur = conn.execute("INSERT OR IGNORE INTO due_dates(client_id, return_type, period, due_date, status) "
                           "VALUES(?,?,?,?, 'pending')", (client_id, rt, period, due))
        n += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    conn.commit()
    return n


def _today(today: date | str | None) -> date:
    if today is None:
        return date.today()
    if isinstance(today, str):
        return datetime.strptime(today[:10], "%Y-%m-%d").date()
    return today


def upcoming(days: int = 7, client_id: int | None = None, *, today: date | str | None = None,
             include_overdue: bool = False) -> list[dict]:
    t = _today(today)
    hi = (t + timedelta(days=days)).isoformat()
    lo = "0000-00-00" if include_overdue else t.isoformat()
    sql = ("SELECT d.*, c.name AS client_name FROM due_dates d LEFT JOIN clients c ON c.id=d.client_id "
           "WHERE d.status != 'filed' AND d.due_date >= ? AND d.due_date <= ?")
    params: list = [lo, hi]
    if client_id is not None:
        sql += " AND d.client_id=?"
        params.append(client_id)
    sql += " ORDER BY d.due_date, c.name, d.return_type"
    rows = q(sql, params)
    for r in rows:
        r["days_left"] = (datetime.strptime(r["due_date"], "%Y-%m-%d").date() - t).days
        r["overdue"] = r["days_left"] < 0
    return rows


def mark(due_id: int, status: str) -> None:
    if status not in ("pending", "filed", "docs_awaited"):
        raise ValueError("status must be pending | filed | docs_awaited")
    execute("UPDATE due_dates SET status=?, filed_on=? WHERE id=?",
            (status, now_iso()[:10] if status == "filed" else None, due_id))


def alerts_due(*, today: date | str | None = None) -> list[dict]:
    """Pending items due exactly today or 3 days from today."""
    t = _today(today)
    days = (t.isoformat(), (t + timedelta(days=3)).isoformat())
    rows = q("SELECT d.*, c.name AS client_name FROM due_dates d LEFT JOIN clients c ON c.id=d.client_id "
             "WHERE d.status != 'filed' AND d.due_date IN (?,?) ORDER BY d.due_date", days)
    for r in rows:
        r["when"] = "aaj" if r["due_date"] == days[0] else "3 din mein"
    return rows


def _fmt(d: str) -> str:
    dt = datetime.strptime(d, "%Y-%m-%d").date()
    return f"{dt.day} {MONTHS_HI[dt.month]}"


def morning_summary(*, today: date | str | None = None) -> str:
    t = _today(today)
    rows = upcoming(7, today=t, include_overdue=True)
    lines = [f"🌅 Good morning! Aaj aur is hafte kya due hai ({t.day} {MONTHS_HI[t.month]}):"]
    overdue = [r for r in rows if r["overdue"]]
    today_rows = [r for r in rows if r["days_left"] == 0]
    week = [r for r in rows if r["days_left"] > 0]

    def item(r: dict) -> str:
        return f"• {r.get('client_name') or '-'}: {r['return_type']} ({r['period']}) — {_fmt(r['due_date'])}"
    if today_rows:
        lines.append("Aaj due:")
        lines += [item(r) for r in today_rows]
    if week:
        lines.append("Is hafte:")
        lines += [item(r) for r in week[:15]]
        if len(week) > 15:
            lines.append(f"… aur {len(week) - 15}")
    if overdue:
        lines.append(f"⚠️ Overdue (filed mark nahi): {len(overdue)}")
        lines += [item(r) for r in overdue[:5]]
    if not rows:
        lines.append("Is hafte koi due date nahi ✅")
    try:
        pend = q1("SELECT COUNT(*) AS n FROM drafts WHERE status='awaiting_approval'") or {"n": 0}
        if pend["n"]:
            lines.append(f"📝 {pend['n']} entries approval ke liye pending.")
        tasks = q1("SELECT COUNT(*) AS n FROM tasks WHERE status='open'") or {"n": 0}
        if tasks["n"]:
            lines.append(f"👥 Staff ke {tasks['n']} open tasks.")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


def days_in_month(y: int, m: int) -> int:
    return calendar.monthrange(y, m)[1]
