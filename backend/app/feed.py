"""The routing feed (contract 1.8, hmkit contract/spec.md §11 `events`).

Every item that arrives or leaves, by any path, writes one line here: the web
upload and the archive import (`via: ui`), the Telegram bot (`bot`) and HMC's
own `ingest` (`ingest`). HMC pulls the feed with the governor's token, which
is how a bot upload becomes a receipt in HMC without this app knowing where
HMC is. A line is metadata and the sha256, never the bytes.

Written from `_store_upload` (the one definition of adding an item) and from
each place that deletes one, in the caller's transaction: an upload that is
rolled back leaves no line behind.
"""
from __future__ import annotations

import time

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app import mount, profiles
from app.config import settings
from app.models import FeedEvent, Meme, User

# §11 keeps events at least 7 days; a month is cheap and covers a long outage.
FEED_DAYS = 30

# `Meme.source` -> `via`. Anything a person did in this app is `ui`; only the
# bot and HMC's route are told apart.
_VIA = {"telegram": "bot", "ingest": "ingest"}


def kind() -> str:
    """The entity this deployment holds: `meme`, `photograph`, `painting`,
    `recipe`. The profile's kind, so one image declares the right word in each
    deployment and a uri reads as what it names."""
    return profiles.get(settings.PROFILE).kind


PLACE = "place"
# Somebody the photos show (faces, docs/architecture.md).
PERSON = "person"


def place_field(profile_key: str | None = None) -> str | None:
    """The place field a `place` entity groups by (contract 1.16, hmobile#73),
    or None. Where the deployment draws its map (app/api/map.py `_enabled`):
    the web's Places view is that map with its chips, and a profile has one
    place field, the pin."""
    p = profiles.get(profile_key or settings.PROFILE)
    keys = [f.key for f in p.fields if f.kind == "place"]
    return keys[0] if keys and profiles.has_module("map", p.key) else None


def kinds() -> list:
    """hm-app.json `entities`: the items, then their places where there are any,
    then the albums where the deployment has them (app/api/collections.py)."""
    return [kind()] + ([PLACE] if place_field() else []) + (
        ["collection"] if profiles.has_module("collections", settings.PROFILE) else []) + (
        [PERSON] if profiles.has_module("faces", settings.PROFILE) else [])


def place_id(key: str) -> str:
    """A place key (`g:2643743`, `c:AM`) as a uri id: `:` is not in
    `[A-Za-z0-9._-]` and `.` is in no key, so the two map one to one."""
    return key.replace(":", ".")


def place_key(id_: str) -> str:
    return id_.replace(".", ":")


def place_uri(key: str) -> str:
    return f"hm://{mount.APP_ID}/{PLACE}/{place_id(key)}"


def person_uri(person_id: int) -> str:
    return f"hm://{mount.APP_ID}/{PERSON}/{person_id}"


def uri(meme_id: int) -> str:
    return f"hm://{mount.APP_ID}/{kind()}/{meme_id}"


def label(meme: Meme) -> str:
    return (meme.original_filename or meme.filename or kind())[:200]


def person(user: User | None) -> str:
    if user is None:
        return "unknown"
    return user.hmc_sub or user.username


def via_of(source: str | None) -> str:
    return _VIA.get(source or "", "ui")


def _line(db: AsyncSession, type_: str, meme: Meme, who: str, via: str) -> None:
    db.add(FeedEvent(at=int(time.time()), type=type_, sha256=meme.content_hash,
                     uri=uri(meme.id), label=label(meme), person=who, via=via))


def added(db: AsyncSession, meme: Meme, who: User | None) -> None:
    _line(db, "added", meme, person(who), via_of(meme.source))


def removed(db: AsyncSession, meme: Meme, who: User | None, via: str = "ui") -> None:
    """Before `db.delete(meme)`: the id and hash are read off the row."""
    _line(db, "removed", meme, person(who), via)


async def prune(db: AsyncSession) -> None:
    await db.execute(delete(FeedEvent).where(
        FeedEvent.at < int(time.time()) - FEED_DAYS * 86400))
