"""Widgets and wallpapers (contract 2.29, hmkit contract/spec.md §11 `widgets`, `wallpaper`): what
HMC puts on a home screen, a lock screen, a TV or a desktop for the person.

Two cards, both `image` and `personal` (a photo is the person's, not the room's), each left out
when it has nothing to show:

- `on-this-day`: a picture taken on today's date in an earlier year, one per day.
- `favourite`: one of the person's favourites, one per hour.

Both have role `photo` on every profile, so a phone's Photo widget offers them under this app's name.

Wallpaper sources: the favourites, and every album when the deployment has albums. Only still
pictures the person may see, never a video.

`api/hm/picture/<id>?w=&h=` answers the smallest copy that covers the asked size: `card` (640),
`display` (1280), or `wallpaper` (2880, made on first request and kept, app/renditions.py). A
picture below the size floor in a format a screen can take is its own copy; any other original
(HEIC) is never sent, its wallpaper copy is.

Every GET changes nothing, apart from writing a wallpaper copy the first time one is asked for.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feed, renditions
from app.api import collections
from app.api.memes import may_see, visible_only
from app.api.routing import _person
from app.api.views import _t
from app.database import get_db
from app.models import Collection, Meme, User

router = APIRouter()

# A day, not immutable: an accepted correction changes the picture behind the same URL.
CACHE = {"Cache-Control": "private, max-age=86400"}

SOURCES = 20
IMAGES = 200
# Smallest first: the first whose long edge covers the asked size wins.
LADDER = (("card", renditions.SIZES["card"]), ("display", renditions.SIZES["display"]),
          ("wallpaper", renditions.ON_DEMAND["wallpaper"]))


def _stills(user: User):
    return visible_only(select(Meme), user).where(~Meme.mime_type.like("video/%"))


def _picture(meme_id: int) -> str:
    return f"api/hm/picture/{meme_id}"


def _card(card_id: str, title_key: str, meme: Meme, caption: Optional[str]) -> dict:
    data = {"image": _picture(meme.id), **({"caption": caption[:80]} if caption else {})}
    return {"id": card_id, "role": "photo", "title": {k: v[:40] for k, v in _t(title_key).items()},
            "template": "image", "data": data, "uri": feed.uri(meme.id),
            "sensitivity": "personal", "refresh": 3600}


async def _pick(db: AsyncSession, query, turn: int) -> Optional[Meme]:
    """One row of `query`, the same one for the same `turn`: stable for a card's refresh."""
    n = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    if not n:
        return None
    return (await db.execute(query.order_by(Meme.id).offset(turn % n).limit(1))).scalars().first()


async def cards(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    out = []
    today = now.date()
    earlier = _stills(user).where(
        func.strftime("%m-%d", Meme.file_created_at) == today.strftime("%m-%d"),
        func.strftime("%Y", Meme.file_created_at) < today.strftime("%Y"))
    if (m := await _pick(db, earlier, today.toordinal())) is not None:
        out.append(_card("on-this-day", "widget.on_this_day", m, f"{m.file_created_at:%d.%m.%Y}"))
    favourites = _stills(user).where(Meme.is_favorite == True)  # noqa: E712
    if (m := await _pick(db, favourites, today.toordinal() * 24 + now.hour)) is not None:
        out.append(_card("favourite", "widget.favourite", m, None))
    return out


@router.get("/widgets")
async def widgets(user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    return {"cards": await cards(db, user, datetime.now())}


async def _albums(db: AsyncSession) -> list[Collection]:
    if not collections.enabled():
        return []
    return list((await db.execute(
        select(Collection).order_by(Collection.id.desc()).limit(SOURCES - 1))).scalars())


@router.get("/wallpaper")
async def wallpaper(source: Optional[str] = Query(None, max_length=64),
                    user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    if source is None:
        return {"sources": [{"id": "favourites", "title": _t("wallpaper.favourites")}]
                + [{"id": f"album-{c.id}", "title": {"en": c.title}} for c in await _albums(db)]}
    if source == "favourites":
        rows = (await db.execute(_stills(user).where(Meme.is_favorite == True)  # noqa: E712
                                 .order_by(Meme.id.desc()).limit(IMAGES))).scalars()
        ids = [m.id for m in rows]
    elif source.startswith("album-") and source[6:].isdigit() and collections.enabled():
        c = await db.get(Collection, int(source[6:]))
        if c is None:
            raise HTTPException(404, "unknown source")
        order = [e.meme_id for e in c.entries]
        seen = set((await db.execute(_stills(user).with_only_columns(Meme.id)
                                     .where(Meme.id.in_(order)))).scalars())
        ids = [i for i in order if i in seen][:IMAGES]
    else:
        raise HTTPException(404, "unknown source")
    return {"images": [{"id": str(i), "image": _picture(i), "uri": feed.uri(i)} for i in ids]}


@router.get("/picture/{meme_id}")
async def picture(meme_id: int, w: int = Query(1280, ge=1, le=8192), h: int = Query(1280, ge=1, le=8192),
                  user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    meme = await db.get(Meme, meme_id)
    if meme is None or not may_see(meme, user) or (meme.mime_type or "").startswith("video/"):
        raise HTTPException(404, "no picture")
    edge = max(w, h)
    size = next((name for name, px in LADDER if px >= edge), "wallpaper")
    path = await run_in_threadpool(renditions.ensure, meme, size)
    if path is None:
        from app import corrections
        src = corrections.source(meme)
        # An accepted correction is a PNG (app/corrections.py), whatever the upload was.
        mime = "image/png" if meme.corrected_hash and src.endswith(".png") else meme.mime_type
        if mime in renditions.SHOWABLE and os.path.exists(src):
            return FileResponse(src, media_type=mime, headers=CACHE)
        path = await run_in_threadpool(renditions.ensure, meme, "wallpaper")
    if path is None:
        raise HTTPException(404, "no picture")
    return FileResponse(path, media_type="image/jpeg", headers=CACHE)
