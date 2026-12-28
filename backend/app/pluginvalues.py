"""The app's plugin values (contract 2.12, hmkit blocks/plugins.md): what the household's admin sets up in
HMC's page of this app under Plugins and the app keeps in its own `plugin_values` table.

A plugin belongs to the instance, not to a person, so its value is one row here and not a setting HMC
holds: the code that uses a value is the code that can tell whether it is right (the menu checks a token's
shape before it is stored). A secret is sealed with the deploy's key (`HMEDIA_SEAL_KEY`, `hm-deploy.json`,
`generate`) and is write-only: nothing hands it to a page or to the menu, only to the module that calls the
service with it. Without a sealing key a secret is refused, never stored in the clear: a copy of the volume
alone must not open it.

Readers are synchronous (the bot's setup, the meme-template search), so `load` brings the rows into memory
once at start and every write refreshes them; the unsealed secrets live in memory only, as HMC's did."""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import PluginValue

TOKEN = "telegram.token"             # sealed
OFF = "telegram.off"                 # "1" while the bot is switched off; the token is kept
IMGFLIP_USER = "imgflip.username"
IMGFLIP_PASS = "imgflip.password"    # sealed

SECRETS = (TOKEN, IMGFLIP_PASS)
MIN_KEY = 16   # characters; HMC generates 32 bytes

_cache: dict[str, str] = {}
_unreadable: set[str] = set()


class Missing(Exception):
    """No sealing key is configured."""


def _fernet() -> Fernet:
    raw = os.environ.get("HMEDIA_SEAL_KEY", "")
    if len(raw) < MIN_KEY:
        raise Missing("HMEDIA_SEAL_KEY is not set (or too short)")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


# ---------------------------------------------------------------------------------------------- readers

def get(key: str) -> str | None:
    """The value, unsealed for a secret; None when none is stored (or a secret the key no longer opens:
    `unreadable` says which)."""
    return _cache.get(key) or None


def is_set(key: str) -> bool:
    return get(key) is not None


def unreadable(key: str) -> bool:
    """A stored secret the current sealing key does not open: it is not the same as none."""
    return key in _unreadable


def token() -> str | None:
    """The bot token every Telegram call uses; None while the bot is switched off or has none."""
    return None if get(OFF) == "1" else get(TOKEN)


def imgflip() -> dict:
    """The optional Imgflip Premium login; empty values mean the free sets."""
    return {"username": get(IMGFLIP_USER), "password": get(IMGFLIP_PASS)}


def use(values: dict) -> None:
    """Tests only: hold `values` as the stored plugin values, secrets already plain."""
    _cache.clear()
    _unreadable.clear()
    _cache.update({k: v for k, v in values.items() if v})


# ---------------------------------------------------------------------------------------------- writers

async def load(db: AsyncSession) -> None:
    """Read every row into memory, opening the sealed ones. A row the key no longer opens is left out
    and reported, so the page says to enter it again instead of failing like a bad password."""
    rows = (await db.execute(select(PluginValue))).scalars().all()
    _cache.clear()
    _unreadable.clear()
    for r in rows:
        if r.key in SECRETS:
            try:
                _cache[r.key] = _fernet().decrypt(r.value.encode()).decode()
            except (Missing, InvalidToken):
                _unreadable.add(r.key)
        else:
            _cache[r.key] = r.value


async def _store(db: AsyncSession, key: str, value: str) -> None:
    row = await db.get(PluginValue, key)
    if row is None:
        db.add(PluginValue(key=key, value=value))
    else:
        row.value = value
    await db.commit()


async def put(db: AsyncSession, key: str, value: str) -> None:
    await _store(db, key, value)
    _cache[key] = value
    _unreadable.discard(key)


async def put_secret(db: AsyncSession, key: str, plain: str) -> None:
    """Store a secret sealed; refused without a sealing key, because a secret stored in the clear is the
    thing sealing exists to avoid."""
    try:
        sealed = _fernet().encrypt(plain.encode()).decode()
    except Missing:
        raise ValueError("this deployment has no sealing key, so a secret cannot be stored: "
                         "HMEDIA_SEAL_KEY is missing from its secrets") from None
    await _store(db, key, sealed)
    _cache[key] = plain
    _unreadable.discard(key)


async def drop(db: AsyncSession, key: str) -> None:
    await db.execute(delete(PluginValue).where(PluginValue.key == key))
    await db.commit()
    _cache.pop(key, None)
    _unreadable.discard(key)
