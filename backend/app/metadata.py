"""An item's date and place, as a sender corrects them (contract 1.56, hmkit#484).

`ingest` may carry `overwrite=1`: the sender's `taken` and `place` then replace what the item holds,
except a value a PERSON set here, which only `overwrite_manual=1` replaces too. A phone uses it to
fix, in bulk, items dated by their upload or by a camera with a wrong clock (hmobile#193).

THE CORRECTION MUST BE UNDOABLE WITHOUT DELETING THE PHOTO. A duplicate an overwrite changed
answers `updated: true`, and the undo of that receipt arrives as `DELETE resolve?uri=&restore=1`,
naming the item and nothing else. So the values the LAST overwrite replaced are kept on the item
(`Meme.replaced`) and `restore` puts them back; a second restore finds nothing and changes nothing.

`date_by_hand` / `place_by_hand` say a person chose the value (the bulk date, a place typed in the
edit). They exist for this rule only, and are False on every item edited before 6.52.0, because
nothing recorded it then.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from app import attrs as attrs_mod
from app import profiles
from app.config import settings


def place_field() -> Optional[str]:
    """The profile's place field, or None on a profile without one (memes)."""
    fields = [f for f in profiles.get(settings.PROFILE).fields if f.kind == "place"]
    return fields[0].key if fields else None


def _naive(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=None) if d is not None else None


def mark_by_hand(meme, *, date: bool = False, attrs_before: Optional[str] = None) -> None:
    """Record that a person set the date, or changed the place field (compared with
    `attrs_before`). A machine writer never calls this."""
    if date:
        meme.date_by_hand = True
    key = place_field()
    if attrs_before is not None and key and \
            attrs_mod.load(attrs_before).get(key) != attrs_mod.load(meme.attrs).get(key):
        meme.place_by_hand = True


def overwrite(meme, when: Optional[datetime], where: dict, manual: bool, keep: bool = True) -> bool:
    """Replace the item's date with `when` and its place with `where` (`{field: key}`), each only
    where it differs and was not set by hand, unless `manual`. With `keep`, what was replaced is
    kept for `restore`; a new item passes False, its undo deletes it. True when anything changed."""
    old: dict = {}
    if when is not None and (manual or not meme.date_by_hand) and _naive(meme.file_created_at) != when:
        old.update(date=meme.file_created_at.isoformat() if meme.file_created_at else None,
                   date_by_hand=bool(meme.date_by_hand))
        meme.file_created_at, meme.date_by_hand = when, False
    if where and (manual or not meme.place_by_hand):
        (key, value), = where.items()
        current = attrs_mod.load(meme.attrs)
        if current.get(key) != value:
            old.update(field=key, place=current.get(key), place_by_hand=bool(meme.place_by_hand))
            meme.attrs = attrs_mod.dump({**current, key: value})
            meme.place_by_hand = False
    if old and keep:
        meme.replaced = json.dumps(old)
    return bool(old)


def restore(meme) -> bool:
    """Put back what the last overwrite replaced; True when there was something to put back."""
    old = json.loads(meme.replaced) if meme.replaced else None
    if not old:
        return False
    if "date" in old:
        meme.file_created_at = datetime.fromisoformat(old["date"]) if old["date"] else None
        meme.date_by_hand = old["date_by_hand"]
    if "field" in old:
        current = attrs_mod.load(meme.attrs)
        current.pop(old["field"], None)
        if old["place"] is not None:
            current[old["field"]] = old["place"]
        meme.attrs = attrs_mod.dump(current)
        meme.place_by_hand = old["place_by_hand"]
    meme.replaced = None
    return True
