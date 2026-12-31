"""Contract 1.13 views (hmkit contract/spec.md §13, app/api/views.py): the
document for every profile, the list and its paging, the detail, the edit and
the delete, each as the person HMC calls as.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, update

from app import profiles
from app.api import views
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import _ingest, _png, rt  # noqa: F401


def _entity():
    return views.document()["entities"][0]


_views_errors = hc.views_errors


@pytest.mark.parametrize("key", sorted(profiles.PROFILES))
def test_every_profile_passes_hmkit(key):
    doc = views.document(key)
    p = profiles.get(key)
    from app import feed
    kinds = [p.kind] + (["place"] if feed.place_field(key) else []) + (
        ["collection"] if profiles.has_module("collections", key) else []) + (
        ["person"] if profiles.has_module("faces", key) else [])
    assert _views_errors(doc, {"app": "hmedia", "entities": kinds}) == []
    assert [e["kind"] for e in doc["entities"]] == kinds
    layouts = doc["entities"][0]["layouts"]
    # A pin only where the deployment draws a map and has a place to put one on.
    assert ("map" in layouts) == (profiles.has_module("map", key)
                                  and any(f.kind == "place" for f in p.fields))
    assert layouts[0] == "gallery" and set(layouts) <= {"gallery", "map"}   # the web's (1.15)


@pytest.mark.parametrize("key", sorted(profiles.PROFILES))
def test_every_label_is_in_every_language(key):
    """hmobile#518: a German phone read Places, People and Edit in English."""
    def short(node):
        if isinstance(node, dict):
            if isinstance(node.get("en"), str) and set(node) != set(views.LANGS):
                yield node
            for v in node.values():
                yield from short(v)
        elif isinstance(node, list):
            for v in node:
                yield from short(v)
    document = views.document(key, text_available=True)
    assert list(short(document)) == []
    for entity in document["entities"]:
        for action in entity.get("actions", []):
            for field in action.get("form", []):
                assert field["labels"]["en"] == field["label"]
                if "help" in field:
                    assert field["helps"]["en"] == field["help"]


@pytest.mark.parametrize("lang, says", [("de", "KI"), ("ru", "ИИ"), ("en", "AI"), ("fr", "AI")])
async def test_describe_refuses_in_the_readers_language(client, rt, monkeypatch, lang, says):  # noqa: F811
    from app.api import ai
    asked = []

    async def off(**kw):
        asked.append(kw["lang"])
        return {"source": "no_answer", "text": "", "reason": "off", "model": None}
    monkeypatch.setattr(ai, "describe_item", off)
    ids = await _three(client, rt)
    r = await client.post(f"/api/hm/items/{ids[0]}/describe", json={},
                          headers={**rt("ben"), "Accept-Language": lang})
    assert r.status_code == 503 and says in r.json()["detail"].split(), r.text
    assert asked == [lang if lang in views.LANGS else "en"]
    assert set(ai.DESCRIBE_PROMPT) == set(ai.DESCRIBE_SYSTEM) == set(views.LANGS)


def test_gallery_follows_the_skins():
    """`gallery` (1.15) says what skins.css draws on a phone: square only where
    the skin crops to 1, columns its --grid-cols-narrow, else whole [1, 2]."""
    import re
    from pathlib import Path
    css = (Path(__file__).resolve().parents[2] / "frontend/public/styles/skins.css").read_text()
    blocks = {}
    for m in re.finditer(r':root\[data-skin="([a-z]+)"\] \{([^}]*)\}', css):
        blocks.setdefault(m.group(1), "")
        blocks[m.group(1)] += m.group(2)
    for key in profiles.PROFILES:
        skin = profiles.get(key).skin
        body = blocks.get(skin, "")
        cols = re.search(r"--grid-cols-narrow:\s*([\d ]+);", body)
        ratio = re.search(r"--card-media-ratio:\s*([^;]+);", body)
        want = {"tile": "square" if ratio and ratio.group(1).strip() == "1" else "whole",
                "columns": [int(n) for n in cols.group(1).split()] if cols else [1, 2]}
        assert views.document(key)["entities"][0]["gallery"] == want, skin


async def test_declared_and_served(client, rt):  # noqa: F811
    app_doc = (await client.get("/.well-known/hm-app.json")).json()
    assert app_doc["views"] == "api/hm/views"
    r = await client.get("/api/hm/views", headers=rt("anna"))
    assert r.status_code == 200 and _views_errors(r.json(), app_doc) == []


async def test_every_route_refuses_a_stranger(client, rt):  # noqa: F811
    for method, path in (("GET", "views"), ("GET", "items"), ("GET", "items/1"),
                         ("PATCH", "items/1"), ("DELETE", "items/1")):
        r = await client.request(method, f"/api/hm/{path}")
        assert r.status_code == 401, (method, path, r.status_code)


async def test_list_pages_newest_first_and_hides_the_hidden(client, rt):  # noqa: F811
    ids = []
    for color in ("red", "green", "blue"):
        ids.append((await _ingest(client, rt, body=_png(color), name=f"{color}.png")).json()["from"]["uri"]
                   .rsplit("/", 1)[1])
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[0])).values(is_hidden=True))
        await s.commit()
    first = (await client.get("/api/hm/items", params={"limit": "1"}, headers=rt("ben"))).json()
    assert hc.page_errors(first, _entity()) == []
    # `next` is opaque (6.42.0, contract 1.46): a keyset on (taken, id), not an id.
    assert [i["id"] for i in first["items"]] == [ids[2]] and first["next"] not in (None, ids[2])
    rest = (await client.get("/api/hm/items", params={"after": first["next"]}, headers=rt("ben"))).json()
    assert [i["id"] for i in rest["items"]] == [ids[1]] and rest["next"] is None
    # The hidden one is the admin's to see, and a 404 to anybody else.
    assert (await client.get(f"/api/hm/items/{ids[0]}", headers=rt("ben"))).status_code == 404
    got = await client.get(f"/api/hm/items/{ids[0]}", headers=rt("boss"))
    assert got.status_code == 200 and hc.item_errors(got.json(), _entity()) == []
    assert got.json()["name"] == "red.png" and got.json()["picture"] == f"api/memes/{ids[0]}/thumbnail?o=1"
    # 1.43 list.preview: the 1280 px copy a model scores, never the 200 px thumb
    assert rest["items"][0]["preview"] == f"api/memes/{ids[1]}/view?size=display"
    assert _entity()["list"]["preview"] == "preview"
    assert (await client.get("/api/hm/items/x", headers=rt("ben"))).status_code == 404
    assert (await client.get("/api/hm/items", params={"after": "x"}, headers=rt("ben"))).status_code == 400


async def test_search_finds_by_name(client, rt):  # noqa: F811
    await _ingest(client, rt, body=_png("red"), name="sunset.png")
    await _ingest(client, rt, body=_png("blue"), name="harbour.png")
    r = (await client.get("/api/hm/items", params={"q": "sunset"}, headers=rt("ben"))).json()
    assert [i["name"] for i in r["items"]] == ["sunset.png"] and r["next"] is None


async def test_edit_answers_the_fresh_item(client, rt):  # noqa: F811
    iid = (await _ingest(client, rt)).json()["from"]["uri"].rsplit("/", 1)[1]
    path = f"/api/hm/items/{iid}"
    # Anybody who can see it may correct it (`may_edit`), not only who added it.
    r = await client.patch(path, json={"description": "a cat", "favorite": True}, headers=rt("ben"))
    assert r.status_code == 200, r.text
    assert r.json()["description"] == "a cat" and r.json()["favorite"] is True
    assert hc.item_errors(r.json(), _entity()) == []
    for bad in ({}, {"uploader": 1}, {"favorite": "yes"}, {"description": 3}, {"text": None}):
        assert (await client.patch(path, json=bad, headers=rt("ben"))).status_code == 400, bad
    async with test_session_factory() as s:
        m = (await s.execute(select(Meme))).scalars().one()
    assert m.description == "a cat" and m.is_favorite


async def test_delete_is_the_pages_rule(client, rt):  # noqa: F811
    iid = (await _ingest(client, rt)).json()["from"]["uri"].rsplit("/", 1)[1]
    path = f"/api/hm/items/{iid}"
    assert (await client.delete(path, headers=rt("ben"))).status_code == 403
    assert (await client.delete(path, headers=rt("anna"))).status_code == 204
    assert (await client.delete(path, headers=rt("anna"))).status_code == 404


@pytest.mark.parametrize("key", sorted(profiles.PROFILES))
def test_an_item_matches_its_profiles_fields(monkeypatch, key):
    from datetime import datetime
    from app.config import settings
    monkeypatch.setattr(settings, "PROFILE", key)
    fields = [f for f in profiles.get(key).fields]
    attrs = {f.key: {"number": 1990, "flag": True, "place": "no-such-place"}.get(f.kind, "x")
             for f in fields}
    import json
    m = Meme(id=7, filename="a.jpg", original_filename="a.jpg", mime_type="image/jpeg",
             attrs=json.dumps(attrs), is_favorite=False, file_created_at=datetime(2001, 2, 3, 23, 30),
             uploaded_at=datetime(2026, 10, 23, 12, 0))
    m.people = []
    it = views.item(m)
    assert hc.item_errors(it, views.document(key)["entities"][0]) == []
    # EXIF local time: the day it says, never moved by a zone.
    assert it["taken"] == "2001-02-03" and it["added"] == "2026-10-23T12:00:00Z"
    for f in fields:
        if f.kind == "place":  # a forged key draws no pin
            assert it[f.key] is None and it[f"{f.key}_geo"] is None


async def test_random_histogram_and_until(client, rt):  # noqa: F811
    """1.14 (hmkit#229): the web view's Random and scrubber over the whole archive."""
    from datetime import datetime
    ids = []
    for color, when in (("red", datetime(2024, 1, 5)), ("green", datetime(2024, 3, 9)),
                        ("blue", datetime(2024, 3, 20))):
        iid = (await _ingest(client, rt, body=_png(color), name=f"{color}.png")).json()["from"]["uri"].rsplit("/", 1)[1]
        async with test_session_factory() as s:
            await s.execute(update(Meme).where(Meme.id == int(iid)).values(file_created_at=when))
            await s.commit()
        ids.append(iid)
    e = _entity()
    # The route still answers a histogram; since hmedia#221 no profile draws the ruler,
    # so none declares it (test_random_and_ruler_only_where_the_web_draws_them).
    assert e["list"]["random"] and not e["list"]["histogram"]
    r = (await client.get("/api/hm/items", params={"order": "random", "limit": "2"}, headers=rt("ben"))).json()
    assert hc.page_errors(r, e) == [] and len(r["items"]) == 2 and r["next"] is None
    h = (await client.get("/api/hm/items", params={"histogram": "month"}, headers=rt("ben"))).json()
    assert hc.histogram_errors(h) == [] and h["buckets"] == [{"key": "2024-03", "count": 2},
                                                              {"key": "2024-01", "count": 1}]
    first = (await client.get("/api/hm/items", params={"until": "2024-03", "limit": "2"}, headers=rt("ben"))).json()
    assert hc.page_errors(first, e) == [] and [i["id"] for i in first["items"]] == [ids[2], ids[1]]
    rest = (await client.get("/api/hm/items", params={"until": "2024-03", "after": first["next"]},
                             headers=rt("ben"))).json()
    assert [i["id"] for i in rest["items"]] == [ids[0]] and rest["next"] is None
    jan = (await client.get("/api/hm/items", params={"until": "2024-01"}, headers=rt("ben"))).json()
    assert [i["id"] for i in jan["items"]] == [ids[0]]
    for bad in ({"until": "2024-3"}, {"until": "x"}, {"histogram": "day"}):
        assert (await client.get("/api/hm/items", params=bad, headers=rt("ben"))).status_code == 400, bad


async def _three(client, rt):
    ids = []
    for color in ("red", "green", "blue"):
        ids.append((await _ingest(client, rt, body=_png(color), name=f"{color}.png")).json()["from"]["uri"]
                   .rsplit("/", 1)[1])
    return ids


async def test_favourite_filter_on_every_list(client, rt):  # noqa: F811
    """1.16 field filter `favorite` (hmobile#67, #70): the web's heart chip, on
    pages, Random, the scrubber and a search alike."""
    ids = await _three(client, rt)
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id.in_([int(ids[0]), int(ids[2])])).values(is_favorite=True))
        await s.execute(update(Meme).where(Meme.id == int(ids[2])).values(is_hidden=True))
        await s.commit()
    e = _entity()
    assert {"key": "favorite"} in e["list"]["filters"]
    fav = lambda **p: client.get("/api/hm/items", params={"favorite": "true", **p}, headers=rt("ben"))
    r = (await fav()).json()
    assert hc.page_errors(r, e) == [] and [i["id"] for i in r["items"]] == [ids[0]]   # hidden stays hidden
    assert [i["id"] for i in (await fav(order="random", limit="9")).json()["items"]] == [ids[0]]
    assert sum(b["count"] for b in (await fav(histogram="month")).json()["buckets"]) == 1
    assert [i["id"] for i in (await fav(q="green")).json()["items"]] == []
    for bad in ({"favorite": "false"}, {"favorite": "1"}, {"lang": "ru"} if not views._lang_filter(
            profiles.get(views.settings.PROFILE)) else {"lang": "de"}, {"match": "words"}):
        assert (await client.get("/api/hm/items", params=bad, headers=rt("ben"))).status_code == 400, bad


async def test_search_by_picture_is_the_webs_handful(client, rt, monkeypatch):  # noqa: F811
    """1.16 `list.picture` (hmobile#72): `similarity.search`, visible only."""
    ids = await _three(client, rt)
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[1])).values(is_hidden=True))
        await s.commit()
    monkeypatch.setattr(views.recognition, "available", lambda: True)

    async def fake(db, q, limit=6):
        return [(int(i), 0.3) for i in reversed(ids)][:limit]
    monkeypatch.setattr(views.similarity, "search", fake)
    r = (await client.get("/api/hm/items", params={"q": "a cat", "match": "picture"}, headers=rt("ben"))).json()
    assert hc.page_errors(r, _entity()) == [] and r["next"] is None
    assert [i["id"] for i in r["items"]] == [ids[2], ids[0]]
    monkeypatch.setattr(views.recognition, "available", lambda: False)
    r = (await client.get("/api/hm/items", params={"q": "a cat", "match": "picture"}, headers=rt("ben"))).json()
    assert r == {"items": [], "next": None}


async def test_near_groups_the_same_shot_and_keeps_the_vectors(client, rt, monkeypatch):  # noqa: F811
    """1.41 `list.near`: groups of the asked ids by search's own vectors,
    hidden ones in neither list, nothing when the model is off."""
    import numpy as np
    ids = await _three(client, rt)
    four = (await _ingest(client, rt, body=_png("black"), name="black.png")).json()["from"]["uri"].rsplit("/", 1)[1]
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(four)).values(is_hidden=True))
        await s.commit()
    monkeypatch.setattr(views.recognition, "available", lambda: True)
    # ids[0] and ids[2] the same shot, ids[1] apart, the hidden one like ids[0], `x` no vector
    vec = np.array([[1, 0], [0, 1], [0.999, 0.0447], [1, 0]], dtype=np.float32)

    async def vectors(db):
        return "siglip2-vit-b16", vec, [int(ids[0]), int(ids[1]), int(ids[2]), int(four)]
    monkeypatch.setattr(views.similarity, "vectors", vectors)
    x = (await _ingest(client, rt, body=_png("white"), name="white.png")).json()["from"]["uri"].rsplit("/", 1)[1]
    asked = [ids[1], ids[2], four, "999999", x, ids[0], ids[2]]
    r = await client.get("/api/hm/items", params={"near": ",".join(asked)}, headers=rt("ben"))
    assert r.status_code == 200 and hc.near_errors(r.json(), asked) == []
    assert r.json() == {"model": "siglip2-vit-b16", "groups": [[ids[2], ids[0]]], "missing": [x]}
    for bad in ("", "1,,2", ",".join(["1"] * 201)):
        assert (await client.get("/api/hm/items", params={"near": bad}, headers=rt("ben"))).status_code == 400
    monkeypatch.setattr(views.recognition, "available", lambda: False)
    r = (await client.get("/api/hm/items", params={"near": f"{ids[0]},{ids[2]}"}, headers=rt("ben"))).json()
    assert r == {"model": None, "groups": [], "missing": [ids[0], ids[2]]}


async def test_report_and_change_date(client, rt):  # noqa: F811
    """1.16: `report` (hmobile#77) through the page's report; `date` (hmobile#76)
    through bulk, which now checks `may_edit` per item as the single edit does."""
    from app.models import Report
    ids = await _three(client, rt)
    r = await client.post(f"/api/hm/items/{ids[0]}/report", json={"body": "wrong date"}, headers=rt("ben"))
    assert r.status_code == 200 and r.json()["id"] == ids[0], r.text
    async with test_session_factory() as s:
        assert [x.body for x in (await s.execute(select(Report))).scalars()] == ["wrong date"]
    assert (await client.post(f"/api/hm/items/{ids[0]}/report", json={"body": " "},
                              headers=rt("ben"))).status_code == 400
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[2])).values(is_hidden=True))
        await s.commit()
    assert (await client.post(f"/api/hm/items/{ids[2]}/report", json={"body": "x"},
                              headers=rt("ben"))).status_code == 404
    declared = any(a["id"] == "date" for a in _entity()["actions"])
    assert declared == profiles.has_module("bulk")
    r = await client.post("/api/hm/items/date", json={"ids": [ids[0], ids[1]], "taken": "2020-02-03"},
                          headers=rt("ben"))
    if not declared:
        assert r.status_code == 404
        return
    assert r.status_code == 200, r.text
    assert [(i["id"], i["taken"]) for i in r.json()["items"]] == [(ids[0], "2020-02-03"), (ids[1], "2020-02-03")]
    for bad in ({"ids": [ids[0]], "taken": "3 Feb"}, {"ids": [], "taken": "2020-02-03"}, {"ids": [ids[0]]}):
        assert (await client.post("/api/hm/items/date", json=bad, headers=rt("ben"))).status_code == 400, bad
    # a hidden one is 404 and nothing moves
    assert (await client.post("/api/hm/items/date", json={"ids": [ids[0], ids[2]], "taken": "2021-01-01"},
                              headers=rt("ben"))).status_code == 404
    assert (await client.get(f"/api/hm/items/{ids[0]}", headers=rt("ben"))).json()["taken"] == "2020-02-03"


async def test_bulk_attrs_cannot_reach_a_hidden_item(client, rt):  # noqa: F811
    from app.api import bulk
    ids = await _three(client, rt)
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[2])).values(is_hidden=True))
        await s.commit()
    async with test_session_factory() as s:
        ben = (await s.execute(select(views.User).where(views.User.username == "ben"))).scalars().first()
        if ben is None:
            pytest.skip("no local ben row in this fixture")
        if not bulk._enabled():
            pytest.skip("no bulk module in this profile")
        out = await bulk.set_attrs(bulk.BulkAttrs(ids=[int(ids[0]), int(ids[2])], when="2019-01-01"),
                                   current_user=ben, db=s)
    assert out["changed"] == 1 and out["missing"] == [int(ids[2])]


async def test_ask_is_the_archive_half_and_only_what_the_reader_sees(client, rt, monkeypatch):  # noqa: F811
    """1.16 `ask` (hmobile#75): Ask AI's archive pick, offered only visible rows."""
    from app.api import ai
    ids = await _three(client, rt)
    async with test_session_factory() as s:
        await s.execute(update(Meme).values(ocr_text="words"))
        await s.execute(update(Meme).where(Meme.id == int(ids[1])).values(is_hidden=True))
        await s.commit()
    offered = []

    async def model(prompt, system):
        offered.extend(int(x.split(",")[0]) for x in system.split("ID: ")[1:])
        return ids[0]
    monkeypatch.setattr(ai, "call_ai_api", model)
    assert views.document()["ask"] == {"path": "api/hm/ask"}
    r = await client.post("/api/hm/ask", json={"q": "something red", "lang": "en"}, headers=rt("ben"))
    assert r.status_code == 200 and hc.ask_errors(r.json()) == [], r.text
    assert r.json()["refs"][0].endswith(f"/{ids[0]}")
    assert int(ids[1]) not in offered and int(ids[0]) in offered     # the hidden one never leaves the box
    assert (await client.post("/api/hm/ask", json={"q": ""}, headers=rt("ben"))).status_code == 400

    async def down(prompt, system):
        raise ai.HTTPException(503, "AI is not configured")
    monkeypatch.setattr(ai, "call_ai_api", down)
    assert (await client.post("/api/hm/ask", json={"q": "x"}, headers=rt("ben"))).status_code == 503


async def test_theme_is_the_household_theme_in_the_skins_accent(client, rt, monkeypatch):  # noqa: F811
    """1.16 `theme` (hmobile#86)."""
    skin = profiles.get(views.settings.PROFILE).skin
    light, dark = views.ACCENT.get(skin, views.ACCENT_DEFAULT)
    for governed, want in ((None, {"accent": light}), ("light", {"scheme": "light", "accent": light}),
                           ("dark", {"scheme": "dark", "accent": dark}),
                           ("tron", {"accent": light})):
        def g(v=governed):
            return v
        monkeypatch.setattr(views.theme_mod, "governed", lambda: g())
        doc = (await client.get("/api/hm/views", headers=rt("ben"))).json()
        assert doc["theme"] == want and _views_errors(doc) == [], governed


async def test_places_are_the_webs_chips(client, rt, monkeypatch):  # noqa: F811
    """1.16 `place` (hmobile#73): where the deployment draws its map, every place
    the reader has something at, biggest first; an item names it as a ref and
    the list narrows to it. A place only a hidden item is at is not the reader's."""
    import json
    from app import feed
    from app.config import settings
    monkeypatch.setattr(settings, "PROFILE", "photos")
    ids = await _three(client, rt)
    where = {ids[0]: "g:616052", ids[1]: "g:616052", ids[2]: "c:FR"}   # Yerevan twice, France
    async with test_session_factory() as s:
        for iid, key in where.items():
            await s.execute(update(Meme).where(Meme.id == int(iid)).values(attrs=json.dumps({"where": key})))
        await s.execute(update(Meme).where(Meme.id == int(ids[2])).values(is_hidden=True))
        await s.commit()
    app_doc = (await client.get("/.well-known/hm-app.json")).json()
    doc = (await client.get("/api/hm/views", headers=rt("ben"))).json()
    assert app_doc["entities"] == ["photograph", "place", "collection", "person"] and _views_errors(doc, app_doc) == []
    photo, place = doc["entities"][:2]
    assert {"key": "place"} in photo["list"]["filters"] and place["layouts"] == ["list"]
    r = (await client.get("/api/hm/places", headers=rt("ben"))).json()
    assert hc.page_errors(r, place) == [] and r["next"] is None
    assert [(i["id"], i["count"]) for i in r["items"]] == [("g.616052", 2)]          # France is hidden
    one = (await client.get("/api/hm/places/g.616052", headers=rt("ben"))).json()
    assert hc.item_errors(one, place) == [] and one["name"].startswith("Yerevan")
    detail = (await client.get(f"/api/hm/items/{ids[0]}", headers=rt("ben"))).json()
    assert detail["place"] == feed.place_uri("g:616052") and hc.item_errors(detail, photo) == []
    at = (await client.get("/api/hm/items", params={"place": "g.616052"}, headers=rt("ben"))).json()
    assert sorted(i["id"] for i in at["items"]) == sorted(ids[:2])
    rnd = (await client.get("/api/hm/items", params={"place": "g.616052", "order": "random"},
                            headers=rt("ben"))).json()
    assert len(rnd["items"]) == 2
    for bad in ("c.FR", "g.0", "nonsense"):   # hidden-only, unknown, forged: none of the reader's
        assert (await client.get("/api/hm/items", params={"place": bad}, headers=rt("ben"))).status_code == 404
        assert (await client.get(f"/api/hm/places/{bad}", headers=rt("ben"))).status_code == 404
    got = (await client.get("/api/hm/resolve", params={"uri": feed.place_uri("g:616052")},
                            headers=rt("ben"))).json()
    assert got["kind"] == "place" and got["label"] == one["name"]
    assert (await client.get("/api/hm/resolve", params={"uri": feed.place_uri("c:FR")},
                             headers=rt("ben"))).status_code == 404
    assert (await client.get("/api/hm/places")).status_code == 401


async def test_the_map_index_is_every_pin_and_revalidates(client, rt, monkeypatch):  # noqa: F811
    """1.61 `map` (hmedia#274, hmobile#270): the pins in one answer, an ETag,
    304 to it; a hidden photo leaves it and changes the tag."""
    import json
    from app.config import settings
    monkeypatch.setattr(settings, "PROFILE", "photos")
    ids = await _three(client, rt)
    async with test_session_factory() as s:
        for iid, key in {ids[0]: "g:616052", ids[1]: "c:FR"}.items():
            await s.execute(update(Meme).where(Meme.id == int(iid)).values(attrs=json.dumps({"where": key})))
        await s.commit()
    doc = (await client.get("/api/hm/views", headers=rt("ben"))).json()
    assert doc["entities"][0]["map"] == {"path": views.MAP} and _views_errors(doc) == []
    r = await client.get("/api/hm/map", headers=rt("ben"))
    assert r.status_code == 200 and hc.map_index_errors(r.json()) == []
    got = {i["id"]: i for i in r.json()["items"]}
    assert sorted(got) == sorted(ids[:2])                     # the third has no place
    assert got[ids[0]]["thumb"] == f"api/memes/{ids[0]}/thumbnail?o=1" and got[ids[0]]["date"]
    tag = r.headers["etag"]
    assert r.headers["content-encoding"] == "gzip" and tag.startswith("W/")
    plain = await client.get("/api/hm/map", headers={**rt("ben"), "Accept-Encoding": "identity"})
    assert plain.json() == r.json() and "W/" + plain.headers["etag"] == tag
    again = await client.get("/api/hm/map", headers={**rt("ben"), "If-None-Match": tag})
    assert again.status_code == 304 and again.content == b""
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[1])).values(is_hidden=True))
        await s.commit()
    r = await client.get("/api/hm/map", headers={**rt("ben"), "If-None-Match": tag})
    assert r.status_code == 200 and [i["id"] for i in r.json()["items"]] == [ids[0]]
    assert r.headers["etag"] != tag
    assert (await client.get("/api/hm/map")).status_code == 401


async def test_no_places_without_a_map(client, rt):  # noqa: F811
    """The memes profile draws no map: no place entity, no filter, no route."""
    from app import feed
    if feed.place_field():
        pytest.skip("this test profile has places")
    assert [e["kind"] for e in views.document()["entities"]] == [feed.kind()]
    assert (await client.get("/api/hm/places", headers=rt("ben"))).status_code == 404
    assert (await client.get("/api/hm/map", headers=rt("ben"))).status_code == 404
    assert "map" not in views.document()["entities"][0]
    assert (await client.get("/api/hm/items", params={"place": "g.616052"}, headers=rt("ben"))).status_code == 400


async def test_describe_prepares_without_saving(client, rt, monkeypatch):  # noqa: F811
    from app.api import ai
    action = next(a for a in _entity()["actions"] if a["id"] == "describe")
    assert action["method"] == "PATCH" and action["path"] == views.ITEMS + "/{id}"
    assert action["prepare"] == views.ITEMS + "/{id}/describe"
    ids = await _three(client, rt)
    calls = []
    async def fake(**kw):
        calls.append(kw["meme_id"])
        return {"source": "model", "text": "a red square", "reason": "", "model": "m"}
    monkeypatch.setattr(ai, "describe_item", fake)
    path = f"/api/hm/items/{ids[0]}"
    before = (await client.get(path, headers=rt("ben"))).json()
    r = await client.post(path + "/describe", json={}, headers=rt("ben"))
    assert r.status_code == 200, r.text
    assert hc.prepared_form_errors(r.json(), action) == []
    assert r.json() == {"values": {"description": "a red square"},
                        "proposals": {"description": "a red square"}}
    # Cancelling here leaves the entire content response unchanged.
    assert (await client.get(path, headers=rt("ben"))).json() == before
    assert (await client.patch(path, json={"description": "Chosen by the person"},
                               headers=rt("ben"))).status_code == 200
    r = await client.post(path + "/describe", json={}, headers=rt("ben"))
    assert r.json()["values"]["description"] == "Chosen by the person"
    assert r.json()["proposals"]["description"] == "a red square"
    assert (await client.get(path, headers=rt("ben"))).json()["description"] == "Chosen by the person"
    # An unchanged initial suggestion remains explicitly submittable.
    other = f"/api/hm/items/{ids[1]}"
    proposal = (await client.post(other + "/describe", json={}, headers=rt("ben"))).json()
    r = await client.patch(other, json=proposal["values"], headers=rt("ben"))
    assert r.status_code == 200 and r.json()["description"] == "a red square"
    count = len(calls)
    for body in ({"description": "do not save"}, [], None):
        assert (await client.post(path + "/describe", json=body, headers=rt("ben"))).status_code == 400
    assert (await client.post(path + "/describe", json={})).status_code == 401
    monkeypatch.setattr(views, "may_edit", lambda *a: False)
    assert (await client.post(path + "/describe", json={}, headers=rt("ben"))).status_code == 403
    assert len(calls) == count


async def test_describe_preserves_concurrent_edits_and_model_failure(client, rt, monkeypatch):  # noqa: F811
    from app.api import ai
    ids = await _three(client, rt)
    async def racing(**kw):
        async with test_session_factory() as s:
            await s.execute(update(Meme).where(Meme.id == kw["meme_id"]).values(description="by hand"))
            await s.commit()
        return {"source": "model", "text": "a red square", "reason": "", "model": "m"}
    monkeypatch.setattr(ai, "describe_item", racing)
    path = f"/api/hm/items/{ids[0]}"
    r = await client.post(path + "/describe", json={}, headers=rt("ben"))
    assert r.status_code == 200 and r.json()["values"]["description"] == "by hand", r.text
    assert r.json()["proposals"]["description"] == "a red square"
    assert (await client.get(path, headers=rt("ben"))).json()["description"] == "by hand"
    async def off(**kw):
        return {"source": "no_answer", "text": "", "reason": "off", "model": None}
    monkeypatch.setattr(ai, "describe_item", off)
    for iid in (ids[0], ids[1]):
        path = f"/api/hm/items/{iid}"
        before = (await client.get(path, headers=rt("ben"))).json()
        r = await client.post(path + "/describe", json={}, headers=rt("ben"))
        assert r.status_code == 503 and "switched off" in r.json()["detail"], r.text
        assert (await client.get(path, headers=rt("ben"))).json() == before
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(ids[2])).values(is_hidden=True))
        await s.commit()
    assert (await client.post(f"/api/hm/items/{ids[2]}/describe", json={},
                              headers=rt("ben"))).status_code == 404


async def test_a_refusal_carries_the_contracts_error_key(client, rt):  # noqa: F811
    # Contract §5: non-2xx is {"error": "<text>"}; the SDKs read nothing else (hmedia#197).
    r = await client.post("/api/hm/items/999999999/describe", json={}, headers=rt("ben"))
    assert r.status_code == 404 and r.json()["error"] == r.json()["detail"] == "no such item"
    r = await client.get("/api/hm/items", params={"after": "x"}, headers=rt("ben"))
    assert r.status_code == 400 and r.json()["error"] == "malformed after"


@pytest.mark.parametrize("key", sorted(profiles.PROFILES))
def test_random_and_ruler_only_where_the_web_draws_them(key):
    """hmedia#217: HMfoto has no Random and no year ruler, so its native list
    must not offer them. hmedia#221: every archive is compact now, so none
    offers the ruler, and every one but HMfoto keeps Random."""
    lst = views.document(key)["entities"][0]["list"]
    p = profiles.get(key)
    assert lst["random"] == ("random" in p.modules)
    assert lst["histogram"] == (p.timeline_bar != "compact")
    if key == "photos":
        assert not lst["random"] and not lst["histogram"] and p.timeline_bar == "compact"
    else:
        assert lst["random"] and not lst["histogram"] and p.timeline_bar == "compact"
