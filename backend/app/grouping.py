"""How the timeline is divided up: not at all, by day, or by month.

A HOUSEHOLD SETTING WITH A PER-READER OVERRIDE, which is the shape this repo
keeps arriving at. The household picks what the archive opens with, because the
right answer differs per archive - a photo library is a diary and wants
days, a meme feed is a stream and wants nothing - and a reader can still
change it on the screen for their own device, because grouping is also a way
of looking rather than a property of the data.

The same rule as the column count and the map toggle in hmtrip: **what the
deployment decides is the DEFAULT, not the control.**

Since 7.11.0 the value is the declared instance setting `grouping`
(app/settings_schema.py), set in HMC's Settings > Apps > this app > Configuration and read
from the copy the app pulls (app/runtime.py). The app's own Administration page had a box for it
until then: a household setting edited in two places has two owners (
). Reported by `/api/version` so the first paint can use it - a
client that has to sign in before it can learn how to draw the timeline draws it twice.
"""
from __future__ import annotations

from typing import Optional

from app import runtime

KEY = "grouping"
# The `app_settings` row this setting lived in before 7.11.0; nothing reads it now.
LEGACY_ROW = "timeline_grouping"

# A CLOSED SET. `has_module` learnt this the expensive way: a string nobody
# validates is a string somebody misspells, and the failure is a screen that
# quietly draws nothing rather than an error anybody can act on.
CHOICES = ("none", "day", "month")

# `none` is the default because it is what every deployment did before this
# existed, and a release that regroups four live archives without being asked
# is not an improvement.
DEFAULT = "none"


def clean(value: Optional[str]) -> str:
    """Any unknown value is the default, never an error.

    This is read on the first paint of every screen; a 500 here would be an
    app that will not start because somebody typed into a settings table.
    """
    v = (value or "").strip().lower() if isinstance(value, str) else ""
    return v if v in CHOICES else DEFAULT


def get() -> str:
    """HMC's value, the default while it holds none."""
    return clean(runtime.value(KEY))


def schema_entry() -> dict:
    return {"key": KEY, "layer": "instance", "type": "enum", "choices": list(CHOICES),
            "default": DEFAULT, "label": "Timeline grouping", "group": "look",
            "help": "how the timeline opens: none, by day or by month; a reader can still switch on their own device"}
