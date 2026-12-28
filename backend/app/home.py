"""The household's home, from HMC (hmkit contract/spec.md §6, 1.35, ref `hm/location`).

One instance setting, `home`, of type `location`: a point with a radius, never the postcode or
address text (those stay in HMC). HMC is the only writer and this app holds its copy in memory
(app/runtime.py); the only reader is the map (`app/api/map.py`), which draws it.

The shape is checked with the PINNED validator (`vendor/hmkit/tools/hmcontract.py`), not a copy of
its rules, so a change in the contract arrives with the next re-vendor instead of drifting here.
"""
from __future__ import annotations

from typing import Optional

from app import runtime
from app.contract import hc

KEY = "home"
REF = "hm/location"


def schema_entry() -> dict:
    # No `default`: the contract refuses one (a home is the household's, not the
    # app's), and an unset home is `null` in the app state.
    return {"key": KEY, "layer": "instance", "type": "location", "ref": REF,
            "label": "Home", "help": "Where the household lives, from HMC. Drawn on the map.",
            "group": "look"}


def value() -> Optional[dict]:
    """HMC's Location, or None while it holds none."""
    got = runtime.home()
    # A value that no longer passes the validator is treated as unset: a stale value must never
    # put a pin somewhere the household did not choose.
    return got if got is not None and not hc.location_errors(got, KEY) else None


def for_map() -> Optional[dict]:
    """What the map draws: the point and how far the truth may be from it.
    Nothing at precision `none` or while unset. Country, city and timezone are
    not sent: the map does not use them."""
    loc = value()
    if not loc or loc.get("precision") == "none":
        return None
    return {"lat": loc["lat"], "lon": loc["lon"], "radius_m": loc["radius_m"],
            "precision": loc["precision"]}
