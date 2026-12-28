"""Coercing a profile's fields, in ONE place.

WHY THIS IS ITS OWN MODULE. The rules below were written out inline in
`PATCH /api/memes/{id}` and nowhere else, and then bulk editing needed exactly
the same forty-five lines. Copying them is how `app/storage.py` came about: a
sharding rule written at ten call sites, one of them in `plugins/telegram/`
outside `backend/` entirely, which is the one a sweep misses.

Each rule here is something that goes wrong quietly if it is missing:

- **A key the profile does not declare is DROPPED**, silently to the client and
  loudly in the log. A 400 would break a form that sends a field the deployment
  stopped declaring, which is what happens the day a profile changes.
- **A flag is a real boolean.** `"false"` is a non-empty string and therefore
  truthy, which is how a checkbox sent as text becomes permanently ticked.
- **A place must resolve to a real key.** A forged one stores nothing rather
  than drawing a pin somewhere invented - the whole reason the client sends a
  key rather than a label and a pair of coordinates.
- **Empty means cleared, absent means leave alone.** They are different
  instructions and a bulk edit that confuses them wipes fields it was not
  asked about.
"""
from __future__ import annotations

import json
from typing import Optional, Tuple

from app import places, profiles
from app.logging import get_logger

log = get_logger("hmedia.attrs")


def coerce(current: dict, incoming: dict, profile_key: Optional[str],
           context: Optional[dict] = None) -> Tuple[dict, list]:
    """Apply `incoming` to `current`, returning the new map and refused keys."""
    profile = profiles.get(profile_key)
    allowed = {f.key for f in profile.fields}
    by_kind = {f.key: f.kind for f in profile.fields}
    out = dict(current)

    refused = [k for k in incoming if k not in allowed]
    if refused:
        log.info("attrs_keys_refused", extra={**(context or {}),
                                              "refused": sorted(refused)})

    for key in allowed:
        if key not in incoming:
            continue                        # absent means leave it alone
        value = incoming[key]
        kind = by_kind.get(key, "line")
        if value is None or (isinstance(value, str) and not value.strip()):
            out.pop(key, None)              # cleared
        elif kind == "flag":
            out[key] = value if isinstance(value, bool) else \
                str(value).strip().lower() in ("1", "true", "yes", "on")
        elif kind == "place":
            if places.resolve(str(value)) is None:
                log.info("place_key_refused", extra={**(context or {}),
                                                     "field": key})
                continue
            out[key] = str(value)
        else:
            out[key] = value.strip() if isinstance(value, str) else value
    return out, sorted(refused)


def dump(attrs: dict) -> Optional[str]:
    """The column value for a map.

    NULL rather than `"{}"` for an empty one: the FTS index reads this column,
    and a row of braces is a row of noise in a search index.
    """
    return json.dumps(attrs, ensure_ascii=False) if attrs else None


def load(raw) -> dict:
    """The map for a column value, forgiving a row somebody edited by hand."""
    if not raw:
        return {}
    try:
        got = json.loads(raw)
        return got if isinstance(got, dict) else {}
    except (ValueError, TypeError):
        return {}
