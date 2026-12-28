"""hmedia's menu: the household's controls as `hm-menu/1` nodes HMC draws (contract 2.0 §4 Menu,
HMC#557). The Administration page is gone; `app/api/menu.py` is the one place they live.

What is pinned: the tree is what the vendored validator accepts (HMC refuses a menu that is not),
every node's read answers the governor in the shape its kind promises, and only the governor's
token is let in, because HMC has already checked the person is its admin.
"""
from __future__ import annotations

import io
import json

import pytest
from httpx import AsyncClient

from tests import hmc
from tests.test_mount_s4 import _u, hc
from tests.test_telegram_onboarding import PLUGIN_PATH, routes  # noqa: F401


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children") or [])


async def _tree(client) -> list:
    r = await client.get(_u("/api/menu"), headers=hmc.menu_headers())
    assert r.status_code == 200, r.text
    return r.json()["children"]


async def test_the_menu_passes_the_contract_validator(client: AsyncClient, admin_user: dict):
    r = await client.get(_u("/api/menu"), headers=hmc.menu_headers())
    assert r.status_code == 200, r.text
    assert hc.app_menu_errors(r.json()) == []
    ids = {n["id"] for n in _walk(r.json()["children"])}
    assert {"status", "plugins", "plugins/imgflip", "items", "dedupe",
            "reports", "import", "jobs", "translations",
            "diagnostics", "diagnostics/log"} <= ids
    # No page holds only a button (hmkit blocks/settings.md): no fieldless form node is left.
    assert not [n["id"] for n in _walk(r.json()["children"]) if n["kind"] == "form" and not n.get("form")]
    # Without the Telegram plugin loaded the Telegram nodes are not offered; Plugins still holds Imgflip.
    assert not [i for i in ids if i.startswith("plugins/telegram")]


async def test_status_and_diagnostics_are_placed_and_nothing_else_is(client: AsyncClient, admin_user: dict):
    """Contract 2.2 `place`: Status beside HMC's own, Diagnostics inside Observability, so
    neither lands in App specifics a section away. Only on top-level nodes."""
    tree = await _tree(client)
    placed = {n["id"]: n["place"] for n in tree if "place" in n}
    assert placed == {"status": "status", "plugins": "plugins", "diagnostics": "observability"}
    diag = next(n for n in tree if n["id"] == "diagnostics")      # one page: the facts, the log below them
    assert diag["kind"] == "facts" and [c["kind"] for c in diag["children"]] == ["log"]
    assert not [c["id"] for n in tree for c in n.get("children", []) if "place" in c]


@pytest.mark.skipif(not PLUGIN_PATH.is_file(), reason=f"no telegram plugin at {PLUGIN_PATH}")
async def test_telegram_is_a_plugin_under_the_plugins_group(client: AsyncClient, routes):  # noqa: F811
    tree = await _tree(client)
    group = {n["id"]: n for n in tree}["plugins"]
    assert group["place"] == "plugins"
    assert {c["id"] for c in group["children"]} == {"plugins/telegram", "plugins/imgflip"}


@pytest.mark.skipif(not PLUGIN_PATH.is_file(), reason=f"no telegram plugin at {PLUGIN_PATH}")
async def test_the_menu_with_the_telegram_plugin_passes_too(client: AsyncClient, routes):  # noqa: F811
    tree = await _tree(client)
    assert hc.app_menu_errors({"children": tree}) == []
    ids = {n["id"] for n in _walk(tree)}
    assert {"plugins/telegram/state", "plugins/telegram/token", "plugins/telegram/chats"} <= ids


async def test_status_shows_the_last_count_and_makes_the_next_one_behind_it(
    client: AsyncClient, admin_user: dict, monkeypatch
):
    from app import warm
    asked = []

    async def count():
        asked.append(1)
        return 7

    monkeypatch.setattr(warm, "count_missing", count)
    monkeypatch.setattr(warm, "last_count", None)
    monkeypatch.setattr(warm, "_counting", None)

    async def shown():
        r = await client.get(_u("/api/menu/status"), headers=hmc.menu_headers())
        return r.json()["values"]["thumbnails"]
    assert await shown() == "being counted"
    await warm._counting
    assert (await shown()).startswith("7, counted 20") and len(asked) == 1
    monkeypatch.setattr(warm, "last_count", (3, 0.0))      # an old one is shown, and replaced
    assert (await shown()).startswith("3, counted ")
    await warm._counting
    assert (await shown()).startswith("7, ") and len(asked) == 2


async def _read_every_node(client, tree):
    seen = 0
    for n in _walk(tree):
        if n["kind"] == "facts":
            r = await client.get(_u("/" + n["read"]), headers=hmc.menu_headers())
            assert r.status_code == 200, (n["id"], r.text)
            values = r.json()["values"]
            assert {f["key"] for f in n["fields"]} <= set(values), n["id"]
            assert all(isinstance(v, str) for v in values.values()), n["id"]
        elif n["kind"] == "resource":
            r = await client.get(_u("/" + n["list"]), headers=hmc.menu_headers())
            assert r.status_code == 200, (n["id"], r.text)
            for it in r.json()["items"]:
                assert isinstance(it["id"], str) and isinstance(it["title"], str)
                assert isinstance(it["facts"], dict)
        elif n["kind"] == "log":
            r = await client.get(_u("/" + n["read"]), headers=hmc.menu_headers())
            assert r.status_code == 200, (n["id"], r.text)
            assert isinstance(r.json()["lines"], list)
        else:
            continue
        seen += 1
    return seen


async def test_every_node_reads_for_the_governor(client: AsyncClient, admin_user: dict):
    assert await _read_every_node(client, await _tree(client)) >= 6


@pytest.mark.skipif(not PLUGIN_PATH.is_file(), reason=f"no telegram plugin at {PLUGIN_PATH}")
async def test_every_node_reads_with_telegram_loaded(client: AsyncClient, admin_user: dict,
                                                     routes):  # noqa: F811
    assert await _read_every_node(client, await _tree(client)) >= 8


async def test_only_the_governor_gets_the_menu(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """A person's or an admin's own token is not the governor's; no token is not signed in."""
    for tok in (auth_token, admin_token):
        r = await client.get(_u("/api/menu"), headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == "the governor's token is needed"
        assert (await client.get(_u("/api/menu/status"),
                                 headers={"Authorization": f"Bearer {tok}"})).status_code == 403
    assert (await client.get(_u("/api/menu"))).status_code == 401


async def test_the_document_declares_the_menu(client: AsyncClient):
    doc = (await client.get(_u("/.well-known/hm-app.json"))).json()
    assert doc["menu"] == "api/menu"
    assert doc["contract"] == "2.29"
    assert hc.validate(doc) == []


async def test_a_translation_upload_lands_and_is_listed(client: AsyncClient):
    h = hmc.menu_headers()
    assert (await client.get(_u("/api/menu/translations"), headers=h)).json() == {"items": []}
    en = (await client.get(_u("/api/i18n/template/en"))).json()
    keys = en.get("translations") or en
    blob = json.dumps({"locale": "xx", "name": "Test", "translations": dict(list(keys.items())[:3])
                       if isinstance(keys, dict) else {}}).encode()
    r = await client.post(_u("/api/menu/translations"), headers=h,
                          files={"file": ("hmedia_xx.json", io.BytesIO(blob), "application/json")})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and "keys" in r.json()["message"]
    items = (await client.get(_u("/api/menu/translations"), headers=h)).json()["items"]
    assert [i["id"] for i in items] == ["xx"]
    assert items[0]["facts"]["file"] == "hmedia_xx.json"


async def test_a_translation_file_that_is_not_json_is_refused(client: AsyncClient):
    h = hmc.menu_headers()
    for name, body in (("hmedia_xx.txt", b"{}"), ("hmedia_xx.json", b"not json")):
        r = await client.post(_u("/api/menu/translations"), headers=h,
                              files={"file": (name, io.BytesIO(body), "application/json")})
        assert r.status_code == 400 and "error" in r.json(), name
    assert (await client.get(_u("/api/menu/translations"), headers=h)).json() == {"items": []}


async def test_the_thumbnail_pass_starts(client: AsyncClient, monkeypatch):
    """Not timing: only that the first call answers ok. The pass itself is `warm.run_once`,
    replaced here so the test does not walk a store."""
    import asyncio

    from app import warm
    from app.api import menu

    release = asyncio.Event()

    async def slow():
        await release.wait()

    monkeypatch.setattr(warm, "run_once", slow)
    monkeypatch.setattr(menu, "_warming", None)
    r = await client.post(_u("/api/menu/thumbnails"), headers=hmc.menu_headers(), json={})
    assert r.status_code == 200 and r.json()["ok"] is True
    again = await client.post(_u("/api/menu/thumbnails"), headers=hmc.menu_headers(), json={})
    assert again.status_code in (200, 400)
    release.set()
    await menu._warming
