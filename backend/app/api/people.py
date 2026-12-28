"""Who is in a photo.

WHY A TABLE AND NOT A TAG. A tag is a word. A person has a name spelled more
than one way, an identity that exists outside this app, and — the part a tag
can never carry — a claim that two pictures show the *same human*. Storing
`Наташа` as a tag means the archive cannot tell one Наташа from another, cannot
know she is `Natasha` on the photo somebody else labelled, and has nowhere
to record that she is the person the family tree calls `I0042`.

**OWN PEOPLE SET, FEDERATION-READY FROM THE FIRST ROW.** Those are not in
tension. hmfoto grows its own people and must work with nothing else installed,
on a stranger's box, with no family tree anywhere. The entire coupling is one
nullable string — `federated_uri` — naming the same human somewhere else.

**A URI, not a foreign key and not an id.** A foreign key needs the other
database; an id needs to know whose it is. A URI carries its own authority, so
a link to hmtree, to a Wikidata item and to a row in somebody's spreadsheet are
the same kind of statement, and an app nobody has written can be pointed at
without changing a column. That is `hmkit blocks/federation.md`: loose coupling
only, generic enough that another app plugs in.

**NOTHING IS FETCHED ON THE REQUEST PATH.** A cached `label` may be stale; the
alternative is a screen that cannot draw a caption while the other app is down,
which is most of what a hard dependency means in practice.

**A BOX IS FRACTIONS OF THE PICTURE, NEVER PIXELS** — see `models.meme_person`.
And it is optional: "she is in this photo" is worth recording long before
anybody draws a rectangle round her, and a schema that demands the rectangle
first is one nobody fills in.
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import facescan, profiles
from app.api.auth import get_current_active_user, get_reader
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Face, Meme, Person, User, meme_person

log = get_logger("hmedia.people")

def _enabled() -> bool:
    return profiles.has_module("people", settings.PROFILE)


def _require_module():
    """404 BEFORE authentication, which is why this is a ROUTER dependency.

    A guard called inside a handler runs AFTER `Depends(get_reader)` has
    already rejected an anonymous caller, so a deployment without the module
    answered **401** - an authentication-shaped refusal, which confirms there
    is something here worth coming back for. That is exactly what the "404,
    never 403" rule is about.

    It was invisible to the tests because every test sends a credential: with
    a token the auth dependency succeeds, the handler runs, and the guard
    returns the 404 the test asserted. Measured on the live deployments
    instead - `/api/people/` was 401 on all four, including the three whose
    profile has no such module.

    A router-level dependency is solved before the endpoint's own parameter
    dependencies, so this fires first for everybody.
    """
    if not _enabled():
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(dependencies=[Depends(_require_module)])



def _alias_list(raw: Optional[str]) -> List[str]:
    return [a.strip() for a in (raw or "").splitlines() if a.strip()]


def _out(person: Person, count: Optional[int] = None) -> dict:
    return {
        "id": person.id,
        "name": person.name,
        "aliases": _alias_list(person.aliases),
        "note": person.note,
        "federated_uri": person.federated_uri,
        # The cached label is returned WITH the time it was taken, so a client
        # can say "as of last Tuesday" rather than presenting a stale name as
        # current. A cache that hides its age is one people trust too much.
        "label": person.label,
        "label_checked_at": (person.label_checked_at.isoformat()
                             if person.label_checked_at else None),
        "photo_count": count,
    }


class PersonIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    aliases: Optional[List[str]] = None
    note: Optional[str] = None
    federated_uri: Optional[str] = Field(None, max_length=500)

    @field_validator("federated_uri")
    @classmethod
    def _uri(cls, v):
        """`http(s)` only, and that is a security control rather than tidiness.

        A `file:` or `javascript:` URI stored here would be rendered as a link
        on a page the family opens. The scheme allowlist is the whole check —
        this app never DEREFERENCES the URI on its own, which is the other half
        of not turning a text box into an SSRF primitive.
        """
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not (v.startswith("https://") or v.startswith("http://")):
            raise ValueError("A federated URI must be http:// or https://")
        return v


class AppearsIn(BaseModel):
    person_id: int
    # Fractions of the picture, 0..1. Stored as integers of a ten-thousandth
    # so the column stays exact and small; the client sends floats.
    x: Optional[float] = None
    y: Optional[float] = None
    w: Optional[float] = None
    h: Optional[float] = None


def _box(v: Optional[float]) -> Optional[int]:
    if v is None:
        return None
    return max(0, min(10000, round(float(v) * 10000)))


@router.get("/")
async def list_people(
    q: Optional[str] = Query(None, max_length=120),
    current_user: User = Depends(get_reader),
    db: AsyncSession = Depends(get_db),
):
    """Everybody, with how many photos each appears in.

    The count is what makes the list a decision rather than a row of names —
    the same reason a project tab carries one.
    """
    stmt = select(Person).order_by(Person.name)
    if q:
        like = f"%{q.strip()}%"
        # Aliases are searched too, or somebody who typed `Natasha` cannot find
        # the person this archive calls `Наташа`.
        stmt = stmt.where(or_(Person.name.ilike(like), Person.aliases.ilike(like)))
    people = (await db.execute(stmt)).scalars().all()

    counts = dict((await db.execute(
        select(meme_person.c.person_id, func.count(meme_person.c.meme_id))
        .group_by(meme_person.c.person_id)
    )).all())
    return {"people": [_out(p, counts.get(p.id, 0)) for p in people]}


@router.post("/")
async def create_person(
    body: PersonIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """A new person.

    The NAME is not unique — two people genuinely share one, and refusing the
    second is worse than showing two rows. The `federated_uri` is, because two
    rows claiming to be the same human elsewhere is a contradiction rather than
    a coincidence.
    """
    person = Person(
        name=body.name.strip(),
        aliases="\n".join(a.strip() for a in (body.aliases or []) if a.strip()) or None,
        note=(body.note or "").strip() or None,
        federated_uri=body.federated_uri,
    )
    db.add(person)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409,
                            detail="Somebody is already linked to that address")
    await db.commit()
    log.info("person_created", extra={"person_id": person.id,
                                      "user_id": current_user.id})
    return _out(person, 0)


@router.patch("/{person_id}")
async def edit_person(
    person_id: int,
    body: PersonIn,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    person = (await db.execute(select(Person).where(Person.id == person_id))).scalar_one_or_none()
    if person is None:
        raise HTTPException(status_code=404, detail="Not found")
    person.name = body.name.strip()
    person.aliases = "\n".join(a.strip() for a in (body.aliases or []) if a.strip()) or None
    person.note = (body.note or "").strip() or None
    if person.federated_uri != body.federated_uri:
        person.federated_uri = body.federated_uri
        # The cached label belonged to the OLD address. Keeping it would show
        # one person's name beside another person's link.
        person.label = None
        person.label_checked_at = None
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409,
                            detail="Somebody is already linked to that address")
    await db.commit()
    return _out(person)


@router.delete("/{person_id}")
async def delete_person(
    person_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Forget a person, keeping every photo.

    Deleting somebody must never delete a picture. They were in the room
    whether or not this archive still names them — the same rule hmtrip
    applies when an account is removed and the traveller stays on the flight.
    """
    person = (await db.execute(select(Person).where(Person.id == person_id))).scalar_one_or_none()
    if person is None:
        raise HTTPException(status_code=404, detail="Not found")
    await db.execute(delete(meme_person).where(meme_person.c.person_id == person_id))
    await db.delete(person)
    await db.commit()
    log.info("person_deleted", extra={"person_id": person_id,
                                      "user_id": current_user.id})
    return {"deleted": person_id}


@router.get("/{person_id}/photos")
async def photos_of(
    person_id: int,
    limit: int = Query(60, ge=1, le=200),
    current_user: User = Depends(get_reader),
    db: AsyncSession = Depends(get_db),
):
    # Hidden rows are absent here as everywhere else. Six routes could reach a
    # meme when `test_hidden_and_bulk` was written; every new one has to be
    # counted in, or hiding something hides it from one screen and not another.
    rows = (await db.execute(
        select(Meme.id, Meme.filename)
        .join(meme_person, meme_person.c.meme_id == Meme.id)
        .where(meme_person.c.person_id == person_id, Meme.is_hidden.is_(False),
               Meme.companion_of.is_(None), Meme.binned_at.is_(None))  # a part opens as "not found" (hmedia#229)
        .order_by(Meme.id.desc()).limit(limit)
    )).all()
    return {"person_id": person_id,
            "photos": [{"id": r[0], "filename": r[1]} for r in rows]}


@router.put("/appearances/{meme_id}")
async def set_appearances(
    meme_id: int,
    people: List[AppearsIn],
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Who is in this photo, as the whole answer.

    A PUT rather than add/remove verbs: the screen shows every person on the
    picture at once, so the thing being saved is the whole list. Add-and-remove
    would need the client to diff against what it last saw, and two people
    editing one photo would each silently undo the other.

    Every row written here is `source='human'`, which is the guard automatic
    detection will need when it exists: a machine may write over a machine,
    nothing writes over a person.
    """
    meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one_or_none()
    if meme is None:
        raise HTTPException(status_code=404, detail="Not found")

    wanted = {p.person_id: p for p in people}
    known = set((await db.execute(
        select(Person.id).where(Person.id.in_(wanted.keys() or [0]))
    )).scalars().all())
    unknown = sorted(set(wanted) - known)
    if unknown:
        # Reported rather than silently dropped: a client sending an id that
        # does not exist has a bug, and answering 200 hides it.
        raise HTTPException(status_code=400,
                            detail=f"No such person: {unknown}")

    # A person taken OFF the photo by hand: the machine's face of them
    # here is "not this person" from now on, or the next face pass would put
    # the tag straight back (app/facescan.py).
    await db.execute(update(Face).where(
        Face.meme_id == meme_id, Face.person_id.is_not(None),
        Face.person_id.not_in(list(wanted) or [0]))
        .values(rejected_person_id=case(
            (Face.rejected_person_id.is_(None), Face.person_id), else_=facescan.NOBODY),
            person_id=None, source="human"))
    await db.execute(delete(meme_person).where(meme_person.c.meme_id == meme_id))
    for pid, p in wanted.items():
        await db.execute(insert(meme_person).values(
            meme_id=meme_id, person_id=pid,
            x=_box(p.x), y=_box(p.y), w=_box(p.w), h=_box(p.h),
            source="human"))
    await db.commit()
    log.info("appearances_set", extra={"meme_id": meme_id, "n": len(wanted),
                                       "user_id": current_user.id})
    return {"meme_id": meme_id, "people": sorted(wanted)}
