import json
import os
import secrets
import zipfile
from datetime import datetime, timezone
from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_, text
from sqlalchemy.exc import OperationalError, DBAPIError
from pydantic import BaseModel, Field
from typing import List, Literal, Optional

from app.config import settings
from app import jobs, profiles, runtime, similarity
from app.database import get_db
from app import feed, metrics
from app.models import User, Meme, Job, Report
from app.logging import get_logger
from app.api.search import _fts_expression as _fts_prefix

log = get_logger("hmedia.admin")


# The account nobody is.
#
# Deleting a person must not delete what they put in the family's archive, and
# `memes.uploader_id` is NOT NULL - so the pictures need somewhere to go. They
# go here. `deleted` is a real row, so every join, every listing and every
# "who uploaded this" keeps working with no special case anywhere downstream;
# it is `is_system`, so it cannot sign in, be edited, be deleted, or be offered
# as a target in the admin UI.
#
# It has no credential at all (7.00.0: nothing here signs anybody in; HMC's token is
# the only way) and is not a person HMC lists, so no token maps to it.
SYSTEM_USERNAME = "deleted"
SYSTEM_EMAIL = "deleted@localhost"


async def ensure_system_user(db: AsyncSession) -> User:
    """Get the `deleted` account, creating it if this database has none."""
    result = await db.execute(select(User).where(User.username == SYSTEM_USERNAME))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            username=SYSTEM_USERNAME,
            email=SYSTEM_EMAIL,
            role="user",
            is_active=False,
            is_system=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        log.info("system_user_created", extra={"user_id": user.id})
    elif not user.is_system:
        # A database that predates the flag, or somebody who registered the
        # name. Claim it rather than making a second one: two accounts called
        # "deleted" is worse than one that has to be locked.
        user.is_system = True
        user.is_active = False
        await db.commit()
        log.info("system_user_adopted", extra={"user_id": user.id})
    return user


async def actor(db: AsyncSession, handle: str) -> Optional[User]:
    """The person HMC names in `X-HM-Actor` on a menu route (contract 2.0), or None.

    Who did it, for the log, the feed and a job's owner; never authority (the governor's token
    already said HMC let them). Their row, by HMC's handle as `for_person` links it; no row is
    made here, because a header is not a sign-in."""
    if not handle:
        return None
    return (await db.execute(select(User).where(
        or_(func.lower(User.hmc_sub) == handle.lower(),
            func.lower(User.username) == handle.lower())))).scalars().first()


class BulkMemeAction(BaseModel):
    """One verb, applied to an explicit list of ids.

    Ids rather than "everything matching the current filter": a filter is
    evaluated on the server at a different moment from the one the operator was
    looking at, so "delete all 4,000 matches" can delete something that arrived
    between the search and the click. The list is what was on screen and ticked.
    """
    ids: List[int] = Field(min_length=1, max_length=500)
    action: Literal["delete", "hide", "unhide", "assign_owner"]
    owner_id: Optional[int] = None


def _remove_files(meme: Meme) -> None:
    """One definition, in `app/api/memes.py`.

    This was a second copy of the same directory list, and when 4.7.0 added a
    third tree of derived files neither copy learnt about it - so every
    deleted picture left its scaled copies behind. A file that will not delete
    must not abort the batch and must not be silent; both of those live in the
    shared function now.
    """
    from app.api.memes import remove_files
    remove_files(meme)



# ------------------------------------------------------------------- dedupe

class DedupeRequest(BaseModel):
    # Reports by default. A pass that deletes 561 of 706 pictures on a click,
    # with no preview, is one nobody should press - so the button asks first
    # and the same route answers both questions.
    apply: bool = False


def _merge_into(keeper: Meme, loser: Meme) -> None:
    """Fold what the loser knows into the keeper before the loser goes.

    A duplicate is not always the poorer row: the copy that arrived second may
    be the one somebody described, or the one whose OCR happened to read the
    small print. Dropping it whole would lose that, silently, which is the failure
    that makes people distrust a dedupe button and never press it again.
    """
    # The longer OCR text, because the two passes over identical pixels can
    # still differ - tesseract is not deterministic across versions.
    #
    # **Unless a person wrote the keeper's.** A hand-corrected caption is the
    # one thing here a second machine reading must never replace, and "longer"
    # would replace it routinely: tesseract emits the noise a person deleted.
    # A machine may write over a machine; nothing may write over a person
    # (`Meme.text_source`). If the LOSER is the corrected one, its text wins
    # whatever the lengths say, and the keeper inherits that it is human.
    if loser.text_source == "human" and keeper.text_source != "human":
        keeper.ocr_text = loser.ocr_text
        keeper.text_source = "human"
    elif keeper.text_source != "human" and (loser.ocr_text or "") \
            and len(loser.ocr_text or "") > len(keeper.ocr_text or ""):
        keeper.ocr_text = loser.ocr_text
    if keeper.embedding is None and loser.embedding is not None:
        keeper.embedding = loser.embedding
        keeper.embedding_model = loser.embedding_model
    # The EARLIEST provenance wins: the archive should say when a picture first
    # arrived, not when it was last re-imported.
    if loser.file_created_at and (not keeper.file_created_at
                                  or loser.file_created_at < keeper.file_created_at):
        keeper.file_created_at = loser.file_created_at
        keeper.date_by_hand = loser.date_by_hand   # whose date it is travels with it (1.56)
    # A hidden copy keeps the whole group hidden: un-hiding is a decision, and
    # a merge must not make it by accident.
    if loser.is_hidden:
        keeper.is_hidden = True


async def dedupe_memes(
    payload: DedupeRequest,
    db: AsyncSession,
    current_user: User,
):
    """Fold pictures that are byte-different and pixel-identical.

    **Only exact pixel matches are merged**, and that is the whole safety
    argument: two rows whose decoded pixels hash the same ARE the same picture,
    so there is no judgement to get wrong. Near-duplicates - the same meme
    re-encoded at a different quality, which have genuinely different pixels -
    are counted and reported, never merged, because telling them from two memes
    built on one template is a judgement and this route cannot make it.

    Measured on the live archive when this was written: 706 rows, 706 distinct
    FILE hashes, **145 distinct pixel hashes**. Byte dedup had been running
    correctly the whole time and was blind to it.

    The keeper is the LOWEST id - the copy that arrived first - and the others
    are merged into it (the longer OCR, the earliest date, the favourite flag)
    before their rows and files go.
    """
    rows = (await db.execute(
        select(Meme).where(Meme.pixel_hash.isnot(None)).order_by(Meme.id)
    )).scalars().all()

    groups: dict = {}
    for m in rows:
        groups.setdefault(m.pixel_hash, []).append(m)
    dupes = {h: g for h, g in groups.items() if len(g) > 1}

    without = (await db.execute(
        select(func.count()).select_from(select(Meme.id).where(Meme.pixel_hash.is_(None)).subquery())
    )).scalar() or 0

    plan = [{
        "keep": g[0].id,
        "keep_filename": g[0].original_filename,
        "remove": [m.id for m in g[1:]],
    } for g in dupes.values()]
    removable = sum(len(p["remove"]) for p in plan)

    if not payload.apply:
        return {
            "applied": False,
            "groups": len(plan),
            "would_remove": removable,
            "not_hashed": without,
            "sample": plan[:20],
        }

    removed = 0
    for g in dupes.values():
        keeper, losers = g[0], g[1:]
        for loser in losers:
            _merge_into(keeper, loser)
            _remove_files(loser)
            feed.removed(db, loser, current_user)
            await db.delete(loser)
            removed += 1
    await db.commit()
    similarity.invalidate()
    log.info("memes_deduped", extra={
        "admin_id": current_user.id, "groups": len(plan), "removed": removed})
    return {"applied": True, "groups": len(plan), "removed": removed,
            "not_hashed": without}

async def bulk_meme_action(
    payload: BulkMemeAction,
    db: AsyncSession,
    current_user: User,
):
    """Apply one verb to the ticked rows. Reports what it actually did."""
    rows = (await db.execute(select(Meme).where(Meme.id.in_(payload.ids)))).scalars().all()
    found = {m.id for m in rows}
    missing = [i for i in payload.ids if i not in found]

    if payload.action == "delete":
        for meme in rows:
            _remove_files(meme)
            feed.removed(db, meme, current_user)
            await db.delete(meme)
        affected = len(rows)
        similarity.invalidate()
        # In quantity, which is exactly the shape an alert is watching for -
        # the bulk verbs are how an archive loses forty pictures at once.
        metrics.counters.record("deleted", affected)

    elif payload.action in ("hide", "unhide"):
        value = payload.action == "hide"
        affected = 0
        for meme in rows:
            if bool(meme.is_hidden) != value:
                meme.is_hidden = value
                affected += 1

    elif payload.action == "assign_owner":
        if payload.owner_id is None:
            raise HTTPException(status_code=400, detail="owner_id is required")
        owner = (await db.execute(
            select(User).where(User.id == payload.owner_id))).scalar_one_or_none()
        if owner is None:
            raise HTTPException(status_code=404, detail="User not found")
        affected = 0
        for meme in rows:
            if meme.uploader_id != owner.id:
                meme.uploader_id = owner.id
                affected += 1

    await db.commit()

    log.info("bulk_meme_action", extra={
        "action": payload.action, "requested": len(payload.ids),
        "affected": affected, "missing": len(missing),
        "admin_id": current_user.id, "admin_username": current_user.username,
        "owner_id": payload.owner_id,
    })
    return {"action": payload.action, "requested": len(payload.ids),
            "affected": affected, "missing": missing}


# ------------------------------------------------------------------ imports
#
# A zip of dozens of thousands of pictures in nested folders. The upload is one
# request; the WORK is a job, because thirty thousand memes is about four hours
# of OCR and embedding on this box and no browser is going to hold a connection
# open for that.


def _import_dir() -> str:
    d = os.path.join(os.path.dirname(settings.UPLOAD_DIR.rstrip("/")), "imports")
    os.makedirs(d, exist_ok=True)
    return d


async def start_archive_import(
    file: UploadFile,
    # "This zip is from 2025". Optional, and it does NOT override a photo
    # that carries its own capture date - see `_run_archive_import`, which
    # explains the order. Bounded rather than free: 1970 is before the first
    # meme and a year in the future is a typo, and a date nobody can explain is
    # worse in a timeline than no date at all.
    year: Optional[int],
    # READING THE ODD FOLDER NAME, which is a handful of calls for a whole
    # archive. It was one of two AI switches until 5.3.0; the other labelled
    # every picture, which is one call per image and two orders of magnitude
    # more, and it went with the tags and categories it wrote into.
    ai_folders: bool,
    db: AsyncSession,
    current_user: User,
):
    """Take a zip and queue it. Returns immediately with a job id.

    STREAMED TO DISK IN CHUNKS, never `await file.read()`. A multi-gigabyte
    archive read into a variable is the container's whole memory limit, and the
    failure is an OOM kill that takes every other request with it - the same
    shape as the OOM that made Vaultwarden's logins look slow.

    The archive is written under `<data>/imports/`, beside the memes rather
    than in /tmp: /tmp is small, and a 4 GB upload that fills it takes the box
    down rather than the upload.
    """
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Upload a .zip archive")

    dest = os.path.join(_import_dir(), f"{secrets.token_hex(8)}.zip")
    size = 0
    try:
        with open(dest, "wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                out.write(chunk)
    except Exception:
        if os.path.exists(dest):
            os.remove(dest)
        raise

    # Checked AFTER writing, by opening it: a name ending in .zip proves
    # nothing, and the worker should not be the thing that discovers the file
    # is not an archive.
    try:
        with zipfile.ZipFile(dest) as zf:
            entries = len(zf.infolist())
            images = sum(1 for i in zf.infolist()
                         if jobs._safe_member(i.filename) and jobs._is_media(i.filename))
    except zipfile.BadZipFile:
        os.remove(dest)
        raise HTTPException(status_code=400, detail="That file is not a readable zip archive")

    if not images:
        os.remove(dest)
        raise HTTPException(
            status_code=400,
            detail=f"Nothing to import ({entries} entries, none a picture or a video)")

    job = Job(
        kind="archive_import",
        state="queued",
        total=images,
        created_by=current_user.id,
        message=(f"queued: {images} images in {entries} entries"
                 + (f", dated {year} where the file does not say" if year else "")),
        params=json.dumps({"path": dest,
                           "filename": file.filename, "bytes": size, "year": year,
                           "ai_folders": bool(ai_folders)}),
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    jobs.wake()

    log.info("import_queued", extra={
        "job_id": job.id, "entries": entries, "images": images, "bytes": size,
        "admin_id": current_user.id, "admin_username": current_user.username,
    })
    return {"job_id": job.id, "images": images, "entries": entries, "bytes": size}


def _job_row(j: Job) -> dict:
    return {
        "id": j.id, "kind": j.kind, "state": j.state,
        "total": j.total, "processed": j.processed,
        "succeeded": j.succeeded, "duplicates": j.duplicates,
        "failed": j.failed, "skipped": j.skipped,
        "message": j.message,
        "errors": json.loads(j.errors) if j.errors else {},
        "filename": (json.loads(j.params or "{}") or {}).get("filename"),
        "cancel_requested": bool(j.cancel_requested),
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "started_at": j.started_at.isoformat() if j.started_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
    }


async def list_jobs(db: AsyncSession, limit: int = 20) -> dict:
    rows = (await db.execute(
        select(Job).order_by(Job.id.desc()).limit(limit))).scalars().all()
    running = sum(1 for j in rows if j.state in ("queued", "running"))
    return {"jobs": [_job_row(j) for j in rows], "active": running}


async def cancel_job(
    job_id: int,
    db: AsyncSession,
    current_user: User,
):
    """Ask the worker to stop. It checks between entries, so a job in flight
    finishes the meme it is on - half a stored meme is worse than one more."""
    job = await db.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.state not in ("queued", "running"):
        raise HTTPException(status_code=400, detail=f"That job is already {job.state}")
    job.cancel_requested = True
    if job.state == "queued":
        # Nothing has picked it up, so there is no worker to notice the flag.
        job.state = "cancelled"
        job.finished_at = datetime.now(timezone.utc)
        job.message = "cancelled before it started"
    await db.commit()
    log.info("job_cancel_requested", extra={"job_id": job_id,
                                            "admin_username": current_user.username})
    return _job_row(job)


# ------------------------------------------------------------------- reports

async def list_reports(db: AsyncSession, resolved: Optional[bool] = None, limit: int = 50) -> dict:
    """The inbox. Open first, because an inbox is a list of things still to do."""
    q = select(Report)
    if resolved is not None:
        q = q.where(Report.resolved == resolved)
    total_open = (await db.execute(
        select(func.count()).select_from(
            select(Report.id).where(Report.resolved == False).subquery())  # noqa: E712
    )).scalar() or 0
    rows = (await db.execute(
        q.order_by(Report.resolved.asc(), Report.created_at.desc()).limit(limit)
    )).scalars().all()
    return {
        "open": total_open,
        "reports": [{
            "id": r.id,
            "meme_id": r.meme_id,
            "meme_filename": r.meme_filename,
            "body": r.body,
            "reporter": r.reporter_name,
            "resolved": bool(r.resolved),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        } for r in rows],
    }


async def resolve_report(
    report_id: int,
    db: AsyncSession,
    current_user: User,
):
    r = (await db.execute(select(Report).where(Report.id == report_id))).scalar_one_or_none()
    if r is None:
        raise HTTPException(status_code=404, detail="No such report")
    # A toggle, not a one-way door: an admin who resolves the wrong row should
    # be able to put it back without an audit trail argument.
    r.resolved = not r.resolved
    r.resolved_at = datetime.now(timezone.utc) if r.resolved else None
    await db.commit()
    log.info("report_resolved", extra={"report_id": report_id, "resolved": r.resolved,
                                       "admin_id": current_user.id})
    return {"id": r.id, "resolved": bool(r.resolved)}
