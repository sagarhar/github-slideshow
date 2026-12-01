"""Background scheduler (asyncio, no extra libs).

* every 15 min: approval.expire_old() + Tally ledger cache refresh
* 09:00 morning summary (due dates + pending drafts + backup reminder) + compliance alerts
* 10:00 party reminder drafts -> owner for approval (never auto-sent to parties)
* 19:00 evening staff task report
Each daily job runs once per day (tracked in settings "sched:<job>"), also if the laptop was off at that time
(runs on first tick after the hour, same day).
"""
from __future__ import annotations

import asyncio
import importlib
import logging
from datetime import datetime

from core.db import get_setting, q, set_setting

log = logging.getLogger("scheduler")
TICK_SECONDS = 60
_last_15: datetime | None = None


def _mod(name: str):
    return importlib.import_module(name)


async def _notify(text: str, **kw) -> None:
    from core import notify
    await notify.notify_owner(text, **kw)


def _due_today(job: str, hour: int, now: datetime) -> bool:
    if now.hour < hour:
        return False
    return get_setting(f"sched:{job}") != now.date().isoformat()


def _mark(job: str, now: datetime) -> None:
    set_setting(f"sched:{job}", now.date().isoformat())


async def every_15_min() -> None:
    try:
        n = _mod("core.approval").expire_old()
        if n:
            log.info("expired %s drafts", n)
    except Exception as e:  # noqa: BLE001
        log.warning("expire_old failed: %s", e)
    try:
        tally = _mod("core.tally_client").get_tally()
        if await tally.ping():
            for c in q("SELECT DISTINCT tally_company FROM clients WHERE tally_company IS NOT NULL AND tally_company!=''"):
                try:
                    await tally.ledgers(c["tally_company"], refresh=True)
                except Exception as e:  # noqa: BLE001
                    log.debug("ledger refresh %s: %s", c["tally_company"], e)
    except Exception as e:  # noqa: BLE001
        log.debug("tally refresh skipped: %s", e)


def morning_text() -> str:
    parts = ["🌅 Good morning!"]
    try:
        parts.append(_mod("agents.compliance_calendar").morning_summary())
    except Exception as e:  # noqa: BLE001
        log.debug("morning_summary: %s", e)
    pend = q("SELECT COUNT(*) n FROM drafts WHERE status='awaiting_approval'")[0]["n"]
    failed = q("SELECT COUNT(*) n FROM drafts WHERE status='checker_failed'")[0]["n"]
    if pend or failed:
        parts.append(f"⏳ {pend} drafts approval ke liye" + (f", ❌ {failed} checker failed" if failed else ""))
    parts.append("💾 Aaj posting se pehle Tally backup le lijiye.")
    return "\n".join(p for p in parts if p)


async def morning() -> None:
    await _notify(morning_text())
    try:
        for a in _mod("agents.compliance_calendar").alerts_due() or []:
            txt = a.get("text") or (f"⚠️ {a.get('client_name') or ''}: {a.get('return_type')} {a.get('period') or ''} "
                                          f"due {a.get('due_date')} ({a.get('when') or ''})")
            await _notify(txt)
    except Exception as e:  # noqa: BLE001
        log.debug("alerts_due: %s", e)


async def party_reminders() -> None:
    try:
        drafts = _mod("agents.party_followup").reminder_drafts() or []
    except Exception as e:  # noqa: BLE001
        log.debug("reminder_drafts: %s", e)
        return
    if not drafts:
        return
    lines = [f"• {d.get('party')} ({d.get('phone')}): {str(d.get('text'))[:80]}" for d in drafts[:15]]
    await _notify(f"📨 {len(drafts)} party reminders ready — app → Reminders mein dekh kar bhejein:\n" + "\n".join(lines))


async def evening() -> None:
    try:
        txt = _mod("agents.staff_task").evening_report()
    except Exception as e:  # noqa: BLE001
        log.debug("evening_report: %s", e)
        return
    if txt:
        await _notify(txt)


async def tick(now: datetime | None = None) -> list[str]:
    """One scheduler pass. Returns names of jobs run (for tests)."""
    global _last_15
    now = now or datetime.now()
    ran: list[str] = []
    if _last_15 is None or (now - _last_15).total_seconds() >= 15 * 60:
        _last_15 = now
        await every_15_min()
        ran.append("15min")
    for job, hour, fn in (("morning", 9, morning), ("reminders", 10, party_reminders), ("evening", 19, evening)):
        if _due_today(job, hour, now):
            _mark(job, now)
            try:
                await fn()
                ran.append(job)
            except Exception as e:  # noqa: BLE001
                log.warning("job %s failed: %s", job, e)
    return ran


async def run_forever(stop: asyncio.Event | None = None) -> None:
    log.info("scheduler started")
    while not (stop and stop.is_set()):
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("scheduler tick error: %s", e)
        await asyncio.sleep(TICK_SECONDS)
