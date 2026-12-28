"""What an upload does not wait for: the words on the picture and its scaled copies.

Text recognition held an upload for 64 % of its time (median 8.6 of 13.7 s) while only
`UPLOAD_WORKERS` run at once, so a phone's backup queued behind it and timed out (hmedia#338).
`_store_upload` stores the item with `Meme.read_later` set, and this loop does the rest, one item
at a time, oldest first. The queue is that column, in the database: a restart goes on where it was.

The picture's vector is NOT deferred: HMC scores an item against its rules as soon as it is
delivered, and needs the vector for it (app/api/routing.py `classify`).

`read_later` is JSON, {"tries": n, "caption": text or null}. A try is counted and committed BEFORE
the work, so a picture that kills the process is given up after `TRIES` starts instead of killing
every next one. What a person wrote meanwhile wins, as in the OCR pass (app/jobs.py).
"""
import asyncio
import contextlib
import json
import os
import time
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import event, func, select, update

from app import allocator, media, renditions, storage
from app.config import settings
from app.logging import get_logger
from app.models import Meme

log = get_logger("hmedia.readlater")

TRIES = 3
RETRY_S = 600   # a failed item is looked at again after this, or at the next upload

# While uploads arrive the loop waits: reading a picture takes as much CPU as storing one, and the
# sender is waiting for the store, not for the words (hmedia#338). One item still goes through every
# HOLD_S, so a backup that lasts all day does not leave everything unread.
QUIET_S = 5     # this long without an upload counts as over
HOLD_S = 120

_uploads = 0
_last_upload = float("-inf")
_wake: Optional[asyncio.Event] = None
_task: Optional[asyncio.Task] = None
_stopping = False


def wake() -> None:
    if _wake is not None:
        _wake.set()


@contextlib.contextmanager
def uploading():
    """Around one upload, its wait for a slot included."""
    global _uploads, _last_upload
    _uploads += 1
    try:
        yield
    finally:
        _uploads -= 1
        _last_upload = time.monotonic()


async def _quiet() -> None:
    """Until no upload runs or has just ended, at most HOLD_S."""
    began = time.monotonic()
    while not _stopping and time.monotonic() - began < HOLD_S \
            and (_uploads or time.monotonic() - _last_upload < QUIET_S):
        await asyncio.sleep(min(1, QUIET_S))


def mark(db, meme: Meme, caption: Optional[str]) -> None:
    """Queue a new item, in its own transaction; the loop is woken once that is committed."""
    meme.read_later = json.dumps({"tries": 0, "caption": caption}, ensure_ascii=False)
    event.listen(db.sync_session, "after_commit", lambda _s: wake(), once=True)


async def waiting(db) -> int:
    return (await db.execute(select(func.count(Meme.id)).where(Meme.read_later.is_not(None)))).scalar() or 0


def _blank(value) -> bool:
    return not (value or "").strip()


def _wants_text(meme: Meme, caption: Optional[str]) -> bool:
    """No words yet, or only the caption it came with; never what a person wrote since."""
    if meme.text_source == "human":
        return bool(caption) and meme.ocr_text == caption
    return _blank(meme.ocr_text)


async def _read(meme: Meme, model: str) -> str:
    """The words, off the file; off a full-size still for a video, never its small thumbnail."""
    from app.api import memes
    path = storage.resolve(settings.UPLOAD_DIR, meme.filename, meme.content_hash)
    still = None
    if media.is_video(meme):
        path = still = await run_in_threadpool(memes._video_still, path)
    if not path or not os.path.isfile(path):
        raise FileNotFoundError("the stored file is missing or unreadable")
    try:
        return (await run_in_threadpool(memes._read_words, path, model) or "").strip()
    finally:
        if still:
            await run_in_threadpool(memes._unlink_quietly, still)


async def _one(session_factory, meme_id: int) -> bool:
    """One item. No transaction is held across the model's work: SQLite has one writer."""
    from app import ocr_settings
    from app.api import memes
    async with session_factory() as db:
        meme = await db.get(Meme, meme_id)
        if meme is None or meme.read_later is None:
            return True
        note = json.loads(meme.read_later)
        if note["tries"] >= TRIES:
            log.warning("read_later_given_up", extra={"meme_id": meme_id, "tries": note["tries"]})
            meme.read_later = None
            await db.commit()
            return True
        note["tries"] += 1
        meme.read_later = json.dumps(note, ensure_ascii=False)
        await db.commit()
        db.expunge(meme)
    caption = note["caption"]
    for size in renditions.SIZES:       # derived, and made on demand too: never a reason to fail
        try:
            await run_in_threadpool(renditions.ensure, meme, size)
        except Exception as e:
            log.warning("rendition_failed", extra={"meme_id": meme_id, "error": str(e)})
    model = ocr_settings.model(meme.label)
    words = await _read(meme, model) if model and _wants_text(meme, caption) else ""
    async with session_factory() as db:
        # The write lock first, so nobody's edit lands between the look and the write.
        if not (await db.execute(update(Meme).where(Meme.id == meme_id).values(read_later=None))).rowcount:
            await db.rollback()
            await run_in_threadpool(renditions.remove, meme)    # deleted meanwhile: no copy of it stays
            return True
        meme = await db.get(Meme, meme_id)
        if words and _wants_text(meme, caption) and not (caption and memes._adds_nothing(words, caption)):
            if caption:
                meme.ocr_text = f"{caption}\n\n{words}"     # the person's words lead and stay theirs
            else:
                meme.ocr_text, meme.text_source = words, "ocr"
            if ocr_settings.fills_description_for(meme.label) and _blank(meme.description):
                meme.description = words
        await db.commit()
    return True


async def run_once(session_factory=None, yield_to_uploads: bool = False) -> dict:
    """Everything queued, including what arrives meanwhile. Returns {done, failed}."""
    if session_factory is None:
        from app.database import async_session_factory as session_factory
    done, failed = 0, set()
    while not _stopping:
        async with session_factory() as db:
            meme_id = (await db.execute(select(Meme.id).where(
                Meme.read_later.is_not(None), Meme.id.not_in(failed)).order_by(Meme.id).limit(1))).scalar()
        if meme_id is None:
            break
        if yield_to_uploads:
            await _quiet()
            if _stopping:
                break
        try:
            await _one(session_factory, meme_id)
            done += 1
        except Exception as e:
            failed.add(meme_id)
            log.warning("read_later_failed", extra={"meme_id": meme_id, "error": f"{type(e).__name__}: {e}"})
        await run_in_threadpool(allocator.trim)
        await asyncio.sleep(0)
    if done:
        log.info("read_later_done", extra={"done": done, "failed": len(failed)})
    return {"done": done, "failed": len(failed)}


async def _loop() -> None:
    again = False
    while not _stopping:
        try:
            await asyncio.wait_for(_wake.wait(), timeout=RETRY_S if again else None)
        except asyncio.TimeoutError:
            pass
        _wake.clear()
        if _stopping:
            break
        try:
            again = bool((await run_once(yield_to_uploads=True))["failed"])
        except Exception as e:      # a failed pass must not kill the loop
            again = True
            log.warning("read_later_pass_failed", extra={"error": f"{type(e).__name__}: {e}"})


async def start() -> None:
    global _wake, _task, _stopping
    _stopping = False
    _wake = asyncio.Event()
    _task = asyncio.create_task(_loop())
    _wake.set()     # what the last process left


async def stop() -> None:
    """As reembed.stop: let the current item finish, never cancel mid-query."""
    global _task, _wake, _stopping
    if _task is not None:
        _stopping = True
        wake()
        try:
            await asyncio.wait_for(_task, timeout=60)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
    _task, _wake, _stopping = None, None, False
