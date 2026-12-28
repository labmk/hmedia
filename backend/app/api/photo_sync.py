"""The photo library a device follows through the sync board (contract 1.66 and 1.67, hmkit
contract/spec.md §17, hmedia#290).

Five things, the photos profile only:

- `proof`: whether the uri a device's own receipt names is live here with those bytes. A device
  frees an asset only on this answer, so identical bytes under another uri never count.
- `bin`: deletes a device saw, hidden for 30 days, then removed for good by `purge`. Hidden, not
  removed, so a wrong delete comes back as it was, same uri (`bin/restore`).
- `deletes`: what the devices delete, the device-delete queue with its `origin`. `explicit` is the
  person's "delete here and on device"; `board` is recorded at the moment of an app delete while
  the owner's board has `deleted_items` towards the device, and never later, so turning the row
  on does not replay earlier deletes.
- Binning and purging record nothing in `deletes`: a device's own delete never comes back to it.
- `albums` (1.67): a device's changes to the person's own albums, one gated batch of create (by
  `source`, the device's album id, so a reinstalled device finds its album again), add, remove,
  rename and delete. Deltas against the current members, so two devices both land. Only the
  owner's albums: an admin's phone does not sync other people's.

Every route answers about the caller's own items. Another person's uri answers `unknown`, never
"not yours", so it tells nothing about their library. The board is HMC's (app state
`sync_boards`, app/runtime.py); the app keeps no copy of it.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feed, mount, runtime
from app.api.routing import _person
from app.config import settings
from app.database import async_session_factory, get_db
from app.logging import get_logger
from app.api import collections
from app.models import Collection, DeviceDeleteRequest, FeedEvent, Meme, PhotoBin, SyncLog, User
from app.passes import whole

router = APIRouter()
log = get_logger("hmedia.photo_sync")

PATH = "api/hm/photo-sync"
BOTH = ["to_hmfoto", "to_device"]
ROWS = {"new_items": ["to_hmfoto"], "new_albums": BOTH, "album_contents": BOTH,
        "deleted_items": BOTH, "deleted_albums": BOTH}
BIN_DAYS = 30
BURST = 100
BATCH = 500
DEVICE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
PURGE_EVERY = 3600
ALBUM_OPS = 100
SOURCE_MAX = 200


def enabled() -> bool:
    return settings.PROFILE == "photos"


def declaration() -> dict:
    if not enabled():
        return {}
    from app.api import photo_corrections   # 1.70 §17 Corrections, where the module is on
    return {"photo_sync": {"path": PATH, "rows": ROWS,
                           **({"corrections": True} if photo_corrections.enabled() else {})}}


def _on():
    if not enabled():
        raise HTTPException(404, "Not found")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(t: Optional[datetime]) -> Optional[str]:
    if t is None:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(timezone.utc).replace(tzinfo=None)
    return t.replace(microsecond=0).isoformat() + "Z"


def _when(text: str) -> datetime:
    """ISO 8601 to naive UTC; 400 on anything else."""
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise HTTPException(400, f"not an ISO 8601 time: {text!r}")
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def _id(uri: str) -> Optional[int]:
    m = re.match(rf"^hm://{re.escape(mount.APP_ID)}/{re.escape(feed.kind())}/(\d{{1,18}})$", uri or "")
    return int(m.group(1)) if m else None


def board(user: User) -> Optional[dict]:
    """The person's saved board from HMC's app state, or None (never saved, or HMC not read yet)."""
    boards = getattr(runtime.STATE, "sync_boards", None) or {}
    return boards.get(user.hmc_sub) if user.hmc_sub else None


def _row(b: Optional[dict], row: str) -> tuple[str, Optional[datetime]]:
    r = ((b or {}).get("rows") or {}).get(row) or {}
    since = r.get("since")
    return r.get("value") or "off", _when(since) if since else None


async def _own(db: AsyncSession, user: User, uri: str) -> tuple[Optional[Meme], str]:
    """The caller's item behind `uri`, or None with `unknown` or `gone`.

    A row that is not there is `gone` unless the events feed shows it was another person's:
    deleted or never allocated reads the same to its owner, and another person's deleted item
    reads as `unknown` like their live one."""
    mid = _id(uri)
    if mid is None:
        return None, "unknown"
    meme = await db.get(Meme, mid)
    if meme is None:
        who = (await db.execute(select(FeedEvent.person).where(FeedEvent.uri == uri).limit(1))).scalar()
        return None, "gone" if who in (None, feed.person(user)) else "unknown"
    if meme.uploader_id != user.id:
        return None, "unknown"
    return meme, ""


def _primary_binned(meme: Meme, primary: Optional[Meme]) -> bool:
    return (primary or meme).binned_at is not None


# ---------------------------------------------------------------- proof

class Asked(BaseModel):
    uri: str = Field(..., max_length=255)
    sha256: str = Field(..., max_length=64)


class ProofIn(BaseModel):
    items: list[Asked] = Field(..., min_length=1, max_length=BATCH)


async def _proof(db: AsyncSession, user: User, uri: str, sha: str) -> dict:
    out = {"uri": uri, "sha256": sha, "state": "unknown", "part": None, "delivered": None}
    meme, why = await _own(db, user, uri)
    if meme is None:
        out["state"] = why
        return out
    primary = await db.get(Meme, meme.companion_of) if meme.companion_of is not None else None
    if _primary_binned(meme, primary):
        out["state"] = "binned"
        return out
    # The item's own bytes, then the parts delivered with it (app/live.py): a Live Photo's
    # motion is `live_video`, an edit's kept original is the original.
    parts = [(meme, "live_video" if meme.companion_role == "motion" else "original")]
    for pid, part in ((meme.motion_id, "live_video"), (meme.original_id, "original")):
        if pid is not None:
            p = await db.get(Meme, pid)
            if p is not None:
                parts.append((p, part))
    for m, part in parts:
        if m.content_hash == sha:
            out.update(state="live", part=part, delivered=_iso(m.uploaded_at))
            return out
    out["state"] = "mismatch"
    return out


@router.post("/photo-sync/proof")
async def proof(body: ProofIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """A read, safe to repeat: a device asks it immediately before every batch it frees."""
    _on()
    return {"items": [await _proof(db, user, a.uri, a.sha256.lower()) for a in body.items]}


# ---------------------------------------------------------------- bin

class Seen(BaseModel):
    uri: str = Field(..., max_length=255)
    sha256: str = Field(..., max_length=64)
    deleted: str = Field(..., max_length=40)


class BinIn(BaseModel):
    device: str = Field(..., max_length=64)
    confirmed: bool = False
    items: list[Seen] = Field(..., min_length=1, max_length=BATCH)


def _stale(user: User, revision: Optional[str], row: Optional[str] = "deleted_items") -> Optional[JSONResponse]:
    """409 unless the device read the board HMC holds now, with `sync` on and, given a `row`, that
    row letting device changes in. `albums` gates each op by its own row instead."""
    b = board(user)
    current = int((b or {}).get("revision") or 0)
    try:
        asked = int((revision or "").strip().strip('"'))
    except ValueError:
        raise HTTPException(400, "X-HM-Board: the board revision the device read")
    if asked != current:
        return JSONResponse({"error": "stale board", "revision": current}, 409)
    if not (b or {}).get("sync"):
        return JSONResponse({"error": "sync is off", "revision": current}, 409)
    if row and _row(b, row)[0] not in ("to_hmfoto", "both"):
        return JSONResponse({"error": f"{row} does not reach hmfoto", "revision": current}, 409)
    return None


@router.post("/photo-sync/bin")
async def bin_items(body: BinIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person),
                    x_hm_board: Optional[str] = Header(None)):
    _on()
    if not DEVICE.match(body.device):
        raise HTTPException(400, "device: 1 to 64 of [A-Za-z0-9._-]")
    if (refused := _stale(user, x_hm_board)) is not None:
        return refused
    if len(body.items) > BURST and not body.confirmed:
        # The device asks the person first; nothing is binned.
        return JSONResponse({"error": "burst", "count": len(body.items)}, 409)
    seen = [(_when(i.deleted), i) for i in body.items]
    _, since = _row(board(user), "deleted_items")
    now, out = _now(), []
    for deleted, i in seen:
        res = {"uri": i.uri, "result": "refused", "reason": None, "expires": None}
        out.append(res)
        meme, why = await _own(db, user, i.uri)
        if meme is not None and meme.companion_of is not None:
            meme, why = None, "unknown"         # a part is binned with its item, never alone
        if meme is None:
            res["reason"] = why
            continue
        if meme.binned_at is not None:
            first = (await db.execute(select(PhotoBin).where(PhotoBin.meme_id == meme.id,
                                                              PhotoBin.purged_at.is_(None)))).scalar()
            res.update(result="already_binned", expires=_iso(first.expires if first else None))
            continue
        if meme.content_hash != i.sha256.lower():
            res["reason"] = "mismatch"
            continue
        if since is None or deleted < since:
            res["reason"] = "before_since"
            continue
        expires = now + timedelta(days=BIN_DAYS)
        meme.binned_at = now
        db.add(PhotoBin(meme_id=meme.id, user_id=user.id, binned=now, expires=expires,
                        device=body.device))
        res.update(result="binned", expires=_iso(expires))
    await db.commit()
    if any(r["result"] == "binned" for r in out):
        from app import similarity
        similarity.invalidate()
    return {"items": out}


@router.get("/photo-sync/bin")
async def bin_list(after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=BATCH),
                   db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    rows = (await db.execute(select(PhotoBin).where(
        PhotoBin.user_id == user.id, PhotoBin.purged_at.is_(None), PhotoBin.id > after)
        .order_by(PhotoBin.id).limit(limit + 1))).scalars().all()
    page = rows[:limit]
    return {"items": [{"uri": feed.uri(r.meme_id), "binned": _iso(r.binned), "expires": _iso(r.expires),
                       "device": r.device} for r in page],
            "next": page[-1].id if len(rows) > limit else None}


class RestoreIn(BaseModel):
    uris: list[str] = Field(..., min_length=1, max_length=BATCH)


@router.post("/photo-sync/bin/restore")
async def restore(body: RestoreIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    now, out = _now(), []
    for uri in body.uris:
        mid = _id(uri)
        last = None if mid is None else (await db.execute(select(PhotoBin).where(
            PhotoBin.meme_id == mid, PhotoBin.user_id == user.id)
            .order_by(PhotoBin.id.desc()).limit(1))).scalar()
        meme = await db.get(Meme, mid) if last is not None else None
        if last is None or (last.purged_at is None and (meme is None or meme.binned_at is None)):
            out.append({"uri": uri, "result": "not_binned"})
        elif last.purged_at is not None or last.expires <= now:
            out.append({"uri": uri, "result": "expired"})
        else:
            meme.binned_at = None
            await db.delete(last)
            out.append({"uri": uri, "result": "restored"})
    await db.commit()
    if any(r["result"] == "restored" for r in out):
        from app import similarity
        similarity.invalidate()
    return {"items": out}


# ---------------------------------------------------------------- deletes

class AlbumsIn(BaseModel):
    device: str = Field(..., max_length=64)
    ops: list[dict] = Field(..., min_length=1, max_length=ALBUM_OPS)


# Each op's board row; the row must reach hmfoto or the op is `row_off` (§17 Albums).
OP_ROW = {"create": "new_albums", "add": "album_contents", "remove": "album_contents",
          "rename": "album_contents", "delete": "deleted_albums"}
ALBUM = re.compile(r"^hm://[^/]+/collection/(\d{1,18})$")


class _Invalid(Exception):
    pass


def _title(op: dict) -> str:
    t = op.get("title")
    if not isinstance(t, str) or not t.strip() or len(t.strip()) > collections.TITLE_MAX:
        raise _Invalid()
    return t.strip()


async def _members(db: AsyncSession, user: User, op: dict) -> list[int]:
    """The op's `items` as ids, distinct, in the order sent; one the caller cannot see is dropped,
    as §16 drops a hidden one, so the answer tells nothing about it."""
    raw = op.get("items")
    if not isinstance(raw, list) or len(raw) > collections.ITEMS_MAX or not all(isinstance(u, str) for u in raw):
        raise _Invalid()
    ids = list(dict.fromkeys(i for i in map(_id, raw) if i is not None))
    return await collections._visible(db, user, ids)


async def _owned(db: AsyncSession, user: User, op: dict) -> tuple[Optional[Collection], str]:
    """The caller's own album behind `album`, else None with `gone` (a tombstone) or `unknown`."""
    m = ALBUM.match(op.get("album") if isinstance(op.get("album"), str) else "")
    if not m or m.group(0) != collections.uri(int(m.group(1))):
        return None, "unknown"
    c = await db.get(Collection, int(m.group(1)))
    if c is None:
        gone = (await db.execute(select(SyncLog.rev).where(SyncLog.uri == m.group(0),
                                                           SyncLog.deleted.is_(True)))).first()
        return None, "gone" if gone else "unknown"
    return (c, "") if c.owner_id == user.id else (None, "unknown")


async def _rewrite(db: AsyncSession, c: Collection, pairs: list[tuple[int, Optional[str]]]) -> None:
    c.rev = await collections._log(db, c.id)
    c.entries.clear()
    await db.flush()
    collections._fill(c, pairs)


async def _album_op(db: AsyncSession, user: User, op: dict) -> dict:
    kind = op.get("op")
    if kind == "create":
        source, title = op.get("source"), _title(op)
        if not isinstance(source, str) or not 1 <= len(source) <= SOURCE_MAX:
            raise _Invalid()
        ids = await _members(db, user, op)
        have = (await db.execute(select(Collection).where(Collection.owner_id == user.id,
                                                          Collection.source == source))).scalar()
        if have is not None:
            return {"result": "existing", "uri": collections.uri(have.id)}
        c = Collection(title=title, owner_id=user.id, source=source, rev=0)
        collections._fill(c, [(i, None) for i in ids])
        db.add(c)
        await db.flush()
        c.rev = await collections._log(db, c.id)
        return {"result": "done", "uri": collections.uri(c.id)}
    c, why = await _owned(db, user, op)
    if kind in ("add", "remove"):
        ids = await _members(db, user, op)
    elif kind == "rename":
        title = _title(op)
    if c is None:
        return {"result": "refused", "reason": why}
    done = {"result": "done", "uri": collections.uri(c.id)}
    if kind == "add":
        have = {e.meme_id for e in c.entries}
        new = [i for i in ids if i not in have]
        if len(have) + len(new) > collections.ITEMS_MAX:
            raise _Invalid()
        if new:
            await _rewrite(db, c, [(e.meme_id, e.chapter) for e in c.entries] + [(i, None) for i in new])
    elif kind == "remove":
        gone = set(ids)
        if gone & {e.meme_id for e in c.entries}:
            # A chapter that started at a removed photo starts at the next one kept, as the web's
            # remove does; unlike it, the album may become empty: the device's album is.
            pairs, pending = [], None
            for e in c.entries:
                if e.meme_id in gone:
                    pending = e.chapter or pending
                    continue
                pairs.append((e.meme_id, e.chapter or pending))
                pending = None
            await _rewrite(db, c, pairs)
    elif kind == "rename":
        if title != c.title:
            c.title = title
            c.rev = await collections._log(db, c.id)
    else:   # delete: the album only, its photos stay
        await collections._log(db, c.id, deleted=True)
        await db.delete(c)
        await db.flush()
    return done


@router.post("/photo-sync/albums")
async def albums(body: AlbumsIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person),
                 x_hm_board: Optional[str] = Header(None)):
    """A device's changes to the caller's own albums (1.67 §17 Albums). The board gates the whole
    batch (409, nothing written); each op its own row. Ops run in order in one transaction."""
    _on()
    if not DEVICE.match(body.device):
        raise HTTPException(400, "device: 1 to 64 of [A-Za-z0-9._-]")
    if (refused := _stale(user, x_hm_board, row=None)) is not None:
        return refused
    b, out = board(user), []
    for op in body.ops:
        row = OP_ROW.get(op.get("op"))
        if row is None:
            out.append({"result": "refused", "reason": "invalid", "uri": None})
            continue
        if _row(b, row)[0] not in ("to_hmfoto", "both"):
            out.append({"result": "refused", "reason": "row_off", "uri": None})
            continue
        try:
            res = await _album_op(db, user, op)
        except _Invalid:
            res = {"result": "refused", "reason": "invalid"}
        out.append({"result": res["result"], "reason": res.get("reason"), "uri": res.get("uri")})
    await db.commit()
    return {"ops": out}


@router.get("/photo-sync/deletes")
async def deletes(after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=BATCH),
                  db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    rows = (await db.execute(select(DeviceDeleteRequest).where(
        DeviceDeleteRequest.user_id == user.id, DeviceDeleteRequest.id > after)
        .order_by(DeviceDeleteRequest.id).limit(limit + 1))).scalars().all()
    page = rows[:limit]
    return {"deletes": [{"id": r.id, "uri": r.uri, "kind": "item", "origin": r.origin or "explicit",
                         "at": _iso(r.created_at)} for r in page],
            "next": page[-1].id if len(rows) > limit else None}


async def record_delete(db: AsyncSession, meme: Meme, user: User, explicit: bool) -> None:
    """Before an app delete of one item: what its owner's devices delete.

    `explicit` is the person's own "delete here and on device" on their own upload (403
    otherwise: archive administration never reaches another person's devices). Without it, a
    `board` entry for the owner when their board, read now, sends deletes to the device. Never
    later: a row turned on after this delete does not replay it."""
    if explicit:
        if not enabled() or meme.uploader_id != user.id:
            raise HTTPException(403, "Device deletion requires your own photo upload")
        db.add(DeviceDeleteRequest(user_id=user.id, uri=feed.uri(meme.id), origin="explicit"))
        return
    if not enabled() or meme.companion_of is not None or meme.binned_at is not None:
        return
    owner = user if meme.uploader_id == user.id else await db.get(User, meme.uploader_id)
    b = board(owner) if owner is not None else None
    value, since = _row(b, "deleted_items")
    if b and b.get("sync") and value in ("to_device", "both") and since is not None and since <= _now():
        db.add(DeviceDeleteRequest(user_id=owner.id, uri=feed.uri(meme.id), origin="board"))


# ---------------------------------------------------------------- purge

async def purge(db: AsyncSession) -> int:
    """Remove for good what has sat in the bin past its 30 days. Records nothing in `deletes`."""
    from app.api.memes import remove_meme
    from app import similarity
    now, n = _now(), 0
    due = (await db.execute(select(PhotoBin).where(PhotoBin.purged_at.is_(None),
                                                   PhotoBin.expires <= now))).scalars().all()
    for row in due:
        meme = await db.get(Meme, row.meme_id)
        if meme is not None and meme.binned_at is not None:
            await remove_meme(db, meme, await db.get(User, row.user_id))
            n += 1
        row.purged_at = now
    await db.commit()
    if n:
        similarity.invalidate()
    return n


_task = None


async def _purge_pass() -> int:
    async with async_session_factory() as db:
        return await purge(db)


async def _loop() -> None:
    while True:
        try:
            n = await whole(_purge_pass())
            if n:
                log.info("bin_purged", extra={"items": n})
        except Exception as e:                  # the next pass tries again
            log.warning("bin_purge_failed", extra={"error": str(e)})
        await asyncio.sleep(PURGE_EVERY)


async def start() -> None:
    global _task
    if enabled():
        _task = asyncio.create_task(_loop())


async def stop() -> None:
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):
            pass
        _task = None
