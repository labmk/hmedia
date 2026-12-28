"""The background worker, and the archive importer that runs on it.

ONE WORKER, ONE JOB AT A TIME, and that is the design rather than a
simplification. This container has 2 CPUs and every meme costs ~450 ms of them
(OCR 325 + CLIP 122), so a second worker does not halve the wall time - it
halves the CPU each gets and doubles the chance the liveness probe times out,
which is how a slow import became a dead container once already (docs/architecture.md, "Rules"
§2i). Thirty thousand memes is about four hours whatever we do; the job is
built to be watched and resumed rather than to be fast.

The zip is read ENTRY BY ENTRY, never unpacked. Unpacking 30,000 pictures
first needs the disk twice over and buys nothing: each member is decompressed
straight into memory, stored, and forgotten.
"""
import asyncio
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import case, delete, func, select, update

from app import aiassist, dating
from app.config import settings
from app.database import async_session_factory
from app.logging import get_logger
from app.models import Job
from app.passes import whole

log = get_logger("hmedia.jobs")

# Extensions the importer will even look at. Anything else in the archive is
# SKIPPED and counted, not failed: a zip of a photo library is full of
# .DS_Store, Thumbs.db and text files, and reporting 4,000 "failures" for them
# would bury the twelve that matter.
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"}
# Video is a meme too (2.4.0). A family photo library zip is full of clips, and
# skipping them meant a bulk import silently dropped a whole kind of meme while
# reporting a tidy success - counted as "other entries skipped", beside the
# .DS_Store files. Kept as a separate set from IMAGE_SUFFIXES because the two
# are asked different questions elsewhere.
VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".webm"}
MEDIA_SUFFIXES = IMAGE_SUFFIXES | VIDEO_SUFFIXES

# A zip bomb is a small archive that decompresses to something enormous. This
# is a per-entry ratio guard: real photos are already compressed and do
# not exceed about 3x, while a bomb is thousands.
MAX_COMPRESSION_RATIO = 200

_worker_task: Optional[asyncio.Task] = None
_wake = asyncio.Event()


# ---------------------------------------------------------------- helpers

def _safe_member(name: str) -> bool:
    """Reject anything that tries to escape, or is not a plain file.

    ZIP SLIP: an entry named `../../etc/cron.d/x` is written outside the
    target directory by any code that joins the name onto a path. This app
    never writes the member's own name - the store gives it a fresh one - so
    the slip cannot land, but the guard stays because that is a property of
    today's call site and not of the archive.
    """
    if name.endswith("/"):
        return False
    if name.startswith("/") or ".." in name.replace("\\\\", "/").split("/"):
        return False
    return True


def _is_media(name: str) -> bool:
    """Anything the importer will look at - a picture or a clip."""
    return os.path.splitext(name)[1].lower() in MEDIA_SUFFIXES


# The old name, kept because it is what the archive tests call and because
# "is this an image" is still a question worth being able to ask.
def _is_image(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES


def _bump(errors: dict, reason: str) -> None:
    """Count reasons, never list failures. A systematic problem in a 30,000
    file import is one sentence with a big number beside it, not 30,000
    identical rows."""
    key = (reason or "unknown")[:120]
    errors[key] = errors.get(key, 0) + 1


# ---------------------------------------------------------------- the work

def _entry_date(info):
    """The date the zip itself records for this entry, or None.

    A zip stores a DOS timestamp with no timezone at all, so it is read as UTC
    rather than pretending to know better. It is also famously the date the
    file was last written on whatever machine built the archive - which is why
    it is consulted last and why the import offers a year picker.

    Year 1980 is the DOS epoch and what an entry gets when it has no real date;
    treating that as a date would put a shelf of memes in 1980, which reads as
    a bug in the timeline rather than as a missing value.
    """
    try:
        y, mo, d, h, mi, se = info.date_time
        if y <= 1980:
            return None
        return datetime(y, mo, d, h, mi, se, tzinfo=timezone.utc)
    except Exception:
        return None


async def _ask_about_folders(job_id: int, params: dict, members, path_dates: dict,
                             notes: dict) -> None:
    """Ask the model about the folders the PARSER could not read.

    Only those. A folder the regular expression already understood is not sent
    anywhere - it is exact, free and offline, and paying a model to re-derive
    `2025/02. Февраль` would be slower, dearer and occasionally wrong.

    The model's answer is put back through `dating` rather than trusted: what
    comes back is a string, and a string is only a date if the same rules that
    govern every other date here say so.
    """
    unread = sorted({os.path.dirname(i.filename) for i in members
                     if i.filename not in path_dates and os.path.dirname(i.filename)})
    if not unread:
        return
    # A cap, because an archive with a thousand distinct unreadable folders is
    # not the case this is for and would be an expensive way to find that out.
    unread = unread[:60]
    try:
        # The purpose `text.label`, through HMC's gateway. `none` is what the app already holds
        # (no call); HMC saying so at the call is an AIOff, an AIUnavailable like the rest.
        from app import purposes
        state, _info, why = purposes.served("ai_text_label")
        if state != "ok":
            raise aiassist.AIUnavailable(why)
        answers = await aiassist.read_folder_dates(unread)
    except aiassist.AIUnavailable as e:
        # The import carries on. Labels and dates are an enhancement; the memes
        # are the job, and a model being down must not fail 600 files.
        notes["ai folders unavailable"] = str(e)[:120]
        log.warning("archive_ai_folders_failed", extra={"job_id": job_id, "error": str(e)})
        return

    good = 0
    for folder, answer in answers.items():
        if not answer:
            continue
        when, _p = dating.date_from_path(f"{answer}/x.jpg")
        if not when:
            continue
        good += 1
        for i in members:
            if os.path.dirname(i.filename) == folder and i.filename not in path_dates:
                path_dates[i.filename] = when
    notes["folders read by the model"] = good
    log.info("archive_ai_folders", extra={"job_id": job_id,
                                          "asked": len(unread), "used": good})


def _title_from(path: str) -> str:
    """A filename, made into something a person would call the meme.

    `2019/03. March/one-does-not-simply_final(2).JPG` -> `One Does Not Simply`.
    A bulk import cannot know the real name, and the filename is the only
    thing that carries any intent at all - so it is cleaned up and the entry is
    editable afterwards, which is what a wiki is for. Blank titles are the one
    thing that must not happen: an entry with no name cannot be found again.
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    # The debris a filename collects: copy counters, `final`, separators.
    stem = re.sub(r"[_\-.]+", " ", stem)
    stem = re.sub(r"\(\d+\)|\bcopy\b|\bfinal\b|\bimg\b|\bimage\b", " ", stem, flags=re.I)
    stem = re.sub(r"\s+", " ", stem).strip(" -_")
    return (stem[:160].title() if stem else "Untitled")


async def _run_archive_import(job_id: int) -> None:
    from app.api.memes import _Upload, _store_upload, UploadRejected
    from app import similarity

    async with async_session_factory() as db:
        job = await db.get(Job, job_id)
        params = json.loads(job.params or "{}")
        path = params.get("path")
        uploader_id = job.created_by
        job.state = "running"
        job.started_at = datetime.now(timezone.utc)
        await db.commit()

    errors: dict = {}
    processed = succeeded = duplicates = failed = skipped = 0
    unsafe = []

    # WHEN THE MEMES IN THIS ZIP ARE FROM.
    #
    # Three answers, in the order they are trusted, and the operator's is not
    # the first one. EXIF (inside `_store_upload`) is evidence about the
    # picture. A picked YEAR is the operator's belief about the batch - "this
    # zip is 2025" - and it beats the zip entry's own timestamp, because that
    # timestamp is usually when the archive was BUILT or the files were last
    # copied, which is exactly the number nobody trusts and the reason there is
    # a picker at all. The entry date is the last resort.
    #
    # A picked year therefore does NOT override a photo that says when it
    # was taken; it fills in the vast majority of memes, which say nothing.
    picked_year = params.get("year")
    forced = None
    if picked_year:
        try:
            forced = datetime(int(picked_year), 1, 1, tzinfo=timezone.utc)
        except (TypeError, ValueError):
            log.warning("archive_bad_year", extra={"job_id": job_id, "year": picked_year})

    # THE PATH IS CONSULTED BEFORE THE PICKED YEAR, and above the zip's own
    # timestamps. `2025/02. Февраль/x.jpg` is per-file evidence from the way
    # the archive was organised, and it is more specific than a blanket year;
    # the picker exists for the files whose folders say nothing.
    path_dates: dict = {}
    ai_notes: dict = {}

    try:
        with zipfile.ZipFile(path) as zf:
            entries = zf.infolist()
            # UNSAFE IS NOT THE SAME AS UNINTERESTING. An archive full of
            # .DS_Store is ordinary; one containing `../../../etc/cron.d/x` is
            # a fact about the archive, and lumping the two together under
            # "skipped" hides the one worth reading. Counted apart, named in
            # the errors, and logged with examples.
            unsafe = [i for i in entries if not _safe_member(i.filename)]
            members = [i for i in entries
                       if _safe_member(i.filename) and _is_media(i.filename)]
            skipped = len(entries) - len(members) - len(unsafe)
            if unsafe:
                errors["entry path refused (absolute, or escaping the archive)"] = len(unsafe)
                log.warning("archive_unsafe_entries", extra={
                    "job_id": job_id, "count": len(unsafe),
                    "examples": [i.filename for i in unsafe[:3]],
                })

            async with async_session_factory() as db:
                job = await db.get(Job, job_id)
                job.total = len(members)
                job.skipped = skipped
                job.errors = json.dumps(errors)
                job.message = (f"{len(members)} images, {skipped} other entries skipped"
                               + (f", {len(unsafe)} refused" if unsafe else ""))
                await db.commit()

            # Folder dates, once for the whole archive rather than per file:
            # a 600-file import has a handful of distinct folders.
            for info in members:
                when, _precision = dating.date_from_path(info.filename)
                if when:
                    path_dates[info.filename] = when

            if params.get("ai_folders"):
                await _ask_about_folders(job_id, params, members, path_dates, ai_notes)

            for info in members:
                # Cancellation is checked BETWEEN entries, never inside one:
                # half a stored meme is worse than one more meme.
                async with async_session_factory() as db:
                    row = await db.get(Job, job_id)
                    if row.cancel_requested:
                        row.state = "cancelled"
                        row.finished_at = datetime.now(timezone.utc)
                        row.message = f"cancelled after {processed} of {len(members)}"
                        await db.commit()
                        log.info("job_cancelled", extra={"job_id": job_id,
                                                         "processed": processed})
                        return

                processed += 1
                try:
                    if info.file_size > settings.MAX_FILE_SIZE:
                        _bump(errors, "file too large")
                        failed += 1
                        continue
                    if info.compress_size and \
                            info.file_size / max(info.compress_size, 1) > MAX_COMPRESSION_RATIO:
                        _bump(errors, "suspicious compression ratio")
                        failed += 1
                        continue

                    content = await asyncio.to_thread(zf.read, info)
                except Exception as e:
                    _bump(errors, f"could not read from the archive: {type(e).__name__}")
                    failed += 1
                    continue

                # Its own session per entry, so one bad meme rolls back one
                # meme. A single transaction over 30,000 files would lose the
                # lot to the last one.
                async with async_session_factory() as db:
                    try:
                        result = await _store_upload(
                            _Upload(os.path.basename(info.filename), content),
                            uploader_id=uploader_id,
                            db=db,
                            fallback_created_at=(path_dates.get(info.filename)
                                                 or forced or _entry_date(info)),
                            source="archive",
                        )
                        if result.get("duplicate"):
                            duplicates += 1
                        else:
                            succeeded += 1
                        await db.commit()
                    except UploadRejected as e:
                        await db.rollback()
                        _bump(errors, e.detail)
                        failed += 1
                    except Exception as e:
                        await db.rollback()
                        _bump(errors, f"{type(e).__name__}: {e}"[:120])
                        failed += 1

                # Progress is written every 25, not every entry: 30,000 commits
                # is 30,000 fsyncs on the same database the app is serving
                # from, and the operator cannot read a number that changes
                # faster than the page refreshes anyway.
                if processed % 25 == 0 or processed == len(members):
                    async with async_session_factory() as db:
                        await db.execute(update(Job).where(Job.id == job_id).values(
                            processed=processed, succeeded=succeeded,
                            duplicates=duplicates, failed=failed,
                            errors=json.dumps(errors),
                            message=f"{processed} of {len(members)}"))
                        await db.commit()

                # Yield, so the event loop can answer /api/health and the
                # progress poll while this runs. Without it a tight import
                # starves the probe and podman restarts the container - the
                # exact failure that made a slow upload look like a dead app.
                await asyncio.sleep(0)

        # WHAT THE DATES CAME FROM is part of the answer, not a detail. An
        # import that quietly dated 600 memes from the folder names and one
        # that dated them all from the picked year look identical afterwards,
        # and only one of them is what the operator meant.
        extra = []
        if path_dates:
            extra.append(f"{len(path_dates)} dated from their folders")
        for k, v in ai_notes.items():
            extra.append(f"{k}: {v}")
        state, msg = "done", (f"{succeeded} added, {duplicates} already there, "
                              f"{failed} failed, {skipped} not images"
                              + (f", {len(unsafe)} refused" if unsafe else "")
                              + ("; " + "; ".join(extra) if extra else ""))
    except Exception as e:
        log.warning("job_failed", extra={"job_id": job_id, "error": str(e)})
        state, msg = "failed", f"{type(e).__name__}: {e}"[:200]

    async with async_session_factory() as db:
        await db.execute(update(Job).where(Job.id == job_id).values(
            state=state, processed=processed, succeeded=succeeded,
            duplicates=duplicates, failed=failed, skipped=skipped,
            errors=json.dumps(errors), message=msg,
            finished_at=datetime.now(timezone.utc)))
        await db.commit()

    similarity.invalidate()

    # The archive is deleted once it has been walked. It is a copy of pictures
    # that are now IN the archive, and leaving multi-gigabyte zips around is
    # how a disk fills up quietly.
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError as e:
        log.warning("import_cleanup_failed", extra={"path": path, "error": str(e)})

    log.info("job_finished", extra={"job_id": job_id, "state": state,
                                    "succeeded": succeeded, "duplicates": duplicates,
                                    "failed": failed, "skipped": skipped})


# ---------------------------------------------------------------- the worker

async def _run_ocr_backfill(job_id: int) -> None:
    """Fill blank records, with no DB transaction held across model work.

    Every write repeats the empty/human guard: a correction made while the
    thread was reading the picture must win. Existing video thumbnails are
    the representative still already used by the recognition pipeline.
    """
    from fastapi.concurrency import run_in_threadpool
    from app import ocr_settings, storage, text_lang
    from app.api.memes import _read_words
    from app.models import Meme

    processed = succeeded = failed = skipped = 0
    errors = {}
    state, message = "done", "Text recognition complete"
    async with async_session_factory() as db:
        job = await db.get(Job, job_id)
        if job is None or job.state != "queued":
            return
        params = json.loads(job.params or "{}")
        last_id, label = params.get("last_id", 0), params.get("label")
        total = job.total
        job.state, job.started_at = "running", datetime.now(timezone.utc)
        await db.commit()

    async def progress(final=False):
        async with async_session_factory() as db:
            values = dict(processed=processed, succeeded=succeeded, failed=failed,
                          skipped=skipped, errors=json.dumps(errors),
                          message=message if final else f"Text recognition: {processed} processed")
            if final:
                values.update(state=state, finished_at=datetime.now(timezone.utc))
            await db.execute(update(Job).where(Job.id == job_id).values(**values))
            await db.commit()

    after = 0
    try:
        while True:
            async with async_session_factory() as db:
                job = await db.get(Job, job_id)
                model = ocr_settings.model(label)
                if job.cancel_requested or model is None:
                    state, message = "cancelled", "Text recognition stopped (switch or OCR model off)"
                    break
                rows = (await db.execute(select(Meme.id, Meme.filename, Meme.content_hash, Meme.mime_type,
                                                Meme.label)
                    .where(Meme.id > after, Meme.id <= last_id, *ocr_settings.missing_text(label))
                    .order_by(Meme.id).limit(25))).all()
            if not rows:
                break
            for mid, filename, content_hash, mime, item_label in rows:
                # Recheck at EACH item boundary, including a cancelled/re-enabled pass.
                async with async_session_factory() as db:
                    job = await db.get(Job, job_id)
                    model = ocr_settings.model(label)
                    if job.cancel_requested or model is None:
                        state, message = "cancelled", "Text recognition stopped (switch or OCR model off)"
                        break
                after = mid
                try:
                    path = (storage.resolve(settings.THUMBNAIL_DIR, filename, content_hash)
                            if mime and mime.startswith("video/")
                            else storage.resolve(settings.UPLOAD_DIR, filename, content_hash))
                    if not os.path.isfile(path):
                        raise FileNotFoundError("Stored picture or video still is missing")
                    read = await run_in_threadpool(_read_words, path, model)
                    words = (read or "").strip()
                    if words:
                        async with async_session_factory() as db:
                            values = dict(ocr_text=words, text_source="ocr", text_lang=text_lang.detect(words))
                            if ocr_settings.fills_description_for(item_label):
                                values["description"] = case(
                                    (func.trim(func.coalesce(Meme.description, ""), " \t\r\n") == "", words),
                                    else_=Meme.description)
                            result = await db.execute(update(Meme).where(
                                Meme.id == mid, *ocr_settings.missing_text()).values(**values))
                            await db.commit()
                            succeeded += result.rowcount
                            skipped += 1 - result.rowcount
                    else:
                        if read is not None:    # read, and it shows no words
                            async with async_session_factory() as db:
                                await db.execute(update(Meme).where(
                                    Meme.id == mid, *ocr_settings.missing_text()).values(text_source="ocr"))
                                await db.commit()
                        skipped += 1
                except Exception as e:
                    failed += 1
                    _bump(errors, f"{type(e).__name__}: {e}")
                processed += 1
                if processed % 25 == 0:
                    await progress()
                await asyncio.sleep(0)
            if state == "cancelled":
                break
    except asyncio.CancelledError:
        # Startup marks this running row interrupted, just like an import.
        raise
    except Exception as e:
        state, message = "failed", "Text recognition failed"
        _bump(errors, f"{type(e).__name__}: {e}")
    if state == "done" and processed < total:
        # Items edited before their batch was selected no longer match the
        # query. Count them as preserved, so a finished pass reaches its total.
        skipped += total - processed
        processed = total
    await progress(final=True)


async def _run_correction(job_id: int) -> None:
    """Propose corrections on the item ids the run was given (hmedia#289, app/corrections.py).

    The ids were resolved and owner-checked when the run was made; each is checked again here,
    because an item can be deleted, binned or turned into a video's companion in between. A rerun
    replaces an item's earlier `proposed` rows and keeps every decided one.
    """
    from fastapi.concurrency import run_in_threadpool
    from app import corrections, media
    from app.models import Correction, Face, Meme

    processed = succeeded = failed = skipped = found = 0
    errors = {}
    state = "done"
    async with async_session_factory() as db:
        job = await db.get(Job, job_id)
        if job is None or job.state != "queued":
            return
        params = json.loads(job.params or "{}")
        job.state, job.started_at = "running", datetime.now(timezone.utc)
        await db.commit()
    ids, kinds = params.get("ids", []), tuple(params.get("kinds") or ())

    async def progress(final=False):
        async with async_session_factory() as db:
            message = f"Correction: {processed} of {len(ids)} photos, {found} found"
            if final:
                message = {"done": f"Correction complete: {found} found in {processed} photos",
                           "cancelled": "Correction stopped",
                           "failed": "Correction failed"}[state]
            values = dict(processed=processed, succeeded=succeeded, failed=failed,
                          skipped=skipped, errors=json.dumps(errors), message=message)
            if final:
                values.update(state=state, finished_at=datetime.now(timezone.utc))
            await db.execute(update(Job).where(Job.id == job_id).values(**values))
            await db.commit()

    try:
        for mid in ids:
            async with async_session_factory() as db:
                if (await db.get(Job, job_id)).cancel_requested:
                    state = "cancelled"
                    break
                meme = await db.get(Meme, mid)
                usable = (meme is not None and meme.companion_of is None and meme.binned_at is None
                          and not media.is_video(meme))
                if usable:
                    faces = (await db.execute(select(Face).where(Face.meme_id == mid))).scalars().all()
                    decided = [(r.x, r.y, r.w, r.h) for r in (await db.execute(select(Correction).where(
                        Correction.meme_id == mid, Correction.state != "proposed"))).scalars().all()]
            processed += 1
            if not usable:
                skipped += 1
                continue
            try:
                rows, _ = await run_in_threadpool(corrections.scan, meme, kinds, faces, decided)
                async with async_session_factory() as db:
                    await db.execute(delete(Correction).where(Correction.meme_id == mid,
                                                              Correction.state == "proposed"))
                    db.add_all(Correction(meme_id=mid, run_id=job_id, **r) for r in rows)
                    await db.commit()
                succeeded += 1
                found += len(rows)
            except Exception as e:
                failed += 1
                _bump(errors, f"{type(e).__name__}: {e}")
            if processed % 10 == 0:
                await progress()
            await asyncio.sleep(0)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        state = "failed"
        _bump(errors, f"{type(e).__name__}: {e}")
    finally:
        if "glare" in kinds:
            # 0.9 GB that an instance which only serves should not keep (app/inpaint.py).
            from app import inpaint
            inpaint.release()
    await progress(final=True)


async def _next() -> tuple:
    async with async_session_factory() as db:
        job = (await db.execute(
            select(Job).where(Job.state == "queued").order_by(Job.id).limit(1)
        )).scalar_one_or_none()
        return (job.id, job.kind) if job else (None, None)


async def _worker() -> None:
    while True:
        try:
            job_id, kind = await whole(_next())
            if job_id is None:
                _wake.clear()
                await asyncio.wait_for(_wake.wait(), timeout=30)
                continue
            if kind == "ocr_backfill":
                await _run_ocr_backfill(job_id)
            elif kind == "archive_import":
                await _run_archive_import(job_id)
            elif kind == "correction":
                await _run_correction(job_id)
            else:
                async with async_session_factory() as db:
                    await db.execute(update(Job).where(Job.id == job_id).values(
                        state="failed", message="Unknown job kind", finished_at=datetime.now(timezone.utc)))
                    await db.commit()
        except asyncio.TimeoutError:
            continue
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # The worker must not die. A crash here means no import ever runs
            # again until somebody restarts the container, and nothing says so.
            log.warning("worker_error", extra={"error": str(e)})
            await asyncio.sleep(5)


def wake() -> None:
    _wake.set()


async def start() -> None:
    """Called from the lifespan. Also repairs jobs the last process abandoned."""
    async with async_session_factory() as db:
        # A row still saying "running" is a job whose process went away: the
        # worker is single and was not running when this started. Marked
        # `interrupted` rather than left lying, because a jobs table that
        # reports work nobody is doing is worse than no jobs table.
        result = await db.execute(update(Job).where(Job.state == "running").values(
            state="interrupted", finished_at=datetime.now(timezone.utc),
            message="the application restarted while this was running"))
        if result.rowcount:
            log.info("jobs_interrupted", extra={"count": result.rowcount})
        await db.commit()

    global _worker_task
    _worker_task = asyncio.create_task(_worker())


async def stop() -> None:
    global _worker_task
    if _worker_task:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
