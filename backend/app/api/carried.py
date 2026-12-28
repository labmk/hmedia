"""The carried copy (contract §16, 2.25): the photos and the albums a phone keeps offline.

One revision log for both (`SyncLog`). An album writes its row itself (app/api/collections.py); a
photo's row is written by SQLite triggers (app/database.py `create_sync_log`), so no write path of
the app has to remember the log: an edit, a face named, a correction, a bulk date, the bin. A
photo's row is `item/<id>` and its uri is drawn when it is answered.

Each photo carries two files in two storage classes (§16 *Storage classes*): its thumbnail in
`thumbnails`, carried on every walk, and its original in `originals`, kept once viewed. The
person's limits per class live on the phone; the defaults are the operator's (hmkit#645). The
display rendition is not carried: offline, the viewer draws the original when it is kept and the
thumbnail when it is not.

Who sees a photo: an admin every one, anyone else every one not hidden; a companion or a binned
photo nobody (`may_see`). A photo hidden or binned after a device held it comes as a `revoked`
tombstone; `scope` changes with the person's role and with the albums' hidden photos.
"""
from __future__ import annotations

import hashlib
import os
from datetime import timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import feed, mount, storage
from app.api import collections
from app.api.memes import may_see, thumb_media_type
from app.api.routing import _person
from app.config import settings
from app.database import get_db
from app.models import Meme, SyncLog, User

router = APIRouter()

SYNC_MAX = 500
PHOTO = "item/"
OFFLINE = [
    {"id": "thumbnails", "label": {"en": "Thumbnails", "ru": "Миниатюры", "de": "Vorschaubilder"},
     "default": {"days": None, "bytes": 300 * 10**6}, "mode_default": "carry"},
    {"id": "originals", "label": {"en": "Originals", "ru": "Оригиналы", "de": "Originale"},
     "default": {"days": None, "bytes": 5 * 10**9}, "mode_default": "cache"},
]


def declaration() -> dict:
    """hm-app.json `sync` (app/api/routing.py)."""
    kinds = [feed.kind()] + ([collections.KIND] if collections.enabled() else [])
    return {"url": "api/hm/sync", "kinds": kinds, "offline": OFFLINE}


def at(dt) -> Optional[str]:
    """A Resource's `at`: when the photo was taken, by its file; null when nothing says (the
    upload is when it arrived, which the age limit must not read)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def photo_uri(meme_id: int) -> str:
    return f"hm://{mount.APP_ID}/{feed.kind()}/{meme_id}"


# The thumbnails' sha256 by (path, size, mtime): a snapshot names every photo's, and hashing
# them again on every walk would read the whole thumbnail tree each time.
_SHA: dict[tuple, str] = {}


def _thumb(meme: Meme) -> Optional[dict]:
    path = storage.meme_file(meme, settings.THUMBNAIL_DIR)
    try:
        st = os.stat(path)
    except OSError:
        return None   # drawn on its first view; the item's `picture` stays a network read
    key = (path, st.st_size, st.st_mtime_ns)
    sha = _SHA.get(key)
    if sha is None:
        with open(path, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        if len(_SHA) > 100_000:
            _SHA.clear()
        _SHA[key] = sha
    return {"path": f"api/memes/{meme.id}/thumbnail?o=1", "sha256": sha, "bytes": st.st_size,
            "mime": thumb_media_type(meme), "optional": True, "class": "thumbnails",
            "at": at(meme.file_created_at)}


def resources(meme: Meme) -> list[dict]:
    """A photo's two files (§16 Resource): the thumbnail, then the original the detail names."""
    original = {"path": f"api/memes/{meme.id}/file", "sha256": meme.content_hash, "bytes": meme.file_size,
                "mime": meme.mime_type, "optional": True, "class": "originals", "at": at(meme.file_created_at)}
    thumb = _thumb(meme)
    return ([thumb] if thumb else []) + [original]


async def scope(db: AsyncSession, user: User) -> str:
    """§16 scope: the person's role (an admin sees hidden photos) and the albums' hidden photos."""
    albums = await collections.scope(db, user) if collections.enabled() else ""
    role = "admin" if user.is_admin else "reader"
    return hashlib.sha256(f"{role}|{albums}".encode()).hexdigest()[:32]


async def _photo_changes(db: AsyncSession, user: User, rows: list, lang: str, snapshot: bool) -> dict:
    from app.api.views import _query, item
    ids = [int(r.uri[len(PHOTO):]) for r in rows]
    memes = {m.id: m for m in (await db.execute(_query().where(Meme.id.in_(ids)))).scalars()}
    out = {}
    for row, i in zip(rows, ids):
        meme = None if row.deleted else memes.get(i)
        if meme is None or not may_see(meme, user):
            if not snapshot:
                out[row.rev] = {"uri": photo_uri(i), "rev": row.rev, "deleted": True,
                                **({"reason": "revoked"} if meme is not None else {})}
            continue
        out[row.rev] = {"uri": photo_uri(i), "rev": row.rev, "item": item(meme, lang, detail=True),
                        "resources": await run_in_threadpool(resources, meme)}
    return out


def _num(v: Optional[str], name: str) -> Optional[int]:
    if v is None:
        return None
    if not v.isdigit():
        raise HTTPException(400, f"malformed {name}")
    return int(v)


@router.get("/sync")
async def sync(request: Request, since: Optional[str] = None, after: Optional[str] = None,
               limit: str = "200", user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    """The carried copy (contract §16). No `since`: every photo and album the person may see;
    with it, each changed after it, a deleted one as a tombstone and one the person may no
    longer see as `revoked`. The cursor carries the walk's `as_of`, the last rev read and
    `since`. Tombstones are kept for good, so only a `since` ahead of the counter (a restore or
    a reset) is 410. A page may hold fewer changes than `limit`: a row the person may not see
    is read and left out of a snapshot."""
    n = _num(limit, "limit")
    if not 1 <= n <= SYNC_MAX:
        raise HTTPException(400, f"limit: 1 to {SYNC_MAX}")
    await collections.seed(db)
    top = (await db.execute(select(func.max(SyncLog.rev)))).scalar() or 0
    if after is not None:
        parts = after.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts[:2]) or not (parts[2] == "" or parts[2].isdigit()):
            raise HTTPException(400, "malformed after")
        as_of, last, since_n = int(parts[0]), int(parts[1]), (int(parts[2]) if parts[2] else None)
    else:
        as_of, last, since_n = top, 0, _num(since, "since")
    if as_of > top or (since_n is not None and since_n > top):
        return JSONResponse({"error": "since is ahead of this app's log: walk a snapshot"}, status_code=410)
    query = select(SyncLog).where(SyncLog.rev <= as_of, SyncLog.rev > max(last, since_n or 0))
    if since_n is None:
        query = query.where(SyncLog.deleted.is_(False))
    if not collections.enabled():
        query = query.where(SyncLog.uri.startswith(PHOTO))
    rows = list((await db.execute(query.order_by(SyncLog.rev).limit(n + 1))).scalars())
    more, rows = len(rows) > n, rows[:n]
    from app.api.views import _lang
    by_rev = await _photo_changes(db, user, [r for r in rows if r.uri.startswith(PHOTO)],
                                  _lang(request), since_n is None)
    by_rev.update(await collections.changes(db, user, [r for r in rows if not r.uri.startswith(PHOTO)]))
    return {"as_of": as_of, "scope": await scope(db, user),
            "next": f"{as_of}.{rows[-1].rev}.{'' if since_n is None else since_n}" if more else None,
            "changes": [by_rev[r.rev] for r in rows if r.rev in by_rev]}


# ---------------------------------------------------------------- the write headers on a photo

async def rev(db: AsyncSession, meme_id: int) -> Optional[int]:
    return (await db.execute(select(SyncLog.rev).where(SyncLog.uri == f"{PHOTO}{meme_id}"))).scalar()


def if_match(request: Request) -> Optional[str]:
    want = request.headers.get("if-match")
    if want is None:
        return None
    want = want.strip()
    if not (len(want) > 2 and want[0] == want[-1] == '"' and want[1:-1].isdigit()):
        raise HTTPException(400, 'If-Match: a quoted revision, "<rev>"')
    return want[1:-1]


async def gone(db: AsyncSession, request: Request, item_id: str) -> Optional[JSONResponse]:
    """§16 410 for an edit or a delete of a photo deleted since the draft was read. Before the
    access check: a deleted photo is not there to check."""
    if if_match(request) is None or not item_id.isdigit():
        return None
    row = (await db.execute(select(SyncLog).where(SyncLog.uri == f"{PHOTO}{item_id}",
                                                  SyncLog.deleted.is_(True)))).scalar_one_or_none()
    if row is None:
        return None
    return JSONResponse({"error": "deleted since it was read", "tombstone":
                         {"uri": photo_uri(int(item_id)), "rev": row.rev, "deleted": True}}, status_code=410)


async def stale(db: AsyncSession, request: Request, meme: Meme, current) -> Optional[JSONResponse]:
    """§16 412 with the current item, for a draft made from another rev; after access."""
    want = if_match(request)
    if want is None:
        return None
    now = await rev(db, meme.id)
    if str(now) == want:
        return None
    return JSONResponse({"error": "changed since it was read", "rev": now, "current": current},
                        status_code=412, headers={"ETag": f'"{now}"'})
