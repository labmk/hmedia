"""Instance settings, pulled from HMC (hmkit contract/spec.md §4 App state, 2.0; hmedia#281).

HMC is the one store : the document
declares `settings` (app/settings_schema.py), HMC's Settings page edits them, and this module
holds the copy `app/hmstate.py` keeps current by a long poll. Nothing here writes a value and
nothing reaches the database: a secret lives in memory only (spec §4, "never in its database, a
log or a backup"). Until 7.00.0 the values lived in `app_settings` rows, the Telegram token in the
plugin's own file, and an owner flag per key (`app_settings.hmc_meta`) let a value be edited here
OR in HMC. With one store there is nothing to agree, so the pages show the value and send the
administrator to HMC.

Readers keep their old shape (`get`, `theme`, `home`, `purpose`, `ocr_enabled`); `on_first(fn)`
and `on_change(fn)` replace what the save routes did (the re-embed, the OCR backfill, the bot's
webhook): `fn()` runs once on the first copy, `fn(before, after)` on every later change, both on
the poll thread, so a caller that needs the event loop hands the work over itself (main.py).
The app serves before the first copy (hmkit 6.16.2: HMC reads the document from the running app,
so waiting for HMC first was a deadlock, hmtrip 2.42.0); until it arrives every value is unset.

The `app_settings` rows, the Telegram token file and the owner flag that held these values before
7.00.0 were handed to HMC once (`app/import`); contract 2.0
removed that route, so the hand-over went with it and nothing here reads an old store.

Several deployments run this one image; each pod's `HMEDIA_HMC_URL` and `HMEDIA_HMC_APP_KEY`
are its own, and the app name HMC knows it by is `mount.APP_ID`.
"""
from __future__ import annotations

import os
from typing import Any

from app import hmstate, mount

THEMES = ("auto", "light", "dark")

STATE = None
_hooks: list = []
_first: list = []


class _Pulled(hmstate.AppState):
    def refresh(self, wait=0):
        # Not on the first copy: that is a start, not a change, and a bot token "changing"
        # from nothing would register the webhook twice.
        before, first = dict(self.settings), self.version is None
        changed = super().refresh(wait)
        if changed:
            calls = [(fn, ()) for fn in _first] if first else \
                [(fn, (before, dict(self.settings))) for fn in _hooks]
            if first:
                print(f"[settings] first copy from HMC, {len(self.settings)} key(s)", flush=True)
            for fn, args in calls:
                try:
                    fn(*args)
                except Exception as e:      # a reaction failing must not stop the poll
                    print(f"[settings] hook failed: {e}", flush=True)
        return changed


class Fixed:
    """A copy that never changes: the tests' stand-in for HMC (`use`)."""
    def __init__(self, values: dict, people: list | None = None):
        self.settings, self.people, self.version = dict(values), list(people or []), "fixed"
        self.sync_boards: dict = {}

    def stop(self):
        pass


def use(values: dict, people: list | None = None) -> None:
    """Tests only: hold `values` as HMC's copy."""
    global STATE
    STATE = Fixed(values, people)


def start() -> None:
    """The first copy and then the long poll, on a thread (hmstate.AppState.start): returns at
    once, every value unset until the copy. Call it after the hooks are registered. Without
    HMEDIA_HMC_URL and HMEDIA_HMC_APP_KEY hmedia refuses to start: it runs only under HMC."""
    global STATE
    if STATE is not None:
        return
    STATE = _Pulled(os.environ.get("HMEDIA_HMC_URL"), os.environ.get("HMEDIA_HMC_APP_KEY"), mount.APP_ID)
    STATE.start()


def on_change(fn) -> None:
    _hooks.append(fn)


def on_first(fn) -> None:
    _first.append(fn)


def value(key: str) -> Any:
    """The typed value HMC holds, None when unset."""
    return STATE.settings.get(key) if STATE is not None else None


def get(name: str) -> Any:
    """HMC's value, "" counts as unset."""
    v = value(name)
    return None if v in (None, "") else v


def people() -> list[dict]:
    """HMC's people for this app: `{handle, display, email, level}`."""
    return list(STATE.people) if STATE is not None else []


def copied() -> bool:
    """True once the first copy from HMC is held. Before it `people()` is empty because nothing
    has arrived, not because nobody is allowed."""
    return STATE is not None and STATE.version is not None


def theme() -> str:
    """HMC's theme if it is a known one, else "auto" (follow the device)."""
    v = value("theme")
    return v if v in THEMES else "auto"


def home() -> dict | None:
    """HMC's Location (validated by app/home.py), or None while it holds none."""
    v = value("home")
    return v if isinstance(v, dict) else None


def ocr_enabled() -> bool | None:
    """HMC's switch for text recognition, None while unset (the profile's default then)."""
    v = value("ocr_enabled")
    return v if isinstance(v, bool) else None


def ai_enabled() -> bool:
    """HMC's master switch for the AI buttons. Off while unset: turning a paid third-party call on
    for a household is not a default anybody should inherit (hmedia#102)."""
    return value("ai_enabled") is True

