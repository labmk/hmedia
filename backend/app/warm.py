"""Thumbnails AND scaled copies, made before somebody scrolls rather than while they do.

**The problem this exists for.** `/api/memes/{id}/thumbnail` generates one on
the fly when the file is missing - which is the right fallback and the wrong
thing to do sixty times at once. A grid asks for a screenful in parallel, so a
first scroll over an archive with cold thumbnails pays for a decode and a
resize per card *inside the request*, and for a video an ffmpeg run as well.
That is the scroll, and it gets worse with the size of the archive rather than
better.

Uploads and imports already write a thumbnail (`_store_upload`, which the
archive importer also uses). What is left over is everything else: a file
restored from an export, a thumbnail swept by an older cleanup, a generation
that failed once, and every picture that predates a change in how they are
made.

**So this walks the archive and fills the gaps.** Nightly, because that is when
nobody is looking, and on demand from Administration, because the moment you
want it is after a big import rather than at 03:00 tomorrow.

**It is HOUSEKEEPING, not correctness.** The on-the-fly path stays exactly as
it is: a thumbnail this job has not reached yet must still appear. If this task
never ran, the app would be slower and not broken - which is the property that
makes it safe to run in-process rather than as something that has to be
watched.

**One at a time, deliberately.** The same box serves the family while this
runs, and this project's own measurement is the argument: image builds and browser
harnesses took host CPU from ~7% to 15-22% and the operator noticed. A
backfill that makes the app slow to make the app fast is not a trade worth
taking, so it yields between pictures and holds no database session while it
works.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Optional

from sqlalchemy import select

from app.config import settings
from app.database import async_session_factory
from app.logging import get_logger
from app.models import Meme
from app.passes import FINISH_S

log = get_logger("hmedia.warm")

_task: Optional[asyncio.Task] = None

# Between pictures. Long enough that a backfill of 19,000 is background noise,
# short enough that it finishes overnight: at 40ms plus the work itself, a
# cold archive of that size is a couple of hours.
PAUSE_S = 0.04
# How many to look at in one database round trip. The rows are two columns.
BATCH = 500


def _missing(meme) -> bool:
    """Anything derived that this item should have and does not.

    BOTH the 200px thumbnail and the scaled copies, since 4.7.0. They are one
    job: the same walk, the same decode of the same source, and a warmer that
    filled one of the two would leave the other to be made inside a request,
    which is the whole thing this file exists to stop.
    """
    from app import renditions, storage
    if not os.path.exists(storage.meme_file(meme, settings.THUMBNAIL_DIR)):
        return True
    return bool(renditions.missing_for(meme))


async def _make_one(meme) -> bool:
    """Generate whatever this item is missing. Returns whether it is complete.

    Imported inside the function on purpose: `app.api.memes` pulls in the whole
    upload path, and a module-level import here would make a background task a
    reason for the API to fail to load.
    """
    from starlette.concurrency import run_in_threadpool
    from app import media, storage
    from app.api.memes import create_thumbnail, _video_still, _unlink_quietly

    from app import renditions

    source = storage.meme_file(meme, settings.UPLOAD_DIR)
    if not os.path.exists(source):
        # The row outlives its file - reported, never deleted. A picture whose
        # bytes are gone is a fact somebody needs to see, not something a
        # housekeeping job decides about.
        log.info("warm_source_missing", extra={"meme_id": meme.id})
        return False

    target = storage.stored_path(settings.THUMBNAIL_DIR, meme.filename, meme.content_hash)
    try:
        storage.ensure_parent(target)
        if media.is_video(meme):
            still = await run_in_threadpool(_video_still, source)
            if still is None:
                return False
            try:
                await run_in_threadpool(create_thumbnail, still, target, (200, 200), "JPEG")
            finally:
                await run_in_threadpool(_unlink_quietly, still)
        else:
            if not os.path.exists(target):
                await run_in_threadpool(create_thumbnail, source, target)
        # ...and the scaled copies, off the same file while it is warm.
        # `ensure` is a no-op for anything below the size floor and for every
        # video, so this costs nothing on a meme archive.
        for size in renditions.SIZES:
            await run_in_threadpool(renditions.ensure, meme, size)
        return not _missing(meme)
    except Exception as e:
        log.info("warm_failed", extra={"meme_id": meme.id, "error": str(e)})
        return False


async def count_missing() -> int:
    """How many thumbnails are not on disk.

    Walks rather than counting rows: the number is the point of the
    Administration panel, and a number computed from the database alone would
    say zero while the disk was empty.
    """
    from starlette.concurrency import run_in_threadpool
    missing = 0
    last = 0
    while True:
        async with async_session_factory() as db:
            rows = (await db.execute(
                select(Meme).where(Meme.id > last).order_by(Meme.id).limit(BATCH)
            )).scalars().all()
        if not rows:
            return missing
        missing += await run_in_threadpool(lambda: sum(map(_missing, rows)))
        last = rows[-1].id


# The last count and when it was made: (items, epoch seconds). Counting looks for every file, seconds
# on a photo archive, so a page shows this one and `recount` runs behind it.
last_count: Optional[tuple[int, float]] = None
_counting: Optional[asyncio.Task] = None
# A page opened again this soon does not count again.
COUNT_AGAIN_S = 60


async def _count() -> None:
    global last_count
    try:
        last_count = (await count_missing(), time.time())
    except Exception as e:
        log.warning("warm_count_error", extra={"error": str(e)})


def recount(force: bool = False) -> None:
    """Count in the background, one at a time; `force` after the files changed."""
    global _counting
    if _counting is not None and not _counting.done():
        return
    if force or last_count is None or time.time() - last_count[1] >= COUNT_AGAIN_S:
        _counting = asyncio.create_task(_count())


# Written into THUMBNAIL_DIR once every thumbnail made before 6.14.1 from a
# rotated original has been removed for regeneration. Its presence is the
# whole state: the pass reads every original's header, so it runs once. In a
# dot-directory, which `storage.iter_files` skips, so file counts stay exact.
REORIENTED = os.path.join(".marks", "reoriented-1")


def _turned(path: str) -> bool:
    """Does this original carry an EXIF orientation other than upright?

    `Image.open` reads the header only; the pixels are never decoded.
    """
    from PIL import Image
    try:
        with Image.open(path) as img:
            return img.getexif().get(0x0112, 1) not in (0, 1)
    except Exception:
        return False


async def reorient_once() -> int:
    """Drop the thumbnails that were made sideways (hmedia#182).

    Until 6.14.1 `create_thumbnail` resized without applying the orientation
    tag, so every phone photo held in portrait got a landscape thumbnail.
    Fixing the generator mends only new ones; the old files sit on disk with
    an immutable cache header. Removing them makes this same warm pass, and
    the on-the-fly route before it, build them again the right way up.
    Returns how many were removed.
    """
    from starlette.concurrency import run_in_threadpool
    from app import media, storage

    mark = os.path.join(settings.THUMBNAIL_DIR, REORIENTED)
    if os.path.exists(mark):
        return 0
    removed = 0
    last = 0
    while True:
        async with async_session_factory() as db:
            rows = (await db.execute(
                select(Meme).where(Meme.id > last).order_by(Meme.id).limit(BATCH)
            )).scalars().all()
        if not rows:
            break
        last = rows[-1].id
        for meme in rows:
            if media.is_video(meme):
                continue
            thumb = storage.meme_file(meme, settings.THUMBNAIL_DIR)
            if not os.path.exists(thumb):
                continue
            if await run_in_threadpool(_turned, storage.meme_file(meme, settings.UPLOAD_DIR)):
                await run_in_threadpool(os.unlink, thumb)
                removed += 1
        await asyncio.sleep(0)
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    with open(mark, "w") as f:
        f.write(f"{removed}\n")
    log.info("warm_reoriented", extra={"removed": removed})
    return removed


async def run_once(limit: Optional[int] = None) -> dict:
    """Fill every gap, or `limit` of them. Returns what it did."""
    await reorient_once()
    made = failed = seen = 0
    last = 0
    while True:
        async with async_session_factory() as db:
            rows = (await db.execute(
                select(Meme).where(Meme.id > last).order_by(Meme.id).limit(BATCH)
            )).scalars().all()
        if not rows:
            break
        last = rows[-1].id
        for meme in rows:
            if not _missing(meme):
                continue
            seen += 1
            if await _make_one(meme):
                made += 1
            else:
                failed += 1
            # The yield is the whole politeness of this job. Without it a
            # backfill is a busy loop with the app behind it.
            await asyncio.sleep(PAUSE_S)
            if limit and seen >= limit:
                log.info("warm_done", extra={"made": made, "failed": failed,
                                             "stopped_at_limit": True})
                return {"made": made, "failed": failed, "stopped_at_limit": True}
    log.info("warm_done", extra={"made": made, "failed": failed})
    return {"made": made, "failed": failed, "stopped_at_limit": False}


async def _loop() -> None:
    # A first pass shortly after startup, then nightly. The delay is so a
    # restart during the day does not put a backfill in front of whoever is
    # opening the app - the same reason it yields between pictures.
    recount()
    await asyncio.sleep(300)
    while True:
        try:
            result = await run_once()
            if result["made"] or result["failed"]:
                log.info("warm_pass", extra=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # The task must not die: a crash here means no thumbnail is ever
            # warmed again until somebody restarts the container, and nothing
            # would say so.
            log.warning("warm_error", extra={"error": str(e)})
        recount(force=True)
        await asyncio.sleep(24 * 3600)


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
    # The count runs beside the loop; its query is not left behind either.
    if _counting is not None and not _counting.done():
        await asyncio.wait([_counting], timeout=FINISH_S)
