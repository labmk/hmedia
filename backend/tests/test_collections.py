"""Collections (hmedia#233, docs/architecture.md): an ordered set of
photos with chapter names, made by its own create action and replaced in
one PUT, as HMCrunchy files an album back through HMC's relay.
"""
from __future__ import annotations

import pytest
from sqlalchemy import update

from app import feed, profiles
from app.api import views
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_views import _views_errors
from tests.test_routing import _ingest, _png, rt  # noqa: F401

C = "/api/hm/collections"


@pytest.fixture(autouse=True)
def _hmfoto(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


def _entity(kind):
    return next(e for e in views.document()["entities"] if e["kind"] == kind)


async def _photos(client, rt, n):  # noqa: F811
    colors = ("red", "green", "blue", "white", "black")[:n]
    return [(await _ingest(client, rt, body=_png(c), name=f"{c}.png")).json()["from"]["uri"].rsplit("/", 1)[1]
            for c in colors]


def test_only_hmfoto_declares_albums(monkeypatch):
    for key in profiles.PROFILES:
        kinds = [e["kind"] for e in views.document(key)["entities"]]
        assert ("collection" in kinds) == (key == "photos"), key
    doc = views.document("photos")
    assert _views_errors(doc, {"app": "hmedia", "entities": [e["kind"] for e in doc["entities"]]}) == []
    form = next(a for a in _entity("collection")["actions"] if a["id"] == "create")["form"]
    assert [(x["key"], x["type"]) for x in form] == [("title", "string"), ("items", "items"), ("chapters", "lines")]
    filters = doc["entities"][0]["list"]["filters"]
    assert {"key": "collection", "path": "api/hm/collections/choices"}.items() <= next(
        f for f in filters if f["key"] == "collection").items()


async def test_create_reads_in_order_with_chapters(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    r = await client.post(C, json={"title": "Summer", "items": [c, a, b],
                                   "chapters": ["1: June", "3: July"]}, headers=rt("ben"))
    assert r.status_code == 201, r.text
    got = r.json()
    assert hc.item_errors(got, _entity("collection")) == []
    assert got["items"] == [feed.uri(int(x)) for x in (c, a, b)]
    assert got["chapters"] == ["1: June", "3: July"] and got["count"] == 3
    assert got["cover"] == f"api/memes/{c}/thumbnail?o=1" and r.headers["etag"] == '"4"'   # after the three photos' (app/api/carried.py)
    page = (await client.get("/api/hm/items", params={"collection": got["id"]}, headers=rt("ben"))).json()
    assert [i["id"] for i in page["items"]] == [c, a, b] and page["next"] is None
    first = (await client.get("/api/hm/items", params={"collection": got["id"], "limit": "2"},
                              headers=rt("ben"))).json()
    assert [i["id"] for i in first["items"]] == [c, a] and first["next"] == "2"
    rest = (await client.get("/api/hm/items", params={"collection": got["id"], "after": "2"},
                             headers=rt("ben"))).json()
    assert [i["id"] for i in rest["items"]] == [b] and rest["next"] is None
    ch = (await client.get(C + "/choices", headers=rt("anna"))).json()
    assert ch == {"items": [{"id": got["id"], "title": "Summer"}]}
    listed = (await client.get(C, headers=rt("anna"))).json()
    assert hc.page_errors(listed, _entity("collection")) == [] and listed["items"][0]["id"] == got["id"]
    assert (await client.get("/api/hm/items", params={"collection": "999"}, headers=rt("ben"))).status_code == 404


async def test_replace_keeps_the_id_and_honours_if_match(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    cid = (await client.post(C, json={"title": "One", "items": [a, b]}, headers=rt("ben"))).json()["id"]
    r = await client.put(f"{C}/{cid}", json={"title": "Two", "items": [c], "chapters": ["1: All"]},
                         headers={**rt("ben"), "If-Match": '"4"'})
    assert r.status_code == 200, r.text
    assert r.json()["id"] == cid and r.json()["items"] == [feed.uri(int(c))] and r.headers["etag"] == '"5"'
    stale = await client.put(f"{C}/{cid}", json={"title": "Three", "items": [a]},
                             headers={**rt("ben"), "If-Match": '"4"'})
    assert stale.status_code == 412
    assert (await client.get(f"{C}/{cid}", headers=rt("ben"))).json()["title"] == "Two"
    # Only its owner or an admin changes it.
    assert (await client.put(f"{C}/{cid}", json={"title": "X", "items": [a]}, headers=rt("anna"))).status_code == 403


async def test_refusals_write_nothing(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    for bad in ({}, {"title": "", "items": [a]}, {"title": "T", "items": []}, {"title": "T", "items": [a, a]},
                {"title": "T", "items": [a, "999"]}, {"title": "T", "items": [int(a)]},
                {"title": "T", "items": [a, b], "chapters": ["2: B", "1: A"]},
                {"title": "T", "items": [a], "chapters": ["2: Out"]},
                {"title": "T", "items": [a], "chapters": ["June"]},
                {"title": "T", "items": [a], "chapters": ["1: "]}):
        assert (await client.post(C, json=bad, headers=rt("ben"))).status_code == 400, bad
    assert (await client.get(C, headers=rt("ben"))).json()["items"] == []


async def test_a_hidden_photo_drops_out_for_others(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    cid = (await client.post(C, json={"title": "T", "items": [a, b, c], "chapters": ["2: Mid"]},
                             headers=rt("boss"))).json()["id"]
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(b)).values(is_hidden=True))
        await s.commit()
    seen = (await client.get(f"{C}/{cid}", headers=rt("ben"))).json()
    assert seen["items"] == [feed.uri(int(a)), feed.uri(int(c))] and seen["chapters"] == ["2: Mid"]
    assert (await client.get(f"{C}/{cid}", headers=rt("boss"))).json()["count"] == 3
    # Someone who cannot see a photo cannot file it either.
    assert (await client.post(C, json={"title": "T", "items": [b]}, headers=rt("ben"))).status_code == 400


async def test_delete_is_the_owners_or_an_admins(client, rt):  # noqa: F811
    (a,) = await _photos(client, rt, 1)
    mine = (await client.post(C, json={"title": "T", "items": [a]}, headers=rt("ben"))).json()["id"]
    theirs = (await client.post(C, json={"title": "U", "items": [a]}, headers=rt("boss"))).json()["id"]
    assert (await client.delete(f"{C}/{theirs}", headers=rt("ben"))).status_code == 403
    assert (await client.delete(f"{C}/{mine}", headers=rt("ben"))).status_code == 204
    assert (await client.delete(f"{C}/{theirs}", headers=rt("boss"))).status_code == 204
    assert (await client.get(f"{C}/{mine}", headers=rt("ben"))).status_code == 404


async def test_declared_in_the_app_document(client, rt):  # noqa: F811
    app_doc = (await client.get("/.well-known/hm-app.json")).json()
    assert "collection" in app_doc["entities"]
    doc = (await client.get("/api/hm/views", headers=rt("ben"))).json()
    assert _views_errors(doc, app_doc) == []


async def test_off_elsewhere(client, rt, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get(C, headers=rt("ben"))).status_code == 404
    assert (await client.get("/api/hm/items", params={"collection": "1"}, headers=rt("ben"))).status_code == 400


async def test_the_web_gallery_opens_an_album_in_order(client, rt):  # noqa: F811
    """Step B: `/api/memes/?collection=` is the album in its order, each photo
    carrying the chapter that starts at it, hidden ones out for the reader."""
    a, b, c = await _photos(client, rt, 3)
    cid = (await client.post(C, json={"title": "T", "items": [c, a, b], "chapters": ["1: Start", "2: Mid"]},
                             headers=rt("boss"))).json()["id"]
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(a)).values(is_hidden=True))
        await s.commit()
    page = (await client.get("/api/memes/", params={"collection": cid, "favorite": "true"},
                             headers=rt("ben"))).json()
    assert [(str(m["id"]), m["chapter"]) for m in page["memes"]] == [(c, "Start"), (b, "Mid")]
    assert page["next_cursor"] is None
    two = (await client.get("/api/memes/", params={"collection": cid, "skip": 1, "limit": 2},
                            headers=rt("boss"))).json()["memes"]
    assert [(str(m["id"]), m["chapter"]) for m in two] == [(a, "Mid"), (b, None)]
    plain = (await client.get("/api/memes/", headers=rt("ben"))).json()["memes"]
    assert plain and all(m["chapter"] is None for m in plain)
    assert (await client.get("/api/memes/", params={"collection": "999"}, headers=rt("ben"))).status_code == 404


async def test_resolve_opens_an_album_on_the_timeline(client, rt, monkeypatch):  # noqa: F811
    """`collection` is in `entities`, so §11 resolve answers its uri; the url is the web
    gallery's `#album/<id>`, where HMC's /_hmc/open lands (HMCrunchy's Open the album)."""
    from app.api import collections
    a, = await _photos(client, rt, 1)
    cid = (await client.post(C, json={"title": "Summer", "items": [a]}, headers=rt("ben"))).json()["id"]
    r = await client.get("/api/hm/resolve", params={"uri": collections.uri(int(cid))}, headers=rt("anna"))
    assert r.status_code == 200, r.text
    assert r.json() == {"uri": collections.uri(int(cid)), "label": "Summer", "url": f"#album/{cid}",
                        "kind": "collection"}
    gone = await client.get("/api/hm/resolve", params={"uri": collections.uri(999)}, headers=rt("anna"))
    assert gone.status_code == 404
    monkeypatch.setattr(settings, "PROFILE", "memes")
    off = await client.get("/api/hm/resolve", params={"uri": collections.uri(int(cid))}, headers=rt("anna"))
    assert off.status_code == 404




# ---- made and edited by hand (hmedia#262, the plan's step E) -------------

def _ids(got):
    return [u.rsplit("/", 1)[1] for u in got["items"]]


async def _get(client, rt, cid, who="ben"):  # noqa: F811
    return (await client.get(f"{C}/{cid}", headers=rt(who))).json()


def test_the_editing_actions_are_declared():
    album = {a["id"]: a for a in _entity("collection")["actions"]}
    assert [(x["key"], x["type"]) for x in album["rename"]["form"]] == [("title", "string")]
    assert album["rename"]["method"] == "PATCH" and album["replace"]["method"] == "PUT"
    photo = {a["id"]: a for a in views.document()["entities"][0]["actions"]}
    for aid, path in (("album-add", "add"), ("album-remove", "remove"), ("album-new", "new")):
        assert photo[aid]["many"] is True and photo[aid]["path"] == f"api/hm/collections/{path}"
    assert photo["album-add"]["form"] == [{"key": "album", "type": "item", "of": "collection", "label": "Album",
                                           "labels": {"en": "Album", "ru": "Альбом", "de": "Album"}}]


async def test_rename_add_remove_reorder_keep_the_identity(client, rt):  # noqa: F811
    a, b, c, d = await _photos(client, rt, 4)
    made = await client.post(C, json={"title": "Trip", "items": [a, b], "chapters": ["1: Day one"]},
                             headers=rt("ben"))
    cid, uri = made.json()["id"], made.headers["location"]
    r = await client.post(C + "/add", json={"ids": [d, c, a], "album": cid}, headers=rt("ben"))
    assert r.status_code == 204
    assert _ids(await _get(client, rt, cid)) == [a, b, d, c]
    # A repeat writes nothing: every photo is already in.
    before = (await client.get(f"{C}/{cid}", headers=rt("ben"))).headers["etag"]
    assert (await client.post(C + "/add", json={"ids": [a], "album": cid}, headers=rt("ben"))).status_code == 204
    assert (await client.get(f"{C}/{cid}", headers=rt("ben"))).headers["etag"] == before
    # Removing the first photo moves its chapter to the next one kept.
    assert (await client.post(C + "/remove", json={"ids": [a], "album": cid},
                              headers=rt("ben"))).status_code == 204
    got = await _get(client, rt, cid)
    assert _ids(got) == [b, d, c] and got["chapters"] == ["1: Day one"]
    etag = (await client.get(f"{C}/{cid}", headers=rt("ben"))).headers["etag"]
    r = await client.put(f"{C}/{cid}", json={"title": "Trip", "items": [c, b, d], "chapters": ["2: Day one"]},
                         headers={**rt("ben"), "If-Match": etag})
    assert r.status_code == 200 and _ids(r.json()) == [c, b, d]
    r = await client.patch(f"{C}/{cid}", json={"title": "Alps"}, headers={**rt("ben"), "If-Match": r.headers["etag"]})
    assert r.status_code == 200, r.text
    assert r.json()["id"] == cid and r.json()["title"] == "Alps" and _ids(r.json()) == [c, b, d]
    assert r.json()["chapters"] == ["2: Day one"]
    sync = (await client.get("/api/hm/sync", headers=rt("ben"))).json()
    assert [ch["uri"] for ch in sync["changes"] if "/collection/" in ch["uri"]] == [uri]


async def test_stale_and_unauthorised_edits_write_nothing(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    cid = (await client.post(C, json={"title": "Mine", "items": [a]}, headers=rt("ben"))).json()["id"]
    assert (await client.post(C + "/add", json={"ids": [b], "album": cid}, headers=rt("ben"))).status_code == 204
    # The add took a new revision, so an edit from the first read is stale.
    stale = await client.patch(f"{C}/{cid}", json={"title": "X"}, headers={**rt("ben"), "If-Match": '"1"'})
    assert stale.status_code == 412 and stale.json()["current"]["title"] == "Mine"
    for call in (client.patch(f"{C}/{cid}", json={"title": "X"}, headers=rt("anna")),
                 client.post(C + "/add", json={"ids": [a], "album": cid}, headers=rt("anna")),
                 client.post(C + "/remove", json={"ids": [a], "album": cid}, headers=rt("anna"))):
        assert (await call).status_code == 403
    refused = [
        client.patch(f"{C}/{cid}", json={"title": "X", "items": [a]}, headers=rt("ben")),
        client.patch(f"{C}/{cid}", json={"title": " "}, headers=rt("ben")),
        client.post(C + "/add", json={"ids": [a], "album": "999"}, headers=rt("ben")),
        client.post(C + "/add", json={"ids": ["999"], "album": cid}, headers=rt("ben")),
        client.post(C + "/add", json={"ids": [a, a], "album": cid}, headers=rt("ben")),
        client.post(C + "/remove", json={"ids": ["999"], "album": cid}, headers=rt("ben")),
        client.post(C + "/remove", json={"ids": [a, b], "album": cid}, headers=rt("ben")),
        client.post(C + "/new", json={"ids": [a]}, headers=rt("ben")),
    ]
    for call in refused:
        assert (await call).status_code == 400
    got = await _get(client, rt, cid)
    assert got["title"] == "Mine" and _ids(got) == [a, b]
    assert (await client.patch(f"{C}/{cid}", json={"title": "X"}, headers=rt("boss"))).status_code == 200


async def test_new_album_from_a_selection(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    assert (await client.post(C + "/new", json={"ids": [c, a], "title": " Picks "},
                              headers=rt("anna"))).status_code == 204
    got = (await client.get(C, headers=rt("anna"))).json()["items"][0]
    assert got["title"] == "Picks" and _ids(got) == [c, a]
    # Anyone signed in makes one; only its owner changes it.
    assert (await client.post(C + "/add", json={"ids": [b], "album": got["id"]},
                              headers=rt("ben"))).status_code == 403


async def test_an_edit_keeps_a_member_its_editor_cannot_see(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    cid = (await client.post(C, json={"title": "T", "items": [a, b, c], "chapters": ["2: Middle"]},
                             headers=rt("ben"))).json()["id"]
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(b)).values(is_hidden=True))
        await s.commit()
    assert _ids(await _get(client, rt, cid)) == [a, c]
    r = await client.put(f"{C}/{cid}", json={"title": "T", "items": [c, a]}, headers=rt("ben"))
    assert r.status_code == 200 and _ids(r.json()) == [c, a]
    # The admin still sees the hidden photo, after the one it followed, with its chapter.
    full = await _get(client, rt, cid, "boss")
    assert _ids(full) == [c, a, b] and full["chapters"] == ["3: Middle"]


async def test_delete_keeps_the_photos(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    cid = (await client.post(C, json={"title": "Gone", "items": [a, b]}, headers=rt("ben"))).json()["id"]
    since = (await client.get("/api/hm/sync", headers=rt("ben"))).json()["as_of"]
    assert (await client.delete(f"{C}/{cid}", headers=rt("ben"))).status_code == 204
    for x in (a, b):
        assert (await client.get(f"/api/hm/items/{x}", headers=rt("ben"))).status_code == 200
    sync = (await client.get("/api/hm/sync", params={"since": since}, headers=rt("ben"))).json()
    assert [(ch["uri"].rsplit("/", 2)[1:], ch.get("deleted")) for ch in sync["changes"]] == [
        (["collection", cid], True)]
