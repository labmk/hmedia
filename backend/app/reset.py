"""`admin.reset` (hmkit contract/spec.md §15, contract 1.20; hmedia#214, hmkit#273).

Re-importing is often cheaper than repairing (hmfoto's old imports, hmedia#199),
so an admin may empty a declared part of the archive, and never without a
snapshot of this app's own taken in the last 900 s: the caller names it, this
module checks it, a reset does not depend on every caller remembering.

**Scopes.** `all` is every item with its people links, the people, the feed
events, reports and Telegram reactions. `people` (profiles with the people
module) is the people and who is in which item; the items stay. Accounts,
settings, plugin configuration, templates, jobs and the snapshots are in none.
No `faces` scope: automatic face finding is not built (app/profiles.py MODULES),
so there is nothing for it to empty.

**Files go after the commit**, never before: a failed transaction must leave
the files the surviving rows point at. The snapshot holds the database only
(`portability.build(media=False)`; zerobyte copies the files nightly), so
files deleted here come back only from zerobyte's last copy. The operator
chose that over parking or snapshotting the media (2026-10-29).
"""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import profiles, similarity, snapshots
from app.config import settings
from app.models import (Face, FeedEvent, Job, Meme, Person, Report, TelegramReaction,
                        meme_person)

log = logging.getLogger(__name__)

FRESH_S = 900


class Refused(Exception):
    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status, self.error = status, error


def scopes() -> list[tuple[str, str, str]]:
    out = [("all", "Everything",
            "Items, files, people and activity go; accounts and settings stay.")]
    if profiles.has_module("people", settings.PROFILE):
        out.append(("people", "People",
                    "Every person and who is in which item. The items stay."))
    return out


async def counts(db: AsyncSession, key: str) -> dict:
    """What the scope removes, counted as the screens count it: an item is a
    primary, a Live Photo's motion or an edit's original is part of it."""
    people = (await db.execute(select(func.count()).select_from(Person))).scalar_one()
    if key == "people":
        return {"people": people}
    items = (await db.execute(select(func.count()).select_from(Meme)
                              .where(Meme.companion_of.is_(None), Meme.binned_at.is_(None)))).scalar_one()
    return {"items": items, "people": people}


async def body(db: AsyncSession) -> dict:
    return {"scopes": [{"key": k, "label": l, "description": d, "counts": await counts(db, k)}
                       for k, l, d in scopes()]}


def _fresh(snapshot_id) -> bool:
    if not isinstance(snapshot_id, str) or snapshots.path_for(snapshot_id) is None:
        return False
    entry = next((e for e in snapshots.listing()["snapshots"] if e["id"] == snapshot_id), None)
    return bool(entry) and time.time() - entry["created"] <= FRESH_S


async def run(db: AsyncSession, payload, app_id: str, actor: int) -> dict:
    """Raises Refused(400|409). Holds the snapshot lock, so a snapshot and a reset
    never overlap, and a second reset waits its turn as a 409."""
    if not isinstance(payload, dict) or payload.get("confirm") != app_id:
        raise Refused(400, "confirm must be the app id")
    key = payload.get("scope")
    if key not in [k for k, _, _ in scopes()]:
        raise Refused(400, "unknown scope")
    if not _fresh(payload.get("snapshot")):
        raise Refused(409, "fresh snapshot required")
    busy = (await db.execute(select(func.count()).select_from(Job)
                             .where(Job.state.in_(("queued", "running"))))).scalar_one()
    if busy:
        raise Refused(409, "an import is running")
    try:
        with snapshots._lock():
            removed = await counts(db, key)
            files = []
            await db.execute(delete(meme_person))
            await db.execute(delete(Face))
            await db.execute(delete(Person))
            if key == "all":
                files = [SimpleNamespace(filename=f, content_hash=h) for f, h in
                         (await db.execute(select(Meme.filename, Meme.content_hash))).all()]
                for table in (FeedEvent, Report, TelegramReaction, Meme):
                    await db.execute(delete(table))
            await db.commit()
    except snapshots.Busy:
        raise Refused(409, "a snapshot or another reset is running")
    if files:
        from app.api.memes import remove_files
        for f in files:
            remove_files(f)
        similarity.invalidate()
    log.info("admin_reset", extra={"scope": key, "snapshot": payload["snapshot"],
                                   "removed": removed, "user_id": actor, "files": len(files)})
    return {"scope": key, "removed": removed, "snapshot": payload["snapshot"]}
