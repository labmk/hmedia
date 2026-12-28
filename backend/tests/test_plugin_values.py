"""The plugin values (contract 2.12, hmkit blocks/plugins.md): the Telegram token and the Imgflip login are
the app's own, set in the menu under Plugins, stored sealed, write-only.
What is pinned: a secret is never stored in
the clear nor read back by any page, and an empty secret keeps the stored one.
"""
from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import pluginvalues as pv
from app.models import PluginValue
from tests import hmc
from tests.conftest import test_session_factory
from tests.test_telegram_onboarding import routes  # noqa: F401

TOKEN = "123456789:AAEhBP0av18FjIsQdEasyEasyEasyEasy1"      # a synthetic stand-in, shaped like BotFather's
PASSWORD = "imgflip-secret-pw"


@pytest.fixture
def sealing(monkeypatch):
    monkeypatch.setenv("HMEDIA_SEAL_KEY", "k" * 32)


async def _rows() -> dict:
    async with test_session_factory() as db:
        return {r.key: r.value for r in (await db.execute(select(PluginValue))).scalars().all()}


# ------------------------------------------------------------------------- sealing

async def test_without_a_sealing_key_nothing_is_stored(monkeypatch):
    monkeypatch.delenv("HMEDIA_SEAL_KEY", raising=False)
    async with test_session_factory() as db:
        with pytest.raises(ValueError):
            await pv.put_secret(db, pv.TOKEN, TOKEN)
    assert await _rows() == {}         # never in the clear


async def test_a_key_that_changed_leaves_the_secret_unreadable_not_empty_looking(monkeypatch):
    monkeypatch.setenv("HMEDIA_SEAL_KEY", "a" * 32)
    async with test_session_factory() as db:
        await pv.put_secret(db, pv.TOKEN, TOKEN)
    monkeypatch.setenv("HMEDIA_SEAL_KEY", "b" * 32)
    async with test_session_factory() as db:
        await pv.load(db)
    assert pv.token() is None and pv.unreadable(pv.TOKEN)


# ------------------------------------------------------------------------- the menu: write-only

async def test_the_token_form_never_hands_the_token_back(client: AsyncClient, sealing, routes):
    h = hmc.menu_headers()
    async with test_session_factory() as db:
        await pv.put_secret(db, pv.TOKEN, TOKEN)
    read = (await client.get("/api/menu/plugins/telegram/token", headers=h)).json()
    assert read == {"values": {"off": False}}
    state = (await client.get("/api/menu/plugins/telegram", headers=h)).text
    assert TOKEN not in state


async def test_a_token_is_sealed_checked_and_an_empty_one_keeps_it(client: AsyncClient, sealing, routes, monkeypatch):
    h = hmc.menu_headers()
    bot = routes
    followed = []

    async def follow():
        followed.append(pv.token())
    monkeypatch.setattr(bot, "follow_token", follow)
    bad = await client.post("/api/menu/plugins/telegram/token", headers=h, json={"token": "not a token"})
    assert bad.status_code == 400 and "BotFather" in bad.json()["error"]
    assert await _rows() == {}

    ok = await client.post("/api/menu/plugins/telegram/token", headers=h, json={"token": TOKEN})
    assert ok.status_code == 200 and TOKEN not in ok.text
    assert TOKEN not in json.dumps(await _rows()) and pv.token() == TOKEN
    assert followed == [TOKEN]

    # the form sends the secret empty when only the switch changed: the token stays, the bot is switched off
    off = await client.post("/api/menu/plugins/telegram/token", headers=h, json={"token": "", "off": True})
    assert off.status_code == 200 and pv.get(pv.TOKEN) == TOKEN and pv.token() is None
    assert (await client.get("/api/menu/plugins/telegram/token", headers=h)).json()["values"] == {"off": True}
    assert followed == [TOKEN, None]


async def test_the_token_is_refused_without_a_sealing_key(client: AsyncClient, routes, monkeypatch):
    monkeypatch.delenv("HMEDIA_SEAL_KEY", raising=False)
    pv.use({})                       # the `routes` fixture's bot holds a token of its own
    r = await client.post("/api/menu/plugins/telegram/token", headers=hmc.menu_headers(), json={"token": TOKEN})
    assert r.status_code == 400 and "sealing key" in r.json()["error"]
    assert await _rows() == {} and pv.token() is None


async def test_the_imgflip_password_is_write_only_and_empty_keeps_it(client: AsyncClient, sealing):
    h = hmc.menu_headers()
    r = await client.post("/api/menu/plugins/imgflip", headers=h, json={"username": "memer", "password": PASSWORD})
    assert r.status_code == 200 and PASSWORD not in r.text
    assert PASSWORD not in json.dumps(await _rows())
    read = await client.get("/api/menu/plugins/imgflip", headers=h)
    assert read.json() == {"values": {"username": "memer"}} and PASSWORD not in read.text

    again = await client.post("/api/menu/plugins/imgflip", headers=h, json={"username": "memer2", "password": ""})
    assert again.status_code == 200
    assert pv.imgflip() == {"username": "memer2", "password": PASSWORD}

    gone = await client.post("/api/menu/plugins/imgflip", headers=h, json={"username": ""})
    assert gone.status_code == 200 and pv.imgflip() == {"username": None, "password": None}
    assert await _rows() == {}


async def test_no_plugin_value_is_a_setting():
    from app.settings_schema import settings_list
    assert not {s["key"] for s in settings_list()} & {"telegram_bot_token", "imgflip_username", "imgflip_password"}
