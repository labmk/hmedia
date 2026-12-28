"""Re-embed the archive when the picture-search model changes (contract 1.6).

A vector is only comparable with vectors of the SAME model, so changing
`ai/embed.image` leaves every stored vector unusable until it is made again.
Search and similarity read only rows whose `embedding_model` is the active id,
so the archive is searchable by picture as far as the job has got, and the
search page says how far ("picture search re-indexing: N of M").

ONE ITEM AT A TIME, oldest first, each committed on its own, in the
threadpool like upload's embed, and yielding to the event loop between items:
a re-embed of thousands of pictures must not make the app the thing that was
slow. Only the active model is loaded for it - two resident at once would
double the memory an instance is sized for, which is why this is a job and not
a one-off script.

Rows with NO vector are this job's too (since 6.33.1). They were never embedded
(models absent at upload, or the embed failed), and they used to wait for
`tools/backfill_embeddings.py` run by hand inside the pod. Nobody ran it: 20 of
1109 hmfoto items had no vector, and HMC refuses to Measure a routing rule while
any vector in the pool is missing (HMC#336, 2026-11-06). A row whose file still
cannot be embedded counts as failed and is tried again on the next pass.

`none` stops it; the vectors stay where they are, under their own model ids, so
choosing the old model again finds them current and costs nothing.
"""
import asyncio
import os
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, func, or_, select

from app import recognition, similarity, storage
from app.config import settings
from app.logging import get_logger
from app.models import Meme

log = get_logger("hmedia.reembed")

BATCH = 50   # rows between drops of the similarity cache

_wake: Optional[asyncio.Event] = None
_task: Optional[asyncio.Task] = None
_stopping = False


def wake() -> None:
    """Ask the job to look again. Safe before `start()` (nothing to wake) and
    from any context in the loop's thread."""
    if _wake is not None:
        _wake.set()


def _source_path(meme_row) -> Optional[str]:
    """The file to embed: the original, or for a video its thumbnail (a JPEG
    still), because a video's own bytes are not an image and the upload path
    embeds a still too."""
    mid, filename, content_hash, mime = meme_row
    if mime and mime.startswith("video/"):
        return storage.stored_path(settings.THUMBNAIL_DIR, filename, content_hash)
    return storage.resolve(settings.UPLOAD_DIR, filename, content_hash)


async def run_once(session_factory=None) -> dict:
    """One pass: embed every row of another model, or of none, with the active one.
    Returns {done, total, failed, model}. Stops early when the active model
    changes underneath it; `wake()` was called by whoever changed it, so the
    loop comes straight back with the new one."""
    if session_factory is None:
        from app.database import async_session_factory as session_factory
    model = recognition.active_model()
    if model is None:
        recognition.set_reindex(running=False, done=0, total=0, failed=0, model=None)
        return {"done": 0, "total": 0, "failed": 0, "model": None}

    async with session_factory() as db:
        current = and_(Meme.embedding.is_not(None), Meme.embedding_model == model)
        total = (await db.execute(select(func.count()).select_from(Meme))).scalar_one()
        done = (await db.execute(select(func.count()).select_from(Meme).where(current))).scalar_one()
        todo = (await db.execute(
            select(Meme.id, Meme.filename, Meme.content_hash, Meme.mime_type)
            .where(or_(Meme.embedding.is_(None), Meme.embedding_model.is_(None),
                       Meme.embedding_model != model))
            .order_by(Meme.id))).all()
        failed = 0
        if not todo:
            recognition.set_reindex(running=False, done=done, total=total, failed=0, model=model)
            return {"done": done, "total": total, "failed": 0, "model": model}
        log.info("reembed_start", extra={"model": model, "todo": len(todo), "total": total})
        recognition.set_reindex(running=True, done=done, total=total, failed=0, model=model)
        since_invalidate = 0
        for row in todo:
            if recognition.active_model() != model or _stopping:
                break
            path = _source_path(row[:4])
            got = None
            if path and os.path.isfile(path):
                got = await run_in_threadpool(recognition.embed, path)
            if got is None or got[1] != model:
                failed += 1
            else:
                meme = await db.get(Meme, row[0])
                if meme is not None:
                    meme.embedding, meme.embedding_model = got
                    # Committed per item, never held across embeds: SQLite has
                    # one writer, the driver waits 5 s for it, and 50 embeds
                    # inside one transaction held the lock for 10 s or more, so
                    # an upload during a re-index failed "database is locked".
                    await db.commit()
                    done += 1
                    since_invalidate += 1
            recognition.set_reindex(done=done, failed=failed)
            if since_invalidate >= BATCH:
                similarity.invalidate()
                since_invalidate = 0
            await asyncio.sleep(0)
        await db.commit()
    similarity.invalidate()
    recognition.set_reindex(running=False, done=done, failed=failed)
    log.info("reembed_done", extra={"model": model, "done": done, "failed": failed})
    return {"done": done, "total": total, "failed": failed, "model": model}


def _warm_texts() -> None:
    """The prompts every score is measured against, made now and not inside the first upload after
    a restart. Only where there is a library to score (hmedia#338)."""
    from app import classify
    from app.api.routing import classifies
    if classifies():
        for text in classify.OTHER_PROMPTS:
            if _stopping:
                return
            recognition.embed_text(text)


async def _loop() -> None:
    while not _stopping:
        await _wake.wait()
        _wake.clear()
        if _stopping:
            break
        try:
            result = await run_once()
            if result["done"]:
                await run_in_threadpool(_warm_texts)
        except Exception as e:  # a failed pass must not kill the loop
            recognition.set_reindex(running=False)
            log.warning("reembed_failed", extra={"error": f"{type(e).__name__}: {e}"})


async def start() -> None:
    global _wake, _task, _stopping
    _stopping = False
    _wake = asyncio.Event()
    _task = asyncio.create_task(_loop())
    # The startup pass waits for HMC's first copy (`purposes.apply_embed` wakes it): until then the
    # active model is only the default, and a pass would overwrite every vector with that one's.


async def stop() -> None:
    """Let the current item finish, then end. NOT `task.cancel()`: cancelling a
    task that is inside an aiosqlite call leaves its connection holding the
    database lock, and the next thing to open the file (a test's teardown, a
    restart's first query) gets "database is locked"."""
    global _task, _wake, _stopping
    if _task is not None:
        _stopping = True
        wake()
        try:
            await asyncio.wait_for(_task, timeout=60)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
    _task, _wake = None, None
