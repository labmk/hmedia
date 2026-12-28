"""Corrections for a device (contract 1.70, hmkit contract/spec.md §17 Corrections, hmedia#289,
hmobile#303, hmdroid#58).

Beside the photo-sync routes, with the same token and rule: the caller's own items only, an
admin's phone included, and another person's item answers as unknown. Two halves:

- Review: the findings a run proposed (`auto` is exactly what accept-above takes, so the phone
  shows the rule without restating it), a preview before or after, and decisions. The work is
  the web's own (`app/api/corrections.py`: `_decide`, `recompose`), so a decision on the phone and
  one on the web are the same write.
- Write-back: `versions`, every change of an item's corrected version, recorded by `recompose`
  (models.CorrectionVersion), and `versions/file`, the PNG by uri and digest. A digest that is no
  longer the item's answers 404 `changed`, so a device never writes a stale picture.
"""
from __future__ import annotations

import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import corrections, feed, profiles
from app.api import photo_sync
from app.api.corrections import _decide, recompose
from app.api.routing import _person
from app.config import settings
from app.database import get_db
from app.models import Correction, CorrectionVersion, Meme, User

router = APIRouter()

P = "/photo-sync"
DECISIONS = 100


def enabled() -> bool:
    return photo_sync.enabled() and profiles.has_module("corrections", settings.PROFILE)


def _on():
    if not enabled():
        raise HTTPException(404, "Not found")


def auto(c: Correction) -> bool:
    """What accept-above takes (app/api/corrections.py `accept_above`): correctable, no face or
    text in the region, and not glare, whose fill is generated."""
    return bool(c.correctable and not c.review and c.kind != "glare")


def _mine(meme: Optional[Meme], user: User) -> bool:
    return bool(meme is not None and meme.uploader_id == user.id and meme.companion_of is None
                and meme.binned_at is None)


def _finding(c: Correction, meme: Meme) -> dict:
    return {"id": c.id, "uri": feed.uri(meme.id), "sha256": meme.content_hash, "kind": c.kind,
            "confidence": round(float(c.confidence), 4), "review": bool(c.review),
            "correctable": bool(c.correctable), "auto": auto(c), "state": c.state}


async def _own_finding(db: AsyncSession, cid, user: User) -> tuple[Optional[Correction], Optional[Meme]]:
    if not isinstance(cid, int) or isinstance(cid, bool):
        return None, None
    c = await db.get(Correction, cid)
    meme = await db.get(Meme, c.meme_id) if c else None
    return (c, meme) if _mine(meme, user) else (None, None)


@router.get(P + "/corrections")
async def findings(state: str = Query("proposed", pattern="^(proposed|accepted)$"),
                   uri: Optional[str] = Query(None, max_length=255),
                   after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=photo_sync.BATCH),
                   db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    q = (select(Correction, Meme).join(Meme, Meme.id == Correction.meme_id)
         .where(Correction.state == state, Correction.id > after, Meme.uploader_id == user.id,
                Meme.companion_of.is_(None), Meme.binned_at.is_(None)))
    if uri is not None:
        q = q.where(Correction.meme_id == (photo_sync._id(uri) or -1))
    rows = (await db.execute(q.order_by(Correction.id).limit(limit + 1))).all()
    page = rows[:limit]
    return {"items": [_finding(c, m) for c, m in page],
            "next": page[-1][0].id if len(rows) > limit else None}


@router.get(P + "/corrections/{cid}/preview")
async def preview(cid: int, side: str = Query("before", pattern="^(before|after)$"),
                  db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    c, meme = await _own_finding(db, cid, user)
    if c is None:
        raise HTTPException(404, "Not found")
    png = await run_in_threadpool(corrections.preview, meme, c, side == "after")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


class Decision(BaseModel):
    id: object = None
    decision: object = None


class DecideIn(BaseModel):
    decisions: list[Decision] = Field(..., min_length=1, max_length=DECISIONS)


def _changes(touched: dict, was: dict) -> list[dict]:
    return [{"uri": feed.uri(m.id), "corrected": m.corrected_hash}
            for mid, m in touched.items() if m.corrected_hash != was[mid]]


@router.post(P + "/corrections/decide")
async def decide(body: DecideIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Per decision, in the order sent. Accepting an accepted one, or rejecting a rejected one,
    is `done` and changes nothing; each touched item is recomposed once, after all of them."""
    _on()
    out, touched, was = [], {}, {}
    for d in body.decisions:
        if d.decision not in ("accept", "reject"):
            out.append({"id": d.id, "result": "refused", "reason": "invalid", "state": None})
            continue
        c, meme = await _own_finding(db, d.id, user)
        if c is None:
            out.append({"id": d.id, "result": "refused", "reason": "unknown", "state": None})
            continue
        if d.decision == "accept" and not c.correctable:
            out.append({"id": c.id, "result": "refused", "reason": "not_correctable", "state": c.state})
            continue
        want = "accepted" if d.decision == "accept" else "rejected"
        if c.state != want:
            _decide(c, want, user)
            touched[meme.id] = meme
            was.setdefault(meme.id, meme.corrected_hash)
        out.append({"id": c.id, "result": "done", "reason": None, "state": c.state})
    for meme in touched.values():
        await recompose(db, meme)
    await db.commit()
    return {"items": out, "versions": _changes(touched, was)}


class AboveIn(BaseModel):
    min_confidence: float = Field(..., ge=0, le=1)
    uris: Optional[list[str]] = Field(None, min_length=1, max_length=photo_sync.BATCH)


@router.post(P + "/corrections/accept-above")
async def accept_above(body: AboveIn, db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    q = (select(Correction, Meme).join(Meme, Meme.id == Correction.meme_id)
         .where(Correction.state == "proposed", Correction.correctable == True,  # noqa: E712
                Correction.review == False, Correction.kind != "glare",  # noqa: E712
                Correction.confidence >= body.min_confidence, Meme.uploader_id == user.id,
                Meme.companion_of.is_(None), Meme.binned_at.is_(None)))
    if body.uris is not None:
        q = q.where(Correction.meme_id.in_([i for i in map(photo_sync._id, body.uris) if i is not None]))
    touched, was, n = {}, {}, 0
    for c, meme in (await db.execute(q)).all():
        _decide(c, "accepted", user)
        touched[meme.id] = meme
        was.setdefault(meme.id, meme.corrected_hash)
        n += 1
    for meme in touched.values():
        await recompose(db, meme)
    await db.commit()
    return {"accepted": n, "photos": len(touched), "versions": _changes(touched, was)}


@router.get(P + "/versions")
async def versions(after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=photo_sync.BATCH),
                   db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    rows = (await db.execute(select(CorrectionVersion).where(
        CorrectionVersion.user_id == user.id, CorrectionVersion.id > after)
        .order_by(CorrectionVersion.id).limit(limit + 1))).scalars().all()
    page = rows[:limit]
    return {"versions": [{"id": v.id, "uri": v.uri, "sha256": v.sha256, "corrected": v.corrected,
                          "at": photo_sync._iso(v.at)} for v in page],
            "next": page[-1].id if len(rows) > limit else None}


@router.get(P + "/versions/file")
async def version_file(uri: str = Query(..., max_length=255), corrected: str = Query("", max_length=64),
                       db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    _on()
    meme, _why = await photo_sync._own(db, user, uri)
    if not _mine(meme, user):
        return JSONResponse({"error": "unknown"}, 404)
    if not meme.corrected_hash or meme.corrected_hash != corrected.lower():
        return JSONResponse({"error": "changed"}, 404)
    p = corrections.path(meme)
    if not os.path.exists(p):
        # Derived and not exported (app/corrections.py): a restored library rebuilds it here.
        await recompose(db, meme)
        await db.commit()
        if meme.corrected_hash != corrected.lower():
            return JSONResponse({"error": "changed"}, 404)
    return FileResponse(p, media_type="image/png",
                        headers={"Cache-Control": "private, no-cache", "ETag": f'"{meme.corrected_hash}"'})
