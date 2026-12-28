"""Faces: the People menu and the corrections a person makes to the machine.

docs/architecture.md. `api/people.py` is naming who is in a photo by hand;
this is what the machine found (app/faces.py, app/facescan.py) and the few
verbs that put it right: name a person, move a face to somebody else, say a
face is NOT somebody, merge two people the machine kept apart, hide a stranger.

Every correction is `source='human'` and is never undone by a later pass; and
after each one `meme_person` is brought in step at once, so the tags under a
photo change while the person is still looking at them.

A face crop is cut from the original on request and never stored: it is a
view of a photo the reader may already see, not a new copy of a face.
Vectors never leave this router or this app.

SIGNED-IN ACCOUNTS ONLY, never the guest `get_reader` lets in where a
deployment allows one: a guest may look at a photo, but a menu of every
person in the household, by name, with their faces, is the household's.
"""
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import faces, facescan, profiles
from app.api.auth import get_current_active_user
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Face, Meme, Person, User, meme_person

log = get_logger("hmedia.faces.api")


def _require_module():
    """404 before authentication, as `people._require_module` explains."""
    if not facescan.enabled():
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(dependencies=[Depends(_require_module)])


def _face_out(f: Face, name: Optional[str] = None) -> dict:
    return {"id": f.id, "x": f.x / 10000, "y": f.y / 10000, "w": f.w / 10000, "h": f.h / 10000,
            "person_id": f.person_id, "name": name, "source": f.source}


@router.get("/status")
async def status(current_user: User = Depends(get_current_active_user)):
    return {k: facescan.status[k] for k in
            ("available", "running", "done", "total", "faces", "people", "model", "last")}


@router.get("/people")
async def people(
    hidden: bool = Query(False),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """The People menu: everybody with a face or a photo, best known first.

    Named people first, then the unnamed the machine grouped, each by how many
    photos they are in: the person the household photos most is the
    one somebody wants to name first, as in iOS Photos.
    """
    rows = (await db.execute(select(Person).where(Person.is_hidden.is_(hidden)))).scalars().all()
    photos = dict((await db.execute(
        select(meme_person.c.person_id, func.count(meme_person.c.meme_id))
        .join(Meme, Meme.id == meme_person.c.meme_id)
        .where(Meme.is_hidden.is_(False), Meme.binned_at.is_(None))
        .group_by(meme_person.c.person_id))).all())
    face_n = dict((await db.execute(
        select(Face.person_id, func.count(Face.id)).group_by(Face.person_id))).all())
    # A cover chosen by hand counts while that face is still theirs.
    chosen = set((await db.execute(select(Person.id).join(
        Face, Face.id == Person.cover_face_id).where(Face.person_id == Person.id))).scalars())
    best = dict((await db.execute(
        select(Face.person_id, Face.id)
        .order_by(Face.person_id, Face.quality, Face.score))).all())   # last wins: best
    out = []
    for p in rows:
        n = photos.get(p.id, 0)
        if not n and not face_n.get(p.id):
            continue
        out.append({"id": p.id, "name": p.name, "photo_count": n,
                    "face_count": face_n.get(p.id, 0),
                    "cover_face_id": p.cover_face_id if p.id in chosen else best.get(p.id),
                    "hidden": p.is_hidden})
    out.sort(key=lambda r: (r["name"] == "", -r["photo_count"], r["name"].lower()))
    waiting = (await db.execute(select(func.count(Face.id)).where(Face.person_id.is_(None)))).scalar_one()
    return {"people": out, "waiting": waiting}


@router.get("/of/{meme_id}")
async def faces_of(
    meme_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Who is in one photo: the machine's faces and every person named on it.

    `people` is the tags under the photo: one entry per person, from a
    face or from a person's own tagging, hidden people left out.
    """
    if (await db.get(Meme, meme_id)) is None:
        raise HTTPException(status_code=404, detail="Not found")
    rows = (await db.execute(
        select(Face, Person.name).outerjoin(Person, Person.id == Face.person_id)
        .where(Face.meme_id == meme_id).order_by(Face.x))).all()
    tagged = (await db.execute(
        select(Person.id, Person.name, meme_person.c.source)
        .join(meme_person, meme_person.c.person_id == Person.id)
        .where(meme_person.c.meme_id == meme_id, Person.is_hidden.is_(False))
        .order_by(meme_person.c.x))).all()
    return {"meme_id": meme_id,
            "faces": [_face_out(f, n) for f, n in rows],
            "people": [{"id": i, "name": n, "source": s} for i, n, s in tagged]}


def _crop(path: str, box) -> bytes:
    im = faces._open(path)
    W, H = im.size
    x, y, w, h = (v / 10000 for v in box)
    cx, cy = (x + w / 2) * W, (y + h / 2) * H
    side = max(w * W, h * H) * 1.4
    left, top = max(0, cx - side / 2), max(0, cy - side / 2)
    out = im.crop((int(left), int(top), int(min(W, left + side)), int(min(H, top + side))))
    out.thumbnail((192, 192))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=85)
    return buf.getvalue()


@router.get("/{face_id}/crop")
async def crop(
    face_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    f = await db.get(Face, face_id)
    if f is None:
        raise HTTPException(status_code=404, detail="Not found")
    m = await db.get(Meme, f.meme_id)
    if m is None or m.is_hidden:
        raise HTTPException(status_code=404, detail="Not found")
    path = facescan._source_path(m.mime_type, m.filename, m.content_hash)
    if not path:
        raise HTTPException(status_code=404, detail="Not found")
    data = await run_in_threadpool(_crop, path, (f.x, f.y, f.w, f.h))
    # Private: a face is somebody's. A day is long enough to scroll a menu
    # twice and short enough that a hidden photo's face stops showing.
    return Response(data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


class AssignIn(BaseModel):
    person_id: Optional[int] = None
    # A new person by name, for "this is somebody not in the list yet".
    name: Optional[str] = Field(None, max_length=120)


async def _settle(db) -> None:
    await facescan.sync_appearances(db)
    await db.commit()


@router.post("/{face_id}/assign")
async def assign(
    face_id: int,
    body: AssignIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """This face is that person. A person's word: never moved by a pass."""
    f = await db.get(Face, face_id)
    if f is None:
        raise HTTPException(status_code=404, detail="Not found")
    if body.person_id is not None:
        if (await db.get(Person, body.person_id)) is None:
            raise HTTPException(status_code=400, detail="No such person")
        pid = body.person_id
    elif body.name and body.name.strip():
        p = Person(name=body.name.strip())
        db.add(p)
        await db.flush()
        pid = p.id
    else:
        raise HTTPException(status_code=422, detail="person_id or name")
    f.person_id, f.source, f.rejected_person_id = pid, "human", None
    await _settle(db)
    log.info("face_assigned", extra={"face_id": face_id, "person_id": pid, "user_id": current_user.id})
    return {"face_id": face_id, "person_id": pid}


@router.post("/{face_id}/reject")
async def reject(
    face_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Not this person. The face is never put back with them; said of a second
    person too, it is not put with anybody (`facescan.NOBODY`)."""
    f = await db.get(Face, face_id)
    if f is None:
        raise HTTPException(status_code=404, detail="Not found")
    again = f.rejected_person_id is not None and f.person_id != f.rejected_person_id
    if again or f.person_id is not None:
        f.rejected_person_id = facescan.NOBODY if again else f.person_id
    f.person_id, f.source = None, "human"
    await _settle(db)
    return {"face_id": face_id, "person_id": None}


class NameIn(BaseModel):
    name: str = Field(..., max_length=120)


@router.put("/people/{person_id}/name")
async def rename(
    person_id: int,
    body: NameIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """The name field under a face in the People menu. Empty = unnamed again.

    A name already used by another person who has faces is NOT merged
    silently: two people can share a name. The client offers the merge.
    """
    p = await db.get(Person, person_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Not found")
    p.name = body.name.strip()
    await db.commit()
    same = []
    if p.name:
        same = (await db.execute(select(Person.id).where(
            func.lower(Person.name) == p.name.lower(), Person.id != p.id))).scalars().all()
    return {"id": p.id, "name": p.name, "same_name": same}


class MergeIn(BaseModel):
    into: int


@router.post("/people/{person_id}/merge")
async def merge(
    person_id: int,
    body: MergeIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Two people the machine kept apart are one. Everything moves to `into`."""
    if person_id == body.into:
        raise HTTPException(status_code=400, detail="Same person")
    src, dst = await db.get(Person, person_id), await db.get(Person, body.into)
    if src is None or dst is None:
        raise HTTPException(status_code=404, detail="Not found")
    for pid in (src.id, dst.id):
        await facescan.pin(db, pid)
    await db.execute(update(Face).where(Face.person_id == person_id).values(person_id=dst.id))
    await db.execute(update(Face).where(Face.rejected_person_id == person_id)
                     .values(rejected_person_id=dst.id))
    # meme_person rows move unless `into` is already on that photo.
    already = select(meme_person.c.meme_id).where(meme_person.c.person_id == dst.id)
    await db.execute(update(meme_person).where(
        meme_person.c.person_id == person_id, ~meme_person.c.meme_id.in_(already))
        .values(person_id=dst.id))
    await db.execute(delete(meme_person).where(meme_person.c.person_id == person_id))
    if not dst.name and src.name:
        dst.name = src.name
    await db.delete(src)
    await _settle(db)
    log.info("people_merged", extra={"from": person_id, "into": dst.id, "user_id": current_user.id})
    return {"id": dst.id, "name": dst.name}


class HiddenIn(BaseModel):
    hidden: bool


@router.put("/people/{person_id}/hidden")
async def set_hidden(
    person_id: int,
    body: HiddenIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    p = await db.get(Person, person_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Not found")
    p.is_hidden = body.hidden
    await _settle(db)
    return {"id": p.id, "hidden": p.is_hidden}


class CoverIn(BaseModel):
    face_id: int


@router.put("/people/{person_id}/cover")
async def set_cover(
    person_id: int,
    body: CoverIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    p = await db.get(Person, person_id)
    f = await db.get(Face, body.face_id)
    if p is None or f is None or f.person_id != p.id:
        raise HTTPException(status_code=404, detail="Not found")
    p.cover_face_id = f.id
    await db.commit()
    return {"id": p.id, "cover_face_id": f.id}


@router.get("/people/{person_id}")
async def person_faces(
    person_id: int,
    limit: int = Query(200, ge=1, le=1000),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """One person: their faces, newest photo first, for "not this person"."""
    p = await db.get(Person, person_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Not found")
    rows = (await db.execute(
        select(Face).join(Meme, Meme.id == Face.meme_id)
        .where(Face.person_id == person_id, Meme.is_hidden.is_(False), Meme.binned_at.is_(None))
        .order_by(Face.meme_id.desc()).limit(limit))).scalars().all()
    return {"id": p.id, "name": p.name, "hidden": p.is_hidden,
            "faces": [dict(_face_out(f, p.name), meme_id=f.meme_id) for f in rows]}
