"""Where the things in this archive are, and where they were seen.

WHAT MAKES THIS WORTH A VIEW. A painting has two places and they are different
facts: `where_is` is where it hangs now, `where_seen` is where you stood in
front of it. A list sorted by either one answers "which paintings are in
Vienna"; only a map answers "where have we actually been", which is the
question a family archive gets asked.

IT RETURNS PLACES, NOT ITEMS. One request per pin rather than per painting:
thirty photos from one museum are one dot, and the client asks for the
items behind a dot only when somebody opens it. That is also what keeps the
response small enough to be worth drawing - the alternative is every row's
coordinates repeated.

NOTHING LEAVES THE MACHINE. Coordinates come from `app/places.sqlite`, which
is in the image; there is no geocoder and no tile fetch on this route. What
the client does with the numbers is the client's business, and the view that
ships with it draws its own outlines rather than loading a third party's.
"""
from collections import defaultdict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import attrs as attrs_mod
from app import home as home_mod
from app import places, profiles
from app.api.auth import get_reader
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Meme, User

log = get_logger("hmedia.map")

def _enabled() -> bool:
    # BOTH conditions, and the second is the one that would be forgotten: a
    # deployment can declare the module while its profile has no place field,
    # and then the map is a screen that can never have a pin on it.
    return profiles.has_module("map", settings.PROFILE) and bool(_place_fields())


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


def _place_fields() -> list:
    return [f for f in profiles.get(settings.PROFILE).fields if f.kind == "place"]



@router.get("/points")
async def points(
    field: Optional[str] = Query(None, max_length=40),
    lang: str = Query("en", max_length=8),
    # The Art and Food buttons (6.44.0): only places with something on that
    # shelf. The pins move with the button, as the timeline's cards do.
    label: Optional[str] = Query(None, max_length=16),
    current_user: User = Depends(get_reader),
    db: AsyncSession = Depends(get_db),
):
    """Every place with something at it, with a count and the newest few ids.

    `field` narrows to one place field; absent means all of them, which is the
    default because the first question is "where have we been at all".
    """
    if not _enabled() or not places.available():
        raise HTTPException(status_code=404, detail="Not found")

    wanted = _place_fields()
    if field:
        wanted = [f for f in wanted if f.key == field]
        if not wanted:
            raise HTTPException(status_code=404, detail="Not found")
    keys = [f.key for f in wanted]
    from app.api.memes import check_label_filter
    label = check_label_filter(label)

    # HIDDEN ROWS ARE ABSENT, like everywhere else. A map that plots something
    # hidden from the grid is hiding it from one screen and not another, which
    # is what `test_hidden_and_bulk` exists to prevent - and there were six
    # routes that could reach a meme, so a seventh has to be counted in.
    # COMPANIONS TOO (hmedia#229): an edit's original that had its place before
    # the edit arrived was a thumbnail here, and tapping it said "Meme not
    # found", because `may_see` refuses a part on its own. It also counted the
    # one photo twice.
    rows = (await db.execute(
        select(Meme.id, Meme.attrs)
        .where(Meme.attrs.is_not(None), Meme.is_hidden.is_(False), Meme.companion_of.is_(None),
               Meme.binned_at.is_(None),
               *([Meme.label == label] if label else []))
        .order_by(Meme.id.desc())
    )).all()

    at = defaultdict(lambda: {"count": 0, "ids": [], "fields": set()})
    for meme_id, raw in rows:
        got = attrs_mod.load(raw)
        for key in keys:
            place_key = got.get(key)
            if not place_key:
                continue
            bucket = at[str(place_key)]
            bucket["count"] += 1
            bucket["fields"].add(key)
            if len(bucket["ids"]) < 12:      # enough for a preview, not a page
                bucket["ids"].append(meme_id)

    out = []
    for place_key, bucket in at.items():
        got = places.resolve(place_key, lang)
        if not got:
            # A key that no longer resolves. Reported, never plotted at 0,0 -
            # the Null Island failure, where a bad row lands in the Gulf of
            # Guinea and looks like a real place somebody visited.
            log.info("map_place_unresolved", extra={"place": place_key})
            continue
        out.append({**got, "count": bucket["count"], "ids": bucket["ids"],
                    "fields": sorted(bucket["fields"])})

    out.sort(key=lambda p: (-p["count"], p["label"]))
    # `home` is the household's own place from HMC (contract 1.35): a point and a
    # radius, null while unset or at precision none. It rides along because the
    # client draws it on this one map; it never changes which pins are returned.
    return {"points": out, "home": home_mod.for_map(),
            "fields": [{"key": f.key, "label_key": f.label_key} for f in _place_fields()]}


@router.get("/home")
async def home(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_reader)):
    """The household's home for a map that is not the Places map (the one on an
    item's detail card), without the cost of every point: the same payload as
    `points` carries as `home`, null while unset."""
    return {"home": home_mod.for_map()}
