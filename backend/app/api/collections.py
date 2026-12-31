"""Collections: an ordered set of items with chapter names (hmedia#233).

docs/architecture.md has the shape and the reasons. In short: every
signed-in person sees every collection, its items filtered by `visible_only`;
the owner or an admin replaces or deletes it; a replace is one `PUT` of title,
items and chapters, so a republish through HMC's relay is one write and keeps
the uri. Chapters are lines `<position>: <name>` (contract 1.39 `lines`).

Made and edited by hand (hmedia#262, the plan's step E): a rename is a `PATCH`
of the title alone, and the photo list's select mode adds to, removes from or
starts an album (`many` actions), so a client without 1.39's `items` input
still has every control but reordering.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feed, mount, profiles
from app.api.memes import visible_only
from app.api.routing import _person
from app.config import settings
from app.database import get_db
from app.models import Collection, CollectionItem, Meme, SyncLog, User

router = APIRouter()

COLLECTIONS = "api/hm/collections"
KIND = "collection"
TITLE_MAX = 200
ITEMS_MAX = 2000
CHAPTER = re.compile(r"^(\d+):\s*(\S.*)$")


def enabled() -> bool:
    return profiles.has_module("collections", settings.PROFILE)


def _on():
    if not enabled():
        raise HTTPException(404, "no collections here")


def uri(cid: int) -> str:
    return f"hm://{mount.APP_ID}/{KIND}/{cid}"


def _etag(c: Collection) -> str:
    return f'"{c.rev}"'


async def _visible(db: AsyncSession, user: User, ids: list[int]) -> list[int]:
    """The ids among `ids` this reader may see, in the order given."""
    if not ids:
        return []
    seen = set((await db.execute(visible_only(select(Meme.id).where(Meme.id.in_(ids)), user))).scalars())
    return [i for i in ids if i in seen]


async def _shown(db: AsyncSession, user: User, c: Collection) -> list[tuple[int, Optional[str]]]:
    """(item id, chapter starting there) for each item this reader may see,
    in album order. A chapter whose first photo is hidden starts at the next
    one shown, so the views and the web page draw the same headings."""
    seen = set(await _visible(db, user, [e.meme_id for e in c.entries]))
    out, pending = [], None
    for e in c.entries:
        pending = e.chapter or pending
        if e.meme_id in seen:
            out.append((e.meme_id, pending))
            pending = None
    return out


async def _item(db: AsyncSession, user: User, c: Collection) -> dict:
    """One Item (§13). The items and chapters a reader cannot see drop out."""
    pairs = await _shown(db, user, c)
    shown = [i for i, _ in pairs]
    chapters = [f"{n}: {name}" for n, (_, name) in enumerate(pairs, 1) if name]
    return {
        "id": str(c.id),
        "title": c.title,
        "count": len(shown),
        "cover": f"api/memes/{shown[0]}/thumbnail?o=1" if shown else None,
        "items": [feed.uri(i) for i in shown],
        "chapters": chapters,
        **({"mine": c.owner_id == user.id} if _albums_sync() else {}),
    }


def _albums_sync() -> bool:
    """`mine` on every album Item where the app declares album rows (contract 1.67 §17 Albums):
    a device syncs only its person's own albums."""
    from app.api import photo_sync
    return photo_sync.enabled()


def _answer(item: dict, c: Collection, status: int = 200) -> JSONResponse:
    return JSONResponse(item, status_code=status, headers={"ETag": _etag(c)})


async def _one(db: AsyncSession, cid: str) -> Collection:
    c = await db.get(Collection, int(cid)) if cid.isdigit() else None
    if c is None:
        raise HTTPException(404, "no such collection")
    return c


async def _log(db: AsyncSession, cid: int, deleted: bool = False) -> int:
    """Take the next revision for this collection (§16): its old row goes, a
    new one is added, so the log holds each uri once at its latest."""
    await db.execute(delete(SyncLog).where(SyncLog.uri == uri(cid)))
    row = SyncLog(uri=uri(cid), deleted=deleted)
    db.add(row)
    await db.flush()
    return row.rev


async def _seed(db: AsyncSession) -> None:
    """Collections made before the log (6.35.0) get their first row, oldest first."""
    have = select(SyncLog.uri)
    for c in (await db.execute(select(Collection).order_by(Collection.id))).scalars():
        if (await db.execute(have.where(SyncLog.uri == uri(c.id)))).first() is None:
            c.rev = await _log(db, c.id)
    await db.commit()


async def _for_write(request: Request, db: AsyncSession, user: User, cid: str) -> Collection:
    """The collection a replace or delete acts on, with §16's If-Match: 410 and
    the tombstone for one deleted since, 412 with the current item for another
    rev; nothing written in either case."""
    c = await db.get(Collection, int(cid)) if cid.isdigit() else None
    want = request.headers.get("if-match")
    if want is not None:
        want = want.strip()
        if not (len(want) > 2 and want[0] == want[-1] == '"' and want[1:-1].isdigit()):
            raise HTTPException(400, 'If-Match: a quoted revision, "<rev>"')
    if c is None:
        gone = (await db.execute(select(SyncLog).where(SyncLog.uri == uri(int(cid)), SyncLog.deleted.is_(True))
                                 )).scalar_one_or_none() if cid.isdigit() and want is not None else None
        if gone is not None:
            return JSONResponse({"error": "deleted since it was read", "tombstone":
                                 {"uri": gone.uri, "rev": gone.rev, "deleted": True}}, status_code=410)
        raise HTTPException(404, "no such collection")
    _may_change(c, user)
    if want is not None and want != _etag(c):
        return JSONResponse({"error": "changed since it was read", "rev": c.rev,
                             "current": await _item(db, user, c)}, status_code=412, headers={"ETag": _etag(c)})
    return c


def _may_change(c: Collection, user: User) -> None:
    if not (user.is_admin or c.owner_id == user.id):
        raise HTTPException(403, "only its owner or an admin")


async def _body(request: Request, db: AsyncSession, user: User) -> tuple[str, list[int], dict[int, str]]:
    """title, item ids in order, {position: chapter name}; 400 and nothing
    written for any value refused (§13: the app still checks)."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    if not isinstance(body, dict):
        raise HTTPException(400, "a JSON object expected")
    title = body.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_MAX:
        raise HTTPException(400, f"title: a text of 1 to {TITLE_MAX} characters")
    raw = body.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > ITEMS_MAX:
        raise HTTPException(400, f"items: a list of 1 to {ITEMS_MAX} ids")
    if not all(isinstance(x, str) and x.isdigit() for x in raw):
        raise HTTPException(400, "items: each an item's id")
    ids = [int(x) for x in raw]
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "items: an id twice")
    if len(await _visible(db, user, ids)) != len(ids):
        raise HTTPException(400, "items: an id that is no item you may see")
    lines = body.get("chapters", [])
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        raise HTTPException(400, "chapters: a list of lines")
    chapters, last = {}, 0
    for line in lines:
        m = CHAPTER.match(line) if "\n" not in line and "\r" not in line else None
        if not m:
            raise HTTPException(400, f"chapters: {line[:40]!r} is not '<position>: <name>'")
        at, name = int(m.group(1)), m.group(2).strip()
        if not last < at <= len(ids):
            raise HTTPException(400, "chapters: positions ascending, each within items")
        if len(name) > TITLE_MAX:
            raise HTTPException(400, f"chapters: a name over {TITLE_MAX} characters")
        chapters[at], last = name, at
    return title.strip(), ids, chapters


def _pairs(ids: list[int], chapters: dict[int, str]) -> list[tuple[int, Optional[str]]]:
    return [(mid, chapters.get(n)) for n, mid in enumerate(ids, 1)]


def _fill(c: Collection, pairs: list[tuple[int, Optional[str]]]) -> None:
    c.entries = [CollectionItem(position=n, meme_id=mid, chapter=chapter)
                 for n, (mid, chapter) in enumerate(pairs, 1)]


async def _keep_hidden(db: AsyncSession, user: User, c: Collection,
                       pairs: list[tuple[int, Optional[str]]]) -> list[tuple[int, Optional[str]]]:
    """The editor's new order with every member they cannot see put back
    after the visible photo it followed (at the start when none), with its
    own chapter. A `PUT` names only what its sender can see, so without this
    an edit by someone who cannot see a hidden photo would drop it (#262)."""
    seen = set(await _visible(db, user, [e.meme_id for e in c.entries]))
    kept = {mid for mid, _ in pairs}
    after: dict[Optional[int], list[tuple[int, Optional[str]]]] = {}
    anchor = None
    for e in c.entries:
        if e.meme_id not in seen:
            after.setdefault(anchor, []).append((e.meme_id, e.chapter))
        elif e.meme_id in kept:
            anchor = e.meme_id
    out = list(after.get(None, []))
    for mid, chapter in pairs:
        out.append((mid, chapter))
        out.extend(after.get(mid, []))
    return out


async def _many(request: Request, db: AsyncSession, user: User) -> tuple[list[int], dict]:
    """A select-mode action's `ids` (§13 `many`), each a photo this person may
    see, distinct; and the rest of its body."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    if not isinstance(body, dict):
        raise HTTPException(400, "a JSON object expected")
    raw = body.get("ids")
    if not isinstance(raw, list) or not raw or len(raw) > ITEMS_MAX:
        raise HTTPException(400, f"ids: a list of 1 to {ITEMS_MAX} ids")
    if not all(isinstance(x, str) and x.isdigit() for x in raw):
        raise HTTPException(400, "ids: each an item's id")
    ids = [int(x) for x in raw]
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "ids: an id twice")
    if len(await _visible(db, user, ids)) != len(ids):
        raise HTTPException(400, "ids: an id that is no item you may see")
    return ids, body


async def _album(db: AsyncSession, user: User, body: dict) -> Collection:
    """The `album` input (an `item` of kind collection): 400 for none, 403 for
    one this person may not change."""
    cid = body.get("album")
    c = await db.get(Collection, int(cid)) if isinstance(cid, str) and cid.isdigit() else None
    if c is None:
        raise HTTPException(400, "album: no such album")
    _may_change(c, user)
    return c


@router.get("/collections/choices")
async def choices(user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    """The photo list's choice filter (§13 1.15): every collection, newest first."""
    _on()
    rows = (await db.execute(select(Collection.id, Collection.title).order_by(Collection.id.desc()))).all()
    return {"items": [{"id": str(i), "title": t} for i, t in rows]}


@router.get("/collections")
async def collection_list(after: Optional[str] = None, limit: str = "50",
                          user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    _on()
    if after is not None and not after.isdigit():
        raise HTTPException(400, "malformed after")
    if not limit.isdigit():
        raise HTTPException(400, "malformed limit")
    n = max(1, min(int(limit), 200))
    query = select(Collection)
    if after is not None:
        query = query.where(Collection.id < int(after))
    rows = list((await db.execute(query.order_by(Collection.id.desc()).limit(n + 1))).scalars())
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [await _item(db, user, c) for c in rows],
            "next": str(rows[-1].id) if more else None}


@router.get("/collections/{cid}")
async def collection_one(cid: str, user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    _on()
    c = await _one(db, cid)
    return _answer(await _item(db, user, c), c)


@router.post("/collections")
async def collection_create(request: Request, user: User = Depends(_person),
                            db: AsyncSession = Depends(get_db)):
    _on()
    title, ids, chapters = await _body(request, db, user)
    c = Collection(title=title, owner_id=user.id, rev=0)
    _fill(c, _pairs(ids, chapters))
    db.add(c)
    await db.flush()
    c.rev = await _log(db, c.id)
    await db.commit()
    await db.refresh(c)
    made = _answer(await _item(db, user, c), c, 201)
    made.headers["Location"] = uri(c.id)
    return made


@router.put("/collections/{cid}")
async def collection_replace(cid: str, request: Request, user: User = Depends(_person),
                             db: AsyncSession = Depends(get_db)):
    """A republish: title, items and chapters swapped in one transaction, the
    id kept. `If-Match` is §16's: 410 deleted, 412 another rev, nothing written."""
    _on()
    c = await _for_write(request, db, user, cid)
    if isinstance(c, JSONResponse):
        return c
    title, ids, chapters = await _body(request, db, user)
    pairs = await _keep_hidden(db, user, c, _pairs(ids, chapters))
    if len(pairs) > ITEMS_MAX:
        raise HTTPException(400, f"items: more than {ITEMS_MAX} with the ones kept")
    c.title = title
    c.rev = await _log(db, c.id)
    c.entries.clear()
    await db.flush()
    _fill(c, pairs)
    await db.commit()
    await db.refresh(c)
    return _answer(await _item(db, user, c), c)


@router.patch("/collections/{cid}")
async def collection_rename(cid: str, request: Request, user: User = Depends(_person),
                            db: AsyncSession = Depends(get_db)):
    """A rename (#262): the title alone, the id, members and chapters kept.
    `If-Match` as the replace's."""
    _on()
    c = await _for_write(request, db, user, cid)
    if isinstance(c, JSONResponse):
        return c
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    if not isinstance(body, dict) or set(body) != {"title"}:
        raise HTTPException(400, "a JSON object with title alone")
    title = body["title"]
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_MAX:
        raise HTTPException(400, f"title: a text of 1 to {TITLE_MAX} characters")
    c.title = title.strip()
    c.rev = await _log(db, c.id)
    await db.commit()
    await db.refresh(c)
    return _answer(await _item(db, user, c), c)


@router.post("/collections/add")
async def collection_add(request: Request, user: User = Depends(_person),
                         db: AsyncSession = Depends(get_db)):
    """Select mode's Add to album: the photos not already in it go to its end,
    in the order sent. Against the current order, so two people adding at
    once both land; one already in is skipped, so a repeat writes nothing."""
    _on()
    ids, body = await _many(request, db, user)
    c = await _album(db, user, body)
    have = {e.meme_id for e in c.entries}
    new = [i for i in ids if i not in have]
    if not new:
        return Response(status_code=204)
    if len(have) + len(new) > ITEMS_MAX:
        raise HTTPException(400, f"album: more than {ITEMS_MAX} photos")
    pairs = [(e.meme_id, e.chapter) for e in c.entries] + [(i, None) for i in new]
    c.rev = await _log(db, c.id)
    c.entries.clear()
    await db.flush()
    _fill(c, pairs)
    await db.commit()
    return Response(status_code=204)


@router.post("/collections/remove")
async def collection_remove(request: Request, user: User = Depends(_person),
                            db: AsyncSession = Depends(get_db)):
    """Select mode's Remove from album. Each id must be in it; the photos
    stay in the archive. A chapter that started at a removed photo starts at
    the next one kept, as `_shown` draws a hidden one's. Leaving no photo is
    refused: deleting the album is its own act."""
    _on()
    ids, body = await _many(request, db, user)
    c = await _album(db, user, body)
    gone = set(ids)
    if not gone <= {e.meme_id for e in c.entries}:
        raise HTTPException(400, "ids: a photo that is not in this album")
    pairs, pending = [], None
    for e in c.entries:
        if e.meme_id in gone:
            pending = e.chapter or pending
            continue
        pairs.append((e.meme_id, e.chapter or pending))
        pending = None
    if not pairs:
        raise HTTPException(400, "an album keeps at least one photo; delete the album instead")
    c.rev = await _log(db, c.id)
    c.entries.clear()
    await db.flush()
    _fill(c, pairs)
    await db.commit()
    return Response(status_code=204)


@router.post("/collections/new")
async def collection_new(request: Request, user: User = Depends(_person),
                         db: AsyncSession = Depends(get_db)):
    """Select mode's New album: a title and the photos in the order sent."""
    _on()
    ids, body = await _many(request, db, user)
    title = body.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_MAX:
        raise HTTPException(400, f"title: a text of 1 to {TITLE_MAX} characters")
    c = Collection(title=title.strip(), owner_id=user.id, rev=0)
    _fill(c, _pairs(ids, {}))
    db.add(c)
    await db.flush()
    c.rev = await _log(db, c.id)
    await db.commit()
    return Response(status_code=204)


@router.delete("/collections/{cid}")
async def collection_delete(cid: str, request: Request, user: User = Depends(_person),
                            db: AsyncSession = Depends(get_db)):
    """Leaves a tombstone in the log, so a phone removes its album (§16)."""
    _on()
    c = await _for_write(request, db, user, cid)
    if isinstance(c, JSONResponse):
        return c
    await _log(db, c.id, deleted=True)
    await db.delete(c)
    await db.commit()
    return Response(status_code=204)


async def _resources(db: AsyncSession, ids: list[int]) -> list[dict]:
    """Each shown photo's file, in album order (§16 Resource), in the photos'
    `originals` class (app/api/carried.py), so an album holds no file the
    person's budget does not; the sha256 is also how a phone knows a photo it
    holds, the photo's own Resource included."""
    from app.api import carried
    rows = {r.id: r for r in (await db.execute(
        select(Meme.id, Meme.content_hash, Meme.file_size, Meme.mime_type, Meme.file_created_at)
        .where(Meme.id.in_(ids)))).all()}
    return [{"path": f"api/memes/{i}/file", "sha256": rows[i].content_hash, "bytes": rows[i].file_size,
             "mime": rows[i].mime_type, "optional": True, "class": "originals",
             "at": carried.at(rows[i].file_created_at)} for i in ids if i in rows]


async def scope(db: AsyncSession, user: User) -> str:
    """Part of §16 scope (app/api/carried.py): what this reader may not see
    among all albums' photos. A photo hidden, shown again or deleted elsewhere
    moves it, and the client walks a snapshot; albums are few, so that is
    cheap, and no visibility path of the app has to remember the log
    (docs/architecture.md)."""
    members = sorted(set((await db.execute(select(CollectionItem.meme_id))).scalars()))
    hidden = sorted(set(members) - set(await _visible(db, user, members)))
    return "hidden:" + ",".join(map(str, hidden))


async def changes(db: AsyncSession, user: User, rows: list) -> dict:
    """The Change of each album log row (§16), by its rev."""
    out = {}
    for row in rows:
        c = None if row.deleted else await db.get(Collection, int(row.uri.rsplit("/", 1)[1]))
        if c is None:
            out[row.rev] = {"uri": row.uri, "rev": row.rev, "deleted": True}
            continue
        item = await _item(db, user, c)
        ids = [int(u.rsplit("/", 1)[1]) for u in item["items"]]
        out[row.rev] = {"uri": row.uri, "rev": row.rev, "item": item, "resources": await _resources(db, ids)}
    return out


async def seed(db: AsyncSession) -> None:
    if enabled():
        await _seed(db)


async def member_ids(db: AsyncSession, cid: str) -> list[int]:
    """The photo list's `?collection=<id>`: the ids in order; 404 for none."""
    if not enabled():
        raise HTTPException(400, "no collection filter here")
    c = await _one(db, cid)
    return [e.meme_id for e in c.entries]


async def web_order(db: AsyncSession, user: User, cid: str) -> list[tuple[int, Optional[str]]]:
    """The web gallery's `?collection=<id>` (step B): what `_shown` gives, so
    a heading lands on the same photo as in the views; 404 for none."""
    if not enabled():
        raise HTTPException(400, "no collection filter here")
    return await _shown(db, user, await _one(db, cid))


def entity(photo_kind: str) -> dict:
    """The views entity (§13); the actions carry localized labels and help."""
    from app.api.views import _form_input, _label, _t
    form = [
        _form_input("title", "string", _label("Title", "Название", "Titel")),
        _form_input("items", "items", _label("Photos", "Фото", "Fotos"), of=photo_kind),
        _form_input("chapters", "lines", _label("Chapters", "Главы", "Kapitel"), helps=_label(
            "One per line, '<position>: <name>', the position of its first photo",
            "По одной главе на строку: «<позиция>: <название>». Укажи позицию первого фото главы.",
            "Ein Kapitel pro Zeile: „<Position>: <Name>“. Verwende die Position des ersten Fotos.",
        )),
    ]
    return {
        "kind": KIND,
        "title": _t("albums.title"),
        "icon": KIND,
        "list": {"path": COLLECTIONS, "page": "cursor"},
        "detail": {"path": COLLECTIONS + "/{id}"},
        "fields": [
            {"key": "title", "type": "text", "role": "title", "label": _label("Title", "Название", "Titel")},
            {"key": "count", "type": "number", "role": "subtitle", "label": _label("Photos", "Фото", "Fotos")},
            {"key": "cover", "type": "image", "role": "thumb", "label": _label("Cover", "Обложка", "Titelbild")},
            {"key": "items", "type": "ref", "of": photo_kind, "many": True,
             "label": _label("Photos", "Фото", "Fotos")},
            {"key": "chapters", "type": "text", "many": True, "label": _label("Chapters", "Главы", "Kapitel")},
            *([{"key": "mine", "type": "bool", "label": _label("Mine", "Моё", "Meins")}] if _albums_sync() else []),
        ],
        "layouts": ["list"],
        "actions": [
            {"id": "create", "label": _t("albums.new"), "method": "POST",
             "path": COLLECTIONS, "form": form},
            {"id": "rename", "label": _t("albums.rename"), "method": "PATCH",
             "path": COLLECTIONS + "/{id}",
             "form": [_form_input("title", "string", _label("Title", "Название", "Titel"))]},
            # The id stays `replace`: HMCrunchy republishes through the relay
            # by it. The label says what a person does with it (#262).
            {"id": "replace", "label": _t("albums.edit_photos"), "method": "PUT",
             "path": COLLECTIONS + "/{id}", "form": form},
            # The album and its order go; every photo stays in the archive.
            {"id": "delete", "label": _t("albums.delete"), "method": "DELETE",
             "path": COLLECTIONS + "/{id}"},
        ],
    }


def photo_actions() -> list[dict]:
    """Select mode on the photo list (§13 `many`, #262): add to, remove from
    or start an album. `album` is an `item` input (1.30), drawn by clients
    that do not know 1.39's `items`."""
    from app.api.views import _form_input, _label, _t
    album = _form_input("album", "item", _label("Album", "Альбом", "Album"), of=KIND)
    return [
        {"id": "album-add", "label": _t("albums.add"), "method": "POST",
         "path": COLLECTIONS + "/add", "many": True, "form": [album]},
        {"id": "album-remove", "label": _t("albums.remove"),
         "method": "POST", "path": COLLECTIONS + "/remove", "many": True, "form": [album]},
        {"id": "album-new", "label": _t("albums.new"), "method": "POST",
         "path": COLLECTIONS + "/new", "many": True,
         "form": [_form_input("title", "string", _label("Title", "Название", "Titel"))]},
    ]
