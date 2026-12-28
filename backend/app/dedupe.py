"""The nightly duplicate check (Settings › Apps › hmedia › Duplicates, one page in HMC).

The check is `admin.dedupe_memes` without `apply`: it counts exact pixel matches and changes
nothing. Run every night at the set local time, it keeps the Duplicates page's answer current, so
the person sees how many would go before deciding to merge. Merging can run nightly too, but only
when chosen (`merge`): it deletes rows, and the default must change nothing.

The schedule, the last result and the last night's run are `app_settings` rows (JSON). A night is run once: the
loop wakes every few minutes, and runs when the set time has passed today and the last run is
from an earlier day, so a restart after the time still runs that night's check once.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_factory
from app.logging import get_logger
from app.models import AppSetting
from app.passes import whole

log = get_logger("hmedia.dedupe")

SCHEDULE_KEY = "dedupe_schedule"
LAST_KEY = "dedupe_last"
NIGHTLY_KEY = "dedupe_nightly"
DEFAULT = {"nightly": True, "at": "03:30", "merge": False}
WAKE_S = 300
_task: Optional[asyncio.Task] = None


async def _get(db: AsyncSession, key: str) -> Optional[dict]:
    raw = (await db.execute(select(AppSetting.value).where(AppSetting.key == key))).scalar_one_or_none()
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


async def _put(db: AsyncSession, key: str, value: dict) -> None:
    row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = json.dumps(value)
    await db.commit()


async def schedule(db: AsyncSession) -> dict:
    return {**DEFAULT, **(await _get(db, SCHEDULE_KEY) or {})}


async def set_schedule(db: AsyncSession, nightly, at, merge) -> dict:
    """Refuses (ValueError) a time that is not HH:MM; nothing is written then."""
    at = str(at or DEFAULT["at"]).strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError("The time is HH:MM, 00:00 to 23:59.")
    value = {"nightly": bool(nightly), "at": at, "merge": bool(merge)}
    await _put(db, SCHEDULE_KEY, value)
    return value


async def last(db: AsyncSession) -> Optional[dict]:
    return await _get(db, LAST_KEY)


def say(r: dict) -> str:
    """One line for a check or a merge result."""
    if "removed" in r:
        return f"{r['removed']} duplicates merged in {r['groups']} groups."
    msg = (f"{r['would_remove']} duplicates in {r['groups']} groups would go."
           if r["would_remove"] else "No exact duplicates.")
    if r["not_hashed"]:
        msg += f" {r['not_hashed']} items have no pixel hash yet and were not compared."
    return msg


async def run(db: AsyncSession, actor, apply: bool, by: str) -> dict:
    """A check (or a merge), its line kept as the last result."""
    from app.api import admin
    r = await admin.dedupe_memes(admin.DedupeRequest(apply=apply), db, actor)
    line = say(r)
    await _put(db, LAST_KEY, {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "line": line, "by": by})
    return {**r, "line": line}


def due(s: dict, held: Optional[dict], now: datetime) -> bool:
    if not s["nightly"] or now.strftime("%H:%M") < s["at"]:
        return False
    return not held or held.get("at", "")[:10] < now.strftime("%Y-%m-%d")


async def tick(now: Optional[datetime] = None) -> Optional[dict]:
    """One wake: the night's run if it is due, else None."""
    from app.api import admin
    now = now or datetime.now()
    async with async_session_factory() as db:
        s = await schedule(db)
        if not due(s, await _last_nightly(db), now):
            return None
        r = await run(db, await admin.ensure_system_user(db), s["merge"], "nightly")
        await _put(db, NIGHTLY_KEY, {"at": now.strftime("%Y-%m-%d %H:%M")})
        log.info("dedupe_nightly", extra={"line": r["line"]})
        return r


async def _last_nightly(db: AsyncSession) -> Optional[dict]:
    """The last night's run, apart from the last result: a check by hand in the evening does not
    stand in for the night's."""
    return await _get(db, NIGHTLY_KEY)


async def _loop() -> None:
    while True:
        try:
            await whole(tick())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # The loop must not die: no night would run again until a restart, and nothing would say so.
            log.warning("dedupe_nightly_error", extra={"error": str(e)})
        await asyncio.sleep(WAKE_S)


async def start() -> None:
    global _task
    if _task is None:
        _task = asyncio.create_task(_loop())


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):
            pass
        _task = None
