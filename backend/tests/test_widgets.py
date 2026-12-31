"""Widgets and wallpapers (contract 2.22, app/api/widgets.py): the cards HMC's feed shows, the
wallpaper sources, and the picture route that never sends a HEIC and makes the 2880 px copy only
when it is asked for."""
from __future__ import annotations

import io
import os
from datetime import datetime

import pytest
from PIL import Image
from sqlalchemy import update

from app import renditions
from app.api import widgets
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import _ingest, _png, rt  # noqa: F401


@pytest.fixture(autouse=True)
def _hmfoto(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    monkeypatch.setattr(settings, "RENDITION_DIR", str(tmp_path / "renditions"))


async def _photo(client, rt, color, **fields):  # noqa: F811
    r = await _ingest(client, rt, body=_png(color), name=f"{color}.png")
    mid = int(r.json()["from"]["uri"].rsplit("/", 1)[1])
    if fields:
        async with test_session_factory() as s:
            await s.execute(update(Meme).where(Meme.id == mid).values(**fields))
            await s.commit()
    return mid


async def test_document_declares_widgets_and_wallpaper(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.36"
    assert doc["widgets"] == "api/hm/widgets" and doc["wallpaper"] == "api/hm/wallpaper"


async def test_no_cards_without_favourites_or_earlier_years(client, rt):  # noqa: F811
    await _photo(client, rt, "red")
    body = (await client.get("/api/hm/widgets", headers=rt("anna"))).json()
    assert body == {"cards": []} and hc.widgets_errors(body) == []


async def test_on_this_day_and_favourite_cards(client, rt):  # noqa: F811
    now = datetime.now()
    taken = now.replace(year=now.year - 3, hour=12)
    old = await _photo(client, rt, "red", file_created_at=taken)
    fav = await _photo(client, rt, "green", is_favorite=True)
    body = (await client.get("/api/hm/widgets", headers=rt("anna"))).json()
    assert hc.widgets_errors(body) == []
    cards = {c["id"]: c for c in body["cards"]}
    assert set(cards) == {"on-this-day", "favourite"}
    assert cards["on-this-day"]["data"] == {"image": f"api/hm/picture/{old}",
                                            "caption": f"{taken:%d.%m.%Y}"}
    assert cards["favourite"]["data"]["image"] == f"api/hm/picture/{fav}"
    assert all(c["sensitivity"] == "personal" and c["template"] == "image" for c in cards.values())
    assert cards["on-this-day"]["title"]["ru"] == "В этот день"
    assert all(c["role"] == "photo" for c in cards.values())


async def test_a_meme_has_the_photo_role_too(client, rt, monkeypatch):  # noqa: F811
    await _photo(client, rt, "green", is_favorite=True)
    monkeypatch.setattr(settings, "PROFILE", "memes")
    body = (await client.get("/api/hm/widgets", headers=rt("anna"))).json()
    assert hc.widgets_errors(body) == []
    assert [c["id"] for c in body["cards"]] == ["favourite"] and body["cards"][0]["role"] == "photo"
    assert body["cards"][0]["uri"].startswith("hm:")


async def test_widgets_need_a_person(client):
    assert (await client.get("/api/hm/widgets")).status_code == 401


async def test_wallpaper_sources_and_images(client, rt):  # noqa: F811
    a = await _photo(client, rt, "red", is_favorite=True)
    b = await _photo(client, rt, "green")
    hidden = await _photo(client, rt, "blue", is_favorite=True, is_hidden=True)
    album = (await client.post("/api/hm/collections", json={"title": "Summer", "items": [str(b), str(a)]},
                               headers=rt("ben"))).json()
    sources = (await client.get("/api/hm/wallpaper", headers=rt("anna"))).json()
    assert hc.wallpaper_sources_errors(sources) == []
    assert [s["id"] for s in sources["sources"]] == ["favourites", f"album-{album['id']}"]
    favs = (await client.get("/api/hm/wallpaper", params={"source": "favourites"}, headers=rt("anna"))).json()
    assert hc.wallpaper_images_errors(favs) == []
    assert [i["id"] for i in favs["images"]] == [str(a)] and hidden != a
    pics = (await client.get("/api/hm/wallpaper", params={"source": f"album-{album['id']}"},
                             headers=rt("anna"))).json()
    assert [i["id"] for i in pics["images"]] == [str(b), str(a)]
    for bad in ("nope", "album-999", "album-x"):
        assert (await client.get("/api/hm/wallpaper", params={"source": bad},
                                 headers=rt("anna"))).status_code == 404


async def test_a_small_showable_original_is_its_own_picture(client, rt):  # noqa: F811
    mid = await _photo(client, rt, "red")
    r = await client.get(f"/api/hm/picture/{mid}", params={"w": 2000, "h": 3000}, headers=rt("anna"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


async def test_a_heic_is_never_sent(client, rt):  # noqa: F811
    mid = await _photo(client, rt, "red", mime_type="image/heic")
    r = await client.get(f"/api/hm/picture/{mid}", params={"w": 300, "h": 300}, headers=rt("anna"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(r.content)).format == "JPEG"


async def test_wallpaper_copy_is_made_on_request_and_removed_with_the_item(client, rt):  # noqa: F811
    mid = await _photo(client, rt, "red", file_size=renditions.FLOOR_BYTES + 1)
    async with test_session_factory() as s:
        meme = await s.get(Meme, mid)
    # Never warmed: the warmer's list of missing sizes does not name it.
    assert "wallpaper" not in renditions.missing_for(meme)
    assert not os.path.exists(renditions.path_for(meme, "wallpaper"))
    for edge, size in ((600, "card"), (1200, "display"), (2880, "wallpaper"), (5000, "wallpaper")):
        r = await client.get(f"/api/hm/picture/{mid}", params={"w": edge, "h": 10}, headers=rt("anna"))
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert os.path.exists(renditions.path_for(meme, size))
    assert renditions.remove(meme) == 3
    assert not os.path.exists(renditions.path_for(meme, "wallpaper"))


async def test_picture_is_only_what_the_person_may_see(client, rt):  # noqa: F811
    mid = await _photo(client, rt, "red", is_hidden=True)
    assert (await client.get(f"/api/hm/picture/{mid}", headers=rt("anna"))).status_code == 404
    assert (await client.get("/api/hm/picture/999", headers=rt("anna"))).status_code == 404


def test_ladder_matches_the_rendition_sizes():
    assert [px for _, px in widgets.LADDER] == [640, 1280, 2880]
