"""The places a reader's items are at, with counts (contract 1.16 `place`, hmobile#73).

The web's Places view is the map with its chips (app/api/map.py): every place
something is at, how many, biggest first. A native client gets the same as a
read-only entity, so `views` lists it and `resolve` answers its uri.

**The reader's own rows**, `visible_only`, not map.py's `is_hidden` alone: an
admin's chip counts what an admin sees, a reader's never names a place only a
hidden item is at, and a companion part is never counted beside its primary.

**A key that no longer resolves is left out**, as on the map: a place with no
coordinates and no name is not a place a person can open.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feed, places
from app.api.memes import visible_only
from app.models import Meme, User


def at(field: str, key: str):
    """The SQL condition "this item is at that place"."""
    return func.json_extract(Meme.attrs, f"$.{field}") == key


async def seen(db: AsyncSession, user: User, key: Optional[str] = None) -> Counter:
    """{place key: count} over what this reader sees, or the one `key`."""
    field = feed.place_field()
    if not field:
        return Counter()
    k = func.json_extract(Meme.attrs, f"$.{field}").label("k")
    query = visible_only(select(k, func.count(Meme.id)), user).where(k.is_not(None), k != "")
    if key is not None:
        query = query.where(k == key)
    return Counter({str(key_): n for key_, n in (await db.execute(query.group_by("k"))).all()})


def item(key: str, count: int, lang: str) -> Optional[dict]:
    got = places.resolve(key, lang)
    if not got:
        return None
    return {"id": feed.place_id(key), "name": got["label"], "count": count,
            "geo": {"lat": got["lat"], "lon": got["lon"]}}
