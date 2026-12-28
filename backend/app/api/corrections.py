"""Photo correction routes: run, review, accept, reject, revert (hmedia#289).

A person corrects their own photos; an admin any. The original is never touched: accepting
writes the corrected file beside it (app/corrections.py), reverting removes it, and both are
undoable by the other. Nothing here accepts by itself: a run only proposes.
"""
import json
import os
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import corrections, feed, jobs, media, profiles, renditions
from app.api.auth import get_current_active_user
from app.config import settings
from app.api.memes import may_see
from app.database import get_db
from app.models import Collection, CollectionItem, Correction, CorrectionVersion, Job, Meme, User

def _require_module():
    """404 before authentication, as `bulk._require_module` explains: a meme archive has none."""
    if not profiles.has_module("corrections", settings.PROFILE):
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(dependencies=[Depends(_require_module)])

JOB_KIND = "correction"
# A run is bounded: about 9,000 photos per core-hour measured (the retired photo-correction plan),
# so the default is a few minutes of work and the ceiling an afternoon.
LIMIT_DEFAULT, LIMIT_MAX = 500, 20000


def may_correct(meme: Optional[Meme], user: User) -> bool:
    """Owner or admin, of a visible still. Narrower than `may_edit`: this changes the pixels
    everyone is shown, not words a next reader can fix."""
    return bool(meme is not None and may_see(meme, user) and not media.is_video(meme)
                and (user.is_admin or meme.uploader_id == user.id))


class RunIn(BaseModel):
    ids: Optional[List[int]] = None
    collection_id: Optional[int] = None
    all: bool = False
    kinds: List[str] = Field(default_factory=lambda: list(corrections.correction.KINDS_DEFAULT))
    limit: int = LIMIT_DEFAULT


class AboveIn(BaseModel):
    min_confidence: float = Field(ge=0, le=1)
    run_id: Optional[int] = None
    meme_id: Optional[int] = None


def _job_out(job: Job) -> dict:
    return dict(id=job.id, state=job.state, total=job.total, processed=job.processed,
                failed=job.failed, skipped=job.skipped, message=job.message)


def _out(c: Correction) -> dict:
    return dict(id=c.id, meme_id=c.meme_id, run_id=c.run_id, kind=c.kind,
                box=dict(x=c.x, y=c.y, w=c.w, h=c.h), confidence=c.confidence,
                correctable=c.correctable, review=c.review, state=c.state)


@router.post("/runs")
async def start_run(body: RunIn, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_active_user)):
    """Propose corrections on given ids, a collection, or every photo of the caller."""
    if [body.ids is not None, body.collection_id is not None, body.all].count(True) != 1:
        raise HTTPException(400, "Give exactly one of ids, collection_id or all")
    bad = set(body.kinds) - set(corrections.KINDS)
    if bad or not body.kinds:
        raise HTTPException(400, f"kinds must be some of {', '.join(corrections.KINDS)}")
    limit = max(1, min(body.limit, LIMIT_MAX))
    q = select(Meme.id).where(Meme.companion_of.is_(None), Meme.binned_at.is_(None),
                              ~Meme.mime_type.like("video/%"))
    if not user.is_admin:
        q = q.where(Meme.uploader_id == user.id, Meme.is_hidden == False)  # noqa: E712
    if body.ids is not None:
        q = q.where(Meme.id.in_(body.ids))
    elif body.collection_id is not None:
        if await db.get(Collection, body.collection_id) is None:
            raise HTTPException(404, "Collection not found")
        q = q.where(Meme.id.in_(select(CollectionItem.meme_id)
                                .where(CollectionItem.collection_id == body.collection_id)))
    elif user.is_admin:
        q = q.where(Meme.uploader_id == user.id)    # "all" is the caller's own, for an admin too
    ids = list((await db.execute(q.order_by(Meme.id).limit(limit))).scalars())
    job = Job(kind=JOB_KIND, total=len(ids), created_by=user.id,
              params=json.dumps(dict(ids=ids, kinds=body.kinds)), message="Correction queued")
    db.add(job)
    await db.commit()
    jobs.wake()
    return dict(job=_job_out(job))


async def _own_job(db, job_id: int, user: User) -> Job:
    job = await db.get(Job, job_id)
    if job is None or job.kind != JOB_KIND or not (user.is_admin or job.created_by == user.id):
        raise HTTPException(404, "Run not found")
    return job


@router.get("/runs/{job_id}")
async def run_status(job_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_active_user)):
    return dict(job=_job_out(await _own_job(db, job_id, user)))


@router.post("/runs/{job_id}/stop")
async def stop_run(job_id: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(get_current_active_user)):
    job = await _own_job(db, job_id, user)
    if job.state == "queued":
        job.state, job.message = "cancelled", "Correction stopped"
        job.finished_at = datetime.now(timezone.utc)
    elif job.state == "running":
        job.cancel_requested = True
    await db.commit()
    return dict(job=_job_out(job))


@router.get("")
async def list_corrections(state: Optional[str] = "proposed", meme_id: Optional[int] = None,
                           run_id: Optional[int] = None, limit: int = Query(200, ge=1, le=1000),
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_active_user)):
    q = select(Correction, Meme).join(Meme, Meme.id == Correction.meme_id)
    if state:
        q = q.where(Correction.state == state)
    if meme_id is not None:
        q = q.where(Correction.meme_id == meme_id)
    if run_id is not None:
        q = q.where(Correction.run_id == run_id)
    if not user.is_admin:
        q = q.where(Meme.uploader_id == user.id)
    rows = (await db.execute(q.order_by(Correction.meme_id, Correction.confidence.desc())
                             .limit(limit))).all()
    from app import inpaint
    # `glare`: whether a run here can correct glare, so the screen offers it only where it can.
    return dict(items=[_out(c) for c, m in rows if may_correct(m, user)],
                glare=inpaint.unavailable() is None)


async def _mine(db, cid: int, user: User) -> tuple[Correction, Meme]:
    c = await db.get(Correction, cid)
    meme = await db.get(Meme, c.meme_id) if c else None
    if not may_correct(meme, user):
        raise HTTPException(404, "Correction not found")
    return c, meme


async def recompose(db: AsyncSession, meme: Meme) -> None:
    """Rewrite the corrected file from every accepted row and drop the scaled copies made from
    the previous one."""
    accepted = (await db.execute(select(Correction).where(
        Correction.meme_id == meme.id, Correction.state == "accepted"))).scalars().all()
    was = meme.corrected_hash
    meme.corrected_hash = await run_in_threadpool(corrections.compose, meme, accepted)
    renditions.remove(meme)
    await run_in_threadpool(corrections.thumbnail, meme)
    if meme.corrected_hash != was and meme.uploader_id is not None:
        # The devices' write-back feed (contract 1.70 §17): every change, from any route.
        db.add(CorrectionVersion(meme_id=meme.id, user_id=meme.uploader_id, uri=feed.uri(meme.id),
                                 sha256=meme.content_hash, corrected=meme.corrected_hash))


def _decide(c: Correction, state: str, user: User) -> None:
    c.state, c.decided_by, c.decided_at = state, user.id, datetime.now(timezone.utc)


@router.get("/{cid}/mask")
async def get_mask(cid: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(get_current_active_user)):
    c, _ = await _mine(db, cid, user)
    return Response(c.mask, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/{cid}/preview")
async def get_preview(cid: int, side: str = Query("before", pattern="^(before|after)$"),
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_active_user)):
    """The region around one finding, before or after its correction (the split slider)."""
    c, meme = await _mine(db, cid, user)
    png = await run_in_threadpool(corrections.preview, meme, c, side == "after")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/{cid}/accept")
async def accept(cid: int, db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_active_user)):
    c, meme = await _mine(db, cid, user)
    if not c.correctable:
        raise HTTPException(409, "No correction method for this finding yet")
    if c.state != "accepted":
        _decide(c, "accepted", user)
        await recompose(db, meme)
    await db.commit()
    return dict(correction=_out(c), corrected=bool(meme.corrected_hash))


@router.post("/{cid}/reject")
async def reject(cid: int, db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_active_user)):
    c, meme = await _mine(db, cid, user)
    was = c.state
    _decide(c, "rejected", user)
    if was == "accepted":
        await recompose(db, meme)
    await db.commit()
    return dict(correction=_out(c), corrected=bool(meme.corrected_hash))


@router.post("/accept-above")
async def accept_above(body: AboveIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_active_user)):
    """Accept every proposed, correctable finding at or above a confidence. Never one marked for
    review (a face in the region): those are accepted one at a time or not at all. Never glare
    either: its fill is generated by a model, not diffused from the edge, so a person looks at
    each one (the retired photo-correction plan part 4)."""
    q = select(Correction).where(Correction.state == "proposed", Correction.correctable == True,  # noqa: E712
                                 Correction.review == False,  # noqa: E712
                                 Correction.kind != "glare",
                                 Correction.confidence >= body.min_confidence)
    if body.run_id is not None:
        q = q.where(Correction.run_id == body.run_id)
    if body.meme_id is not None:
        q = q.where(Correction.meme_id == body.meme_id)
    touched, accepted = {}, 0
    for c in (await db.execute(q)).scalars().all():
        meme = touched.get(c.meme_id) or await db.get(Meme, c.meme_id)
        if not may_correct(meme, user):
            continue
        _decide(c, "accepted", user)
        touched[meme.id] = meme
        accepted += 1
    for meme in touched.values():
        await recompose(db, meme)
    await db.commit()
    return dict(accepted=accepted, photos=len(touched))


@router.post("/memes/{meme_id}/revert")
async def revert(meme_id: int, db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_active_user)):
    """Back to the original: every accepted row becomes `reverted` and the file goes."""
    meme = await db.get(Meme, meme_id)
    if not may_correct(meme, user):
        raise HTTPException(404, "Meme not found")
    rows = (await db.execute(select(Correction).where(
        Correction.meme_id == meme_id, Correction.state == "accepted"))).scalars().all()
    for c in rows:
        _decide(c, "reverted", user)
    await recompose(db, meme)
    await db.commit()
    return dict(reverted=len(rows), corrected=False)


@router.get("/memes/{meme_id}/corrected")
async def corrected_file(meme_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_active_user)):
    meme = await db.get(Meme, meme_id)
    if meme is None or not may_see(meme, user) or not meme.corrected_hash:
        raise HTTPException(404, "No corrected version")
    p = corrections.path(meme)
    if not os.path.exists(p):
        # Derived and not exported (app/corrections.py): a restored library rebuilds it here.
        await recompose(db, meme)
        await db.commit()
        if not meme.corrected_hash:
            raise HTTPException(404, "No corrected version")
    return FileResponse(p, media_type="image/png",
                        headers={"Cache-Control": "private, no-cache", "ETag": f'"{meme.corrected_hash}"'})
