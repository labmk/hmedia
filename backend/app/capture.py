"""When and where an item was captured, filled in once for what was stored without it.

**Why this exists (6.42.0).** Measured on the live hmfoto, 2026-11-14: 245 of
245 videos had no capture date, and 726 of 1,878 photos were undated -
nearly all of them HEIC originals stored before 6.27.1, when `transcode_to_jpeg`
dropped the EXIF. An undated item is filed under the day it was UPLOADED
(`memes.TAKEN`), so a family's 2015 holiday sat in the timeline beside last
Tuesday's upload.

Three sources, in the order they are cheapest and surest:
  - a VIDEO's own container tags (`media.capture_meta`), which the upload path
    now reads but the 245 clips predate;
  - a photo's own EXIF, for the ones that kept it;
  - a Live Photo's motion companion: the still came out of the same shot, and
    the companion is a video with tags of its own, so a still whose EXIF was
    lost can still borrow the clip's date and place.
What is not in the file cannot be recovered here: a bare JPEG stays undated
until the same photo is sent again (`_enrich_existing` takes the date from
the twin that arrives).

**One-way, like every machine writer here**: a date is written only where it is
NULL and a place only for a key the item does not have, so nothing a person
set, and nothing an earlier pass wrote, is ever overwritten.

**Once per backfill version**, not once per start: the pass reads a header from
every candidate file, and the answer for a file that has no tags does not
change on the next boot. The marker is an `app_settings` row, durable with the
database; bump `VERSION` to run it again after a reader gets better.

**Housekeeping, not correctness**: it runs as a background task after a delay,
one file at a time in the threadpool, and a failure is logged and leaves the
marker unwritten so the next start tries again. It must never delay startup or
the health check.
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app import media, profiles, storage
from app.config import settings
from app.database import async_session_factory
from app.logging import get_logger
from app.models import AppSetting, Meme
from app.passes import whole

log = get_logger("hmedia.capture")

KEY = "capture_backfill"
# 2 (6.46.3): the stills Live pairing joined to a dated clip after pass 1 had
# run (live.backfill) were never revisited; the pass reruns once for them.
VERSION = "3"   # 3: the file's own point beside its place (hmedia#276)

# Rows per database round trip, and the yield between files: the same box
# serves the family while this walks (warm.py explains the politeness).
BATCH = 200
PAUSE_S = 0.01
START_DELAY_S = 60

_task: Optional[asyncio.Task] = None


def _place_key() -> Optional[str]:
    fields = [f for f in profiles.get(settings.PROFILE).fields if f.kind == "place"]
    return fields[0].key if fields else None


def _read(path: str, video: bool, profile: Optional[str]):
    """(date, {place_key: value}, (lat, lon) or None) from one stored file. Never raises."""
    # Imported here: `app.api.memes` is the whole upload path, and a module
    # level import would make this background task a reason for the API not to load.
    from app.api.memes import get_exif_date, get_exif_gps, place_attrs
    try:
        if video:
            when, point = media.capture_meta(path)
        else:
            when, point = get_exif_date(path), get_exif_gps(path)
        return when, place_attrs(point, profile), point
    except Exception as e:
        log.info("capture_read_failed", extra={"path": os.path.basename(path), "error": str(e)})
        return None, {}, None


def _lacks(meme, place_key: Optional[str]) -> tuple:
    """(needs_date, needs_place, needs_point) for one row. A point is wanted
    beside a machine's place that has none yet (hmedia#276)."""
    from app.api.memes import _attrs_of
    has_place = bool(place_key) and bool(_attrs_of(meme).get(place_key))
    return (meme.file_created_at is None, bool(place_key) and not has_place,
            has_place and meme.gps_lat is None and not meme.place_by_hand)


async def backfill(db: AsyncSession, *, pause: float = PAUSE_S) -> dict:
    """The pass itself, over one session. Returns the counts it logged.

    `skipped_videos` is how many clips it could not read because ffprobe is
    missing: the caller does not mark the pass done while that is non-zero.
    """
    from app.api.memes import _fill_place, _fill_point, _attrs_of

    place_key = _place_key()
    missing = [Meme.file_created_at.is_(None)]
    if place_key:
        # A cheap prefilter on the JSON text; `_lacks` decides exactly.
        missing += [Meme.attrs.is_(None), ~Meme.attrs.contains(f'"{place_key}"'),
                    Meme.gps_lat.is_(None)]
    scanned = dated = placed = pointed = skipped_videos = 0
    can_probe = media.available()

    last = 0
    while True:
        rows = (await db.execute(
            select(Meme).where(Meme.id > last, or_(*missing)).order_by(Meme.id).limit(BATCH)
        )).scalars().all()
        if not rows:
            break
        last = rows[-1].id
        for meme in rows:
            need_date, need_place, need_point = _lacks(meme, place_key)
            if not (need_date or need_place or need_point):
                continue
            scanned += 1
            video = media.is_video(meme)
            if video and not can_probe:
                skipped_videos += 1
                continue
            path = storage.meme_file(meme, settings.UPLOAD_DIR)
            if not os.path.exists(path):
                # The row outlives its file: reported by the sweeps, not here.
                continue
            when, where, point = await run_in_threadpool(_read, path, video, settings.PROFILE)
            if need_date and when:
                meme.file_created_at = when
                dated += 1
            if need_place and _fill_place(meme, where):
                placed += 1
            if _fill_point(meme, point, where):
                pointed += 1
            await asyncio.sleep(pause)
        await db.commit()

    # THE LIVE COMPANION, last, so a motion clip dated above is available to
    # the still it belongs to. Only role `motion`: an edit's `original` is the
    # same picture and was read by file already.
    stills = (await db.execute(
        select(Meme).where(Meme.companion_of.is_(None), Meme.motion_id.is_not(None),
                           or_(*missing)))).scalars().all()
    for still in stills:
        need_date, need_place, need_point = _lacks(still, place_key)
        if not (need_date or need_place or need_point):
            continue
        motion = (await db.execute(
            select(Meme).where(Meme.companion_of == still.id,
                               Meme.companion_role == "motion").limit(1))).scalars().first()
        if motion is None:
            continue
        if need_date and motion.file_created_at is not None:
            still.file_created_at = motion.file_created_at
            dated += 1
        took = {place_key: _attrs_of(motion)[place_key]} if place_key and _attrs_of(motion).get(place_key) else None
        if need_place and took and _fill_place(still, took):
            placed += 1
        if took and motion.gps_lat is not None and motion.gps_place == took[place_key] \
                and _fill_point(still, (motion.gps_lat, motion.gps_lon), took):
            pointed += 1
    await db.commit()

    result = {"scanned": scanned, "dated": dated, "placed": placed, "pointed": pointed,
              "skipped_videos": skipped_videos}
    log.info("capture_backfill", extra=result)
    return result


async def _marked(db: AsyncSession) -> bool:
    got = (await db.execute(select(AppSetting.value).where(AppSetting.key == KEY))).scalar_one_or_none()
    return got == VERSION


async def run_once() -> Optional[dict]:
    """The pass if this version has not run, then the marker. None if it had."""
    async with async_session_factory() as db:
        if await _marked(db):
            return None
        result = await backfill(db)
        if result["skipped_videos"] == 0:
            row = (await db.execute(select(AppSetting).where(AppSetting.key == KEY))).scalar_one_or_none()
            if row is None:
                row = AppSetting(key=KEY)
                db.add(row)
            row.value = VERSION
            await db.commit()
        return result


async def _run() -> None:
    # After a delay, so a restart does not put a walk in front of whoever is
    # opening the app - the same reason warm.py waits.
    await asyncio.sleep(START_DELAY_S)
    try:
        await whole(run_once())
    except asyncio.CancelledError:
        raise
    except Exception as e:
        # Marker unwritten: the next start tries again.
        log.warning("capture_backfill_error", extra={"error": str(e)})


async def start() -> None:
    global _task
    if _task is None:
        _task = asyncio.create_task(_run())


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):
            pass
        _task = None
