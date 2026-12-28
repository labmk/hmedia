"""Contract 1.8 routing (hmkit contract/spec.md §11
Part E): `ingest`, `resolve`, `search`, `events`, and `classify` on every
deployment with image embeddings.

HMC is the only caller. `ingest`, `resolve` and `search` act as the person,
with the `hm-access` token HMC mints for them, so this app's own rules apply
as in its UI (`may_see`, `may_delete`). `events` and `classify` are the
governor's (`sub: "hmc"`) and refuse a person with 403.

- **ingest** stores a picture or a clip through `_store_upload`, the one definition of
  adding an item (OCR, embedding, thumbnail, dedupe), with `source="ingest"`.
  **Duplicates are by content across the deployment**, as they always were
  here (`memes.content_hash` is unique, and a re-encoded copy of the same
  pixels is a twin): an archive holds a picture once, whoever sent it, so a
  repeat answers 200 `duplicate` with the item already held.
  The photos profile's opt-in `favorite` hint marks only a newly stored item;
  a duplicate keeps its flag so a later un-favourite survives the next pull.
- **resolve** opens `#meme/<id>` (frontend app.js), relative to the base path.
  Hidden, unknown and gone are one answer, 404. DELETE is HMC's undo: allowed
  where the person could delete it in the UI, else 403.
- **search** answers the words (the same FTS/LIKE search as the UI) and the
  name a file arrived with. Never the picture search: app/similarity.py
  measured that a likeness score cannot tell a real query from a typo, so the
  UI offers it only as a button. 6.07.0 ran it whenever the words found
  nothing, and on a live server a random tag searched through HMC got six
  guesses from each of three deployments: HMC asks every app, so every
  miss became noise from four deployments. HMC has no "ask for guesses" button
  to put it behind, so it is not offered there at all.
- **events** is app/feed.py, by cursor; pruned on read.
- **classify** scores one item or bounded whole-app pages with a portable,
  source-issued scoring basis; HMC decides. Scoring is app/classify.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from typing import Optional

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app import classify as scoring
from app import feed, media, metrics, mount, place_index, profiles, purposes, recognition, similarity, sso
from app.api.auth import get_current_user, hmc_claims
from app.api import memes
from app.api.memes import may_delete, may_see, remove_meme, visible_only
from app.api.search import _fts_expression, _hydrate, _like_query
from app.config import settings
from app.contract import hc
from app.database import get_db
from app.logging import get_logger
from app.models import Collection, FeedEvent, Meme, User

log = get_logger("hmedia.routing")

router = APIRouter()

ACCEPTS = ["image/*"]
# Video as named types, never `video/*`: HMC routes by this list (HMC#256,
# "no app takes video/quicktime"), and a wildcard would promise mkv, which the
# app's own upload refuses (app/media.py). Declared only where ffmpeg is in
# the image, because `_store_upload` refuses a video without it.
VIDEO_ACCEPTS = ["video/mp4", "video/quicktime", "video/webm", "video/x-m4v", "video/3gpp"]
# The extension `_store_upload` judges a file by, per content type.
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
        "image/heic": "heic", "image/heif": "heif",
        "video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm", "video/x-m4v": "m4v", "video/3gpp": "3gp"}
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))


def classifies() -> bool:
    return "clip" in profiles.get(settings.PROFILE).analysers


def accepts() -> list:
    return ACCEPTS + VIDEO_ACCEPTS if media.available() else list(ACCEPTS)


def hints() -> list[str]:
    """Only a photo library opts into favourites from an album pull. Its
    labels are hints too (contract 1.48): HMC sends a label as one."""
    return (["favorite"] if settings.PROFILE == "photos" else []) + list(profiles.labels())


def _cap() -> int:
    """The biggest file ingest reads. One number in the contract, so the video
    ceiling where video is taken; `_store_upload` still holds a still picture
    to the profile's own limit and answers 413 over it. The video ceiling is
    the INGEST one (HMC#259): it declared 90 MB while `_store_upload` held a
    video to 50, so HMC sent what it was told fits and got a 413 back."""
    still = profiles.max_file_size(settings.PROFILE)
    return max(still, settings.MAX_INGEST_VIDEO_SIZE) if media.available() else still


_CHUNK = 1 << 20


def _spool(src, cap: int) -> tuple[Optional[str], int, str, bytes]:
    """Copy an upload to a file under UPLOAD_DIR in 1 MB steps, hashing as it
    goes. Returns (path, size, sha256, first bytes); path is None over `cap`,
    with nothing left behind. Under UPLOAD_DIR so the store can take it by
    rename (`memes._OnDisk`)."""
    import tempfile
    folder = os.path.join(settings.UPLOAD_DIR, ".ingest")
    os.makedirs(folder, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=folder)
    h, size, head = hashlib.sha256(), 0, b""
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := src.read(_CHUNK):
                size += len(chunk)
                if size > cap:
                    os.unlink(path)
                    return None, size, "", head
                if len(head) < 32:
                    head += chunk[:32 - len(head)]
                h.update(chunk)
                out.write(chunk)
    except BaseException:
        if os.path.exists(path):
            os.unlink(path)
        raise
    return path, size, h.hexdigest(), head


def declaration() -> dict:
    """The routing keys of hm-app.json, relative to the base path."""
    doc = {
        "ingest": {"url": "api/hm/ingest", "accepts": accepts(),
                   "max_bytes": _cap(), "resumable": False},
        "resolve": "api/hm/resolve",
        "search": "api/hm/search",
        "events": "api/hm/events",
        "entities": feed.kinds(),
    }
    from app.api import carried  # it imports this module's `_person`
    # The photos, and the albums where there are any, carried to the phones (§16, 2.25).
    doc["sync"] = carried.declaration()
    if hints():
        doc["ingest"]["hints"] = hints()
    if profiles.labels():
        doc["ingest"]["labels"] = list(profiles.labels())
    if classifies():
        doc["classify"] = "api/hm/classify"
    return doc


def _from(meme: Meme) -> dict:
    return {"app": mount.APP_ID, "uri": feed.uri(meme.id), "label": feed.label(meme)}


# ---------------------------------------------------------------- who calls

async def _person(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    """The person HMC calls as. No credential is 401; a token without an entry here, or HMC's
    own, is 403 (§11)."""
    return await get_current_user(request, db)


def _governor(request: Request) -> None:
    """The governor's token only: Bearer, valid, `sub: "hmc"`. Nothing, or anything invalid, is
    401; a person (or a cookie alone) is 403."""
    header = request.headers.get("authorization", "")
    if header[:7].lower() != "bearer " or not header[7:].strip():
        if request.cookies:
            raise HTTPException(403, "the governor's route")
        raise HTTPException(401, "sign in required")
    claims = hmc_claims(request)
    if claims is None:
        raise HTTPException(401, "sign in required")
    if claims.get("sub") != sso.GOVERNOR_SUB:
        raise HTTPException(403, "the governor's route")


# ---------------------------------------------------------------- ingest

def sniff(head: bytes) -> str:
    """The type of bytes sent as application/octet-stream (§11)."""
    for magic, ctype in _MAGIC:
        if head.startswith(magic):
            return ctype
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
        return "image/heic"
    # Every other ISO base media brand is a clip; `qt  ` is an iPhone's .mov.
    if head[4:8] == b"ftyp":
        if head[8:11] == b"3gp":
            return "video/3gpp"
        return "video/quicktime" if head[8:12] == b"qt  " else "video/mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    return "application/octet-stream"


@router.post("/ingest")
async def ingest(request: Request, user: User = Depends(_person),
                 db: AsyncSession = Depends(get_db)):
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(415, "multipart/form-data expected")
    form = await request.form()
    file = form.get("file")
    if not isinstance(file, UploadFile):
        raise HTTPException(400, "file is required")
    if form.get("hint") and form.get("hint") not in hints():
        raise HTTPException(400, "hint is not declared by this app")
    cap = _cap()
    # To disk, never whole in memory: a phone video is hundreds of MB (HMC#259).
    path, size, digest, head = await run_in_threadpool(_spool, file.file, cap)
    if path is None:
        raise HTTPException(413, f"over {cap} bytes")
    try:
        return await _ingest_spooled(form, file, user, db, path, size, digest, head)
    finally:
        if os.path.exists(path):
            os.unlink(path)


_TAKEN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})?")


def taken(raw) -> Optional[datetime]:
    """The sender's date for the file (contract 1.55), as its local wall-clock
    time: the way an EXIF date reads, so both sort on one timeline. A phone
    sends its library's creation date; a screenshot or a messenger picture has
    no EXIF, and without this it was dated by the upload, so a backfill of
    2020 photos sorted under the day it ran (hmobile#193). It is only a
    fallback: `_store_upload` prefers the file's own date, and on a duplicate
    fills a missing date and never changes one."""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or not _TAKEN.fullmatch(raw):
        raise HTTPException(400, "taken must be YYYY-MM-DDTHH:MM:SS, optionally Z or +HH:MM")
    try:
        return datetime.fromisoformat(raw[:19])
    except ValueError:
        raise HTTPException(400, "taken is not a date")


_PLACE = re.compile(r"(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")


def place(raw) -> Optional[tuple]:
    """The sender's place for the file (contract 1.56), `<lat>,<lon>`. Like `taken`, a fallback
    for a file without GPS, and the value an `overwrite` writes."""
    if raw is None or raw == "":
        return None
    m = _PLACE.fullmatch(raw) if isinstance(raw, str) else None
    if not m or abs(float(m[1])) > 90 or abs(float(m[2])) > 180:
        raise HTTPException(400, "place must be <lat>,<lon> in decimal degrees")
    return float(m[1]), float(m[2])


def overwrite_flags(form) -> tuple[bool, bool]:
    """`overwrite` and `overwrite_manual` (contract 1.56): each 0 or 1, and the second only on
    top of the first, so a client's mistake is a 400 rather than a silent no-op."""
    got = {}
    for k in ("overwrite", "overwrite_manual"):
        v = form.get(k)
        if v not in (None, "", "0", "1"):
            raise HTTPException(400, f"{k} must be 0 or 1")
        got[k] = v == "1"
    if got["overwrite_manual"] and not got["overwrite"]:
        raise HTTPException(400, "overwrite_manual needs overwrite=1")
    return got["overwrite"], got["overwrite_manual"]


async def _ingest_spooled(form, file, user, db, path, size, digest, head):
    want = (form.get("sha256") or "").strip().lower()
    if want and want != digest:
        raise HTTPException(400, "sha256 does not match the bytes")
    when = taken(form.get("taken"))
    coords = place(form.get("place"))
    over, manual = overwrite_flags(form)
    name = os.path.basename((form.get("filename") or file.filename or "").strip()) or "picture"
    ctype = (file.content_type or "").split(";", 1)[0].strip().lower()
    if ctype in ("", "application/octet-stream"):
        ctype = sniff(head)
    if ctype not in accepts() and not ctype.startswith("image/"):
        raise HTTPException(415, f"not accepted here: {ctype}")
    ext = _EXT.get(ctype)
    if ext is None:
        raise HTTPException(415, f"not accepted here: {ctype}")
    if name.rpartition(".")[2].lower() not in (*_EXT.values(), "jpeg"):
        name = f"{name}.{ext}"
    try:
        # Through the module at call time: a test that reloads app.api.memes
        # makes a new UploadRejected, and a name bound at import misses it.
        if media.is_video_ext(name.rpartition(".")[2]):
            up = memes._OnDisk(name, path, size, digest, settings.MAX_INGEST_VIDEO_SIZE, ctype)
        elif size > profiles.max_file_size(settings.PROFILE) and ctype != "image/gif":
            # Refused before it is read: a still is checked in memory, and the
            # ceiling for one is the profile's. An animated GIF takes the video
            # ceiling in `_store_upload`, so it is read and judged there.
            raise memes.UploadRejected(
                f"File too large. Maximum size: "
                f"{profiles.max_file_size(settings.PROFILE) / (1024 * 1024):.1f}MB")
        else:
            with open(path, "rb") as f:
                up = memes._Upload(name, await run_in_threadpool(f.read), ctype)
        label = form.get("hint") if form.get("hint") in profiles.labels() else None
        stored = await memes._store_upload(up, user.id, db, source="ingest", label=label,
                                           fallback_created_at=when)
    except memes.UploadRejected as e:
        await db.rollback()
        raise HTTPException(413 if "too large" in e.detail.lower() else 415, e.detail)
    meme = await db.get(Meme, stored["id"])
    # THE SENDER'S PLACE (contract 1.56) fills an item without one, new or a
    # duplicate, the way `taken` fills a date; the file's own GPS was read
    # first, so it wins. With `overwrite` it replaces the item's date and
    # place instead, except a person's (app/metadata.py). On a duplicate that
    # needs `may_edit`, as a label does, and what it replaced is kept so the
    # receipt's undo restores it; a new item's undo deletes it.
    where = memes.place_attrs(coords, settings.PROFILE) if coords else {}
    memes._fill_place(meme, where)
    memes._fill_point(meme, coords, where)
    from app import metadata
    updated = False
    if over and not stored["duplicate"]:
        metadata.overwrite(meme, when, where, manual, keep=False)
    elif over and memes.may_edit(meme, user):
        updated = metadata.overwrite(meme, when, where, manual)
    # Do not pass this hint as _store_upload's `favorite`: that option enriches
    # duplicates from Telegram exports too. Album pulls only initialise a new
    # item; a repeat must preserve an un-favourite made since the first pull.
    if form.get("hint") == "favorite" and not stored["duplicate"]:
        meme.is_favorite = True
    # A LABEL HINT LABELS A DUPLICATE TOO (contract 1.48). HMC's rule that
    # files hmfoto's own photos under Food sends nothing but duplicates, so a
    # label applied to new items only would never apply at all. `labelled`
    # tells HMC its undo must take the label off, not delete the photo. Only
    # where the person could label it in the UI (`may_edit`, which is anybody
    # who sees it); otherwise a plain duplicate.
    from app import labels
    labelled = bool(stored["duplicate"] and label and memes.may_edit(meme, user)
                    and labels.apply(meme, label))
    reads = labelled and await labels.queue_reads(db, [label], user.id)
    await db.commit()
    if reads:
        from app import jobs
        jobs.wake()
    body = {"from": _from(meme), "duplicate": bool(stored["duplicate"])}
    if labelled:
        body["labelled"] = True
    if updated:
        body["updated"] = True
    return JSONResponse(body, status_code=200 if stored["duplicate"] else 201)


# ---------------------------------------------------------------- resolve

def _parse(uri: Optional[str]) -> Optional[int]:
    """The id of one of this deployment's uris; None when it cannot exist.
    A malformed or foreign uri is 400."""
    m = re.match(rf"^hm://{re.escape(mount.APP_ID)}/{re.escape(feed.kind())}/([A-Za-z0-9._-]{{1,64}})$",
                 uri or "")
    if not m:
        raise HTTPException(400, f"not an hm://{mount.APP_ID}/{feed.kind()}/ uri")
    return int(m.group(1)) if m.group(1).isdigit() else None


async def _item(db: AsyncSession, user: User, uri: Optional[str], part: bool = False) -> Meme:
    """The item a uri names. A companion's uri (a Live Photo's motion, an
    edit's original; app/live.py) resolves to the item it belongs to, and
    with `part` (HMC's undo of that one upload) to the part itself, both
    under the primary's read check."""
    id_ = _parse(uri)
    meme = await db.get(Meme, id_) if id_ is not None else None
    primary = meme
    while primary is not None and primary.companion_of is not None:
        primary = await db.get(Meme, primary.companion_of)
    if primary is None or not may_see(primary, user):
        raise HTTPException(404, "not found")
    return meme if part else primary


def _place(uri: Optional[str]) -> Optional[str]:
    """The key of one of this deployment's place uris (1.16, app/place_index.py),
    else None: anything else is an item's uri or nothing of ours."""
    if not feed.place_field():
        return None
    m = re.match(rf"^hm://{re.escape(mount.APP_ID)}/{feed.PLACE}/([A-Za-z0-9._-]{{1,64}})$", uri or "")
    return feed.place_key(m.group(1)) if m else None


def _collection(uri: Optional[str]) -> Optional[int]:
    """The id of one of this deployment's collection uris (hmedia#233), else None. Any
    signed-in reader sees every collection (app/api/collections.py), so only its existence
    is checked; one with no photo this reader may see is still theirs to open, and empty."""
    m = re.match(rf"^hm://{re.escape(mount.APP_ID)}/collection/(\d{{1,18}})$", uri or "")
    return int(m.group(1)) if m else None


def _person_id(uri: Optional[str]) -> Optional[int]:
    """The id of one of this deployment's person uris (faces), else None."""
    if not profiles.has_module("faces", settings.PROFILE):
        return None
    m = re.match(rf"^hm://{re.escape(mount.APP_ID)}/{feed.PERSON}/(\d{{1,18}})$", uri or "")
    return int(m.group(1)) if m else None


@router.get("/resolve")
async def resolve(uri: Optional[str] = None, user: User = Depends(_person),
                  db: AsyncSession = Depends(get_db)):
    pid = _person_id(uri)
    if pid is not None:
        # One person opens as their photos on the timeline (`#person/<id>`).
        from app.models import Person
        got = await db.get(Person, pid)
        if got is None or got.is_hidden:
            raise HTTPException(404, "not found")
        return {"uri": feed.person_uri(got.id), "label": got.name, "url": f"#person/{got.id}",
                "kind": feed.PERSON}
    cid = _collection(uri)
    if cid is not None:
        # An album opens on the timeline (`#album/<id>`, app.js openAlbumLink): this is
        # where HMC's /_hmc/open lands after HMCrunchy publishes one.
        from app.api import collections
        got = await db.get(Collection, cid) if collections.enabled() else None
        if got is None:
            raise HTTPException(404, "not found")
        return {"uri": collections.uri(got.id), "label": got.title, "url": f"#album/{got.id}",
                "kind": collections.KIND}
    key = _place(uri)
    if key is not None:
        # A place the reader has nothing at is one they cannot see (§13: 404).
        got = place_index.item(key, (await place_index.seen(db, user, key))[key], "en")
        if not got or not got["count"]:
            raise HTTPException(404, "not found")
        return {"uri": feed.place_uri(key), "label": got["name"], "url": "#map", "kind": feed.PLACE}
    meme = await _item(db, user, uri)
    # thumb (contract 1.47): HMC's routing Label page shows it, so a person answers "does this
    # belong in hmfood" by looking at the photo, not at its filename.
    return {"uri": feed.uri(meme.id), "label": feed.label(meme), "url": f"#meme/{meme.id}",
            "kind": feed.kind(), "thumb": f"api/memes/{meme.id}/thumbnail"}


@router.delete("/resolve")
async def unresolve(uri: Optional[str] = None, hint: Optional[str] = None,
                    restore: Optional[str] = None,
                    user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    if restore == "1":
        # THE UNDO OF AN OVERWRITE (contract 1.56): the replaced date and place
        # come back, the photo stays. A label taken back with it (`hint`)
        # comes off in the same request. Nothing kept is the same 204.
        from app import metadata
        meme = await _item(db, user, uri)
        if not memes.may_edit(meme, user):
            raise HTTPException(403, "only someone who may edit it changes its date or place")
        if hint is not None and hint not in profiles.labels():
            raise HTTPException(400, "hint is not one of this app's labels")
        metadata.restore(meme)
        if hint is not None and meme.label == hint:
            meme.label = None
        await db.commit()
        return Response(status_code=204)
    if hint is not None:
        # THE UNDO OF A LABELLING (contract 1.48): the label comes off, the
        # photo stays. Already off is the same 204, as a gone item is.
        if hint not in profiles.labels():
            raise HTTPException(400, "hint is not one of this app's labels")
        meme = await _item(db, user, uri)
        if not memes.may_edit(meme, user):
            raise HTTPException(403, "only someone who may edit it changes its label")
        if meme.label == hint:
            meme.label = None
            await db.commit()
        return Response(status_code=204)
    meme = await _item(db, user, uri, part=True)
    if not may_delete(meme, user):
        raise HTTPException(403, "only the person who added it, or an admin, removes it")
    await remove_meme(db, meme, user, "ingest")
    await db.commit()
    similarity.invalidate()
    metrics.counters.record("deleted")
    return Response(status_code=204)


# ---------------------------------------------------------------- search

def _snippet(meme: Meme, q: str) -> Optional[str]:
    for t in (meme.description, meme.ocr_text):
        if not t:
            continue
        i = t.lower().find(q.lower())
        lo = max(0, i - 60) if i >= 0 else 0
        return " ".join(t[lo:lo + 160].split())[:200] or None
    return None


@router.get("/search")
async def search(q: str = "", limit: int = 20, user: User = Depends(_person),
                 db: AsyncSession = Depends(get_db)):
    q = q.strip()
    if not q:
        raise HTTPException(400, "q is required")
    limit = max(1, min(limit, 50))
    rows = []
    for m in await found(db, user, q, limit):
        row = {"from": _from(m)}
        snip = _snippet(m, q)
        if snip:
            row["snippet"] = snip
        rows.append(row)
    return {"rows": rows, "partial": False}


async def found(db: AsyncSession, user: User, q: str, limit: int) -> list:
    """What a search for `q` finds for this person, best first: the words,
    then the name a file arrived with. Shared with the views list (views.py)."""
    try:
        ids = [r[0] for r in (await db.execute(text(
            "SELECT meme_id FROM memes_fts WHERE memes_fts MATCH :query ORDER BY rank LIMIT :limit"),
            {"query": _fts_expression(q), "limit": limit})).fetchall()]
        found = {m.id: m for m in (await db.execute(
            visible_only(_hydrate(ids), user))).scalars().unique().all()}
        words = [found[i] for i in ids if i in found]
    except Exception:
        # No FTS index: the LIKE scan, as the UI's search does. No rollback,
        # which would expire `user` under an async session.
        words = list((await db.execute(visible_only(_like_query(q, 0, limit), user)))
                     .scalars().unique().all())
    # The name it arrived with is what `label` shows, so it is searched too,
    # after the words: a person looks for a file by the name they gave it.
    if len(words) < limit:
        seen = {m.id for m in words}
        named = (await db.execute(visible_only(
            select(Meme).where(Meme.original_filename.ilike(f"%{q}%"))
            .order_by(Meme.id.desc()).limit(limit), user))).scalars().all()
        words += [m for m in named if m.id not in seen]
    return words[:limit]


# ---------------------------------------------------------------- events

@router.get("/events")
async def events(request: Request, after: Optional[str] = None, limit: int = 200,
                 db: AsyncSession = Depends(get_db)):
    _governor(request)
    await feed.prune(db)
    await db.commit()
    limit = max(1, min(limit, 1000))
    seq = (await db.execute(text(
        "SELECT seq FROM sqlite_sequence WHERE name = 'feed_events'"))).scalar() or 0
    start = 0
    if after is not None:
        if not after.isdigit() or int(after) > seq:
            raise HTTPException(400, "not a cursor this app issued")
        start = int(after)
        oldest = (await db.execute(select(func.min(FeedEvent.id)))).scalar()
        if oldest is not None and start < oldest - 1:
            raise HTTPException(410, "older than the events kept; read again without after")
    found = (await db.execute(select(FeedEvent).where(FeedEvent.id > start)
                              .order_by(FeedEvent.id).limit(limit))).scalars().all()
    out = [{"id": str(e.id), "at": e.at, "type": e.type, "sha256": e.sha256,
            "from": {"app": mount.APP_ID, "uri": e.uri, "label": e.label},
            "person": e.person, "via": e.via} for e in found]
    # Nothing new: unchanged, or with no `after` the last id ever issued, so a
    # pruned, empty feed never hands out a cursor older than what it keeps.
    cursor = str(found[-1].id) if found else (after if after is not None else str(seq))
    return {"events": out, "cursor": cursor}


# ---------------------------------------------------------------- classify

def _text_vectors(texts: list[str], dim: int) -> np.ndarray:
    vectors = [scoring.unit_vector(recognition.embed_text(p), dim) for p in texts]
    if any(v is None for v in vectors):
        raise scoring.EmbeddingsUnavailable("image model text embeddings are unavailable")
    return np.stack(vectors)


def _score_classify(body: dict, model: str, dim: int, matrix: np.ndarray,
                    ids: list[int], page: np.ndarray) -> tuple[dict, dict]:
    """Model work stays off the event loop; supplied bases never read examples."""
    supplied = body.get("basis")
    basis = {} if supplied is None else supplied
    index = {i: k for k, i in enumerate(ids)}
    scores = {}
    other = None
    for rule in body["rulesets"]:
        rid = rule["id"]
        need_prompts = supplied is None or basis[rid]["method"] != "few-shot"
        prompts = _text_vectors(rule["prompts"], dim) if need_prompts and rule.get("prompts") else None
        if prompts is not None and other is None:
            other = _text_vectors(scoring.OTHER_PROMPTS, dim)
        if supplied is None:
            ex_ids = {i for u in rule.get("examples", []) if (i := _parse_own(u)) in index}
            examples = matrix[[index[i] for i in sorted(ex_ids)]] if ex_ids else None
            basis[rid] = scoring.issue_basis(prompts, other, examples, matrix, ids, ex_ids, model)
        scores[rid] = [round(float(v), 6) for v in scoring.score_basis(page, prompts, other, basis[rid])]
    return basis, scores


async def _classify_corpus(db: AsyncSession, model: str, dim: int, *,
                           issue: bool, after: int, limit: int, single: Optional[int]):
    """Stream coverage; keep all vectors only while issuing a source basis. One item against a
    supplied basis needs its own row alone: reading the whole library for each new upload held the
    phone's answer for most of a minute (hmedia#338), and coverage is then of that one item."""
    ids, vectors, page_items, page_vectors = [], [], [], []
    total = scored = 0
    labels = profiles.labels()
    query = select(Meme.id, Meme.embedding, Meme.embedding_model,
                   Meme.original_filename, Meme.filename, Meme.content_hash, Meme.label
                   ).where(Meme.companion_of.is_(None), Meme.binned_at.is_(None)).order_by(Meme.id)
    if single is not None and not issue:
        query = query.where(Meme.id == single)
    result = await db.stream(query.execution_options(yield_per=512))
    try:
        async for row in result:
            iid, blob, vector_model = row.id, row.embedding, row.embedding_model
            total += 1
            vector = None
            if blob is not None and vector_model == model:
                try:
                    vector = scoring.unit_vector(recognition.to_vector(blob), dim)
                except (ValueError, TypeError):
                    pass
            if vector is None:
                continue
            scored += 1
            if issue:
                ids.append(iid)
                vectors.append(vector.astype(np.float32))
            if (single is not None and iid == single) or (single is None and iid > after and len(page_items) < limit + 1):
                item = {"from": _from(row), "sha256": row.content_hash}
                # Contract 1.49: HMC measures a label rule from the items already labelled.
                if row.label in labels:
                    item["labels"] = [row.label]
                page_items.append(item)
                page_vectors.append(vector)
    finally:
        await result.close()
    matrix = np.stack(vectors) if vectors else np.zeros((0, dim), dtype=np.float32)
    page = np.stack(page_vectors) if page_vectors else np.zeros((0, dim), dtype=np.float64)
    return ids, matrix, page_items, page, {"model": model, "total": total, "scored": scored, "missing": total - scored}


@router.post("/classify")
async def classify(request: Request, db: AsyncSession = Depends(get_db)):
    if not classifies():
        raise HTTPException(404, "not found")
    _governor(request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "application/json expected")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > hc.CLASSIFY_MAX_BYTES:
            raise HTTPException(413, "classify body exceeds 2 MiB")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(415, "not JSON")
    errors = hc.classify_request_errors(body)
    if errors:
        # Validator details can contain user-supplied URIs; do not put them in logs.
        raise HTTPException(400, "invalid classify request")
    model = purposes.embed_model()
    if not model or not recognition.available() or recognition.active_model() != model:
        return JSONResponse({"error": "embed.image is off or unavailable"}, status_code=409)
    dim = recognition.dim()
    supplied = body.get("basis")
    if supplied is not None:
        if any(b["model"] != model for b in supplied.values()):
            return JSONResponse({"error": "basis model differs", "code": "basis_model_mismatch"}, status_code=409)
        if any(b["method"] != "zero-shot" and len(b["example_centroid"]) != dim for b in supplied.values()):
            raise HTTPException(400, "basis dimension differs from the active model")
    all_items = body.get("all") is True
    single = None
    if not all_items:
        single = _parse_own(body["uri"])
        # SQLite ids are signed 64-bit integers; a legal but huge URI is unknown.
        item = await db.get(Meme, single) if single is not None and 0 < single <= 2**63 - 1 else None
        if item is None or item.companion_of is not None:
            raise HTTPException(404, "not found")
    after = body.get("after")
    if after is not None and not (after.isascii() and after.isdigit()):
        raise HTTPException(400, "after must be a numeric item id")
    limit = body.get("limit", 200)
    ids, matrix, page_items, page, coverage = await _classify_corpus(
        db, model, dim, issue=supplied is None, after=int(after) if after is not None else 0,
        limit=limit, single=single)
    if coverage["scored"] == 0 or (not all_items and not page_items):
        return JSONResponse({"error": "no usable vectors", "code": "no_vectors", **coverage}, status_code=409)
    more = all_items and len(page_items) > limit
    page_items, page = page_items[:limit], page[:limit]
    try:
        basis, scores = await run_in_threadpool(_score_classify, body, model, dim, matrix, ids, page)
    except scoring.NoExamples:
        return JSONResponse({"error": "no usable source examples or prompts", "code": "no_examples"}, status_code=409)
    except scoring.EmbeddingsUnavailable:
        return JSONResponse({"error": "image model text embeddings are unavailable"}, status_code=409)
    except ValueError:
        if supplied is not None:
            raise HTTPException(400, "scoring basis or text embeddings are unusable")
        return JSONResponse({"error": "scoring embeddings are unavailable"}, status_code=409)
    if recognition.active_model() != model or purposes.embed_model() != model:
        return JSONResponse({"error": "embedding model changed; measure again", "code": "basis_model_mismatch"}, status_code=409)
    if not all_items:
        result = {"scores": {rid: values[0] for rid, values in scores.items()}, "model": model}
        if supplied is not None:
            result["basis"] = basis
        return result
    return {"items": [{**item, "scores": {rid: values[k] for rid, values in scores.items()}}
                      for k, item in enumerate(page_items)],
            "basis": basis, "next": page_items[-1]["from"]["uri"].rsplit("/", 1)[1] if more else None, **coverage}


def _parse_own(uri) -> Optional[int]:
    """An example uri of this deployment, else None (skipped, §11)."""
    try:
        return _parse(uri) if isinstance(uri, str) else None
    except HTTPException:
        return None
