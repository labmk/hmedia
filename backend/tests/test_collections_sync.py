"""Albums carried to the phones (hmedia#233 step C, contract §16): the revision
log, `GET api/hm/sync`, and §16's If-Match on a replace or a delete.
"""
from __future__ import annotations

import pytest
from sqlalchemy import update

from app import feed
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_collections import C, _entity, _photos
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import rt  # noqa: F401

S = "/api/hm/sync"


@pytest.fixture(autouse=True)
def _hmfoto(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


def _ok(body):
    """A well-formed page of photos and albums (2.25), answered with its albums only: the photos
    are app/api/carried.py's, tests/test_carried.py."""
    kinds = [feed.kind(), "collection"]
    errs = hc.sync_page_errors(body, kinds=kinds, entities={k: _entity(k) for k in kinds},
                               classes={"thumbnails", "originals"})
    assert errs == [], errs
    return _albums(body)


def _albums(body):
    return {**body, "changes": [c for c in body["changes"] if "/collection/" in c["uri"]]}


async def _album(client, rt, title, items, who="ben"):  # noqa: F811
    r = await client.post(C, json={"title": title, "items": items}, headers=rt(who))
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_snapshot_carries_each_album_in_order_with_its_files(client, rt):  # noqa: F811
    a, b, c = await _photos(client, rt, 3)
    one = await _album(client, rt, "One", [c, a])
    two = await _album(client, rt, "Two", [b])
    page = _ok((await client.get(S, headers=rt("ben"))).json())
    assert [ch["item"]["id"] for ch in page["changes"]] == [one, two] and page["next"] is None
    first = page["changes"][0]
    assert first["item"]["items"] == [feed.uri(int(c)), feed.uri(int(a))]
    async with test_session_factory() as s:
        want = [(await s.get(Meme, int(i))).content_hash for i in (c, a)]
    assert [r["sha256"] for r in first["resources"]] == want and all(r["optional"] for r in first["resources"])
    assert page["as_of"] == page["changes"][-1]["rev"]


async def test_since_brings_the_replace_and_the_delete_as_a_tombstone(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    one = await _album(client, rt, "One", [a])
    two = await _album(client, rt, "Two", [b])
    held = (await client.get(S, headers=rt("ben"))).json()["as_of"]
    r = await client.put(f"{C}/{one}", json={"title": "One again", "items": [b, a]}, headers=rt("ben"))
    assert (await client.delete(f"{C}/{two}", headers=rt("ben"))).status_code == 204
    page = _ok((await client.get(S, params={"since": held}, headers=rt("ben"))).json())
    changed, gone = page["changes"]
    assert changed["item"]["title"] == "One again" and r.headers["etag"] == f'"{changed["rev"]}"'
    assert gone == {"uri": f"hm://{gone['uri'].split('/')[2]}/collection/{two}", "rev": gone["rev"], "deleted": True}
    assert gone["rev"] > changed["rev"] > held == page["as_of"] - 2
    # A snapshot leaves the deleted one out; nothing new after as_of.
    assert [ch["item"]["id"] for ch in _albums((await client.get(S, headers=rt("ben"))).json())["changes"]] == [one]
    assert (await client.get(S, params={"since": page["as_of"]}, headers=rt("ben"))).json()["changes"] == []


async def test_a_walk_pages_under_one_as_of(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    ids = [await _album(client, rt, t, [a]) for t in ("A", "B", "C")]
    p1 = _ok((await client.get(S, params={"limit": "2"}, headers=rt("ben"))).json())
    await _album(client, rt, "D", [a])          # during the walk: not in it
    p2 = _ok((await client.get(S, params={"after": p1["next"], "limit": "2"}, headers=rt("ben"))).json())
    assert [ch["item"]["id"] for ch in p1["changes"] + p2["changes"]] == ids
    assert p1["as_of"] == p2["as_of"] and p2["next"] is None


async def test_a_photo_hidden_elsewhere_moves_the_scope(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    await _album(client, rt, "T", [a, b], who="boss")
    before = _albums((await client.get(S, headers=rt("ben"))).json())
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == int(b)).values(is_hidden=True))
        await s.commit()
    after = _albums((await client.get(S, headers=rt("ben"))).json())
    assert after["scope"] != before["scope"] and after["as_of"] == before["as_of"] + 1
    assert after["changes"][0]["item"]["items"] == [feed.uri(int(a))] and len(after["changes"][0]["resources"]) == 1


async def test_if_match_answers_412_with_current_and_410_with_the_tombstone(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    cid = await _album(client, rt, "T", [a])
    rev = (await client.get(f"{C}/{cid}", headers=rt("ben"))).headers["etag"]
    assert (await client.put(f"{C}/{cid}", json={"title": "U", "items": [a]}, headers=rt("ben"))).status_code == 200
    stale = await client.put(f"{C}/{cid}", json={"title": "V", "items": [a]}, headers={**rt("ben"), "If-Match": rev})
    assert stale.status_code == 412 and stale.json()["current"]["title"] == "U"
    assert f'"{stale.json()["rev"]}"' == stale.headers["etag"] != rev
    assert (await client.delete(f"{C}/{cid}", headers={**rt("ben"), "If-Match": rev})).status_code == 412
    assert (await client.delete(f"{C}/{cid}", headers=rt("ben"))).status_code == 204
    gone = await client.put(f"{C}/{cid}", json={"title": "W", "items": [a]}, headers={**rt("ben"), "If-Match": rev})
    assert gone.status_code == 410 and gone.json()["tombstone"]["deleted"] is True
    assert (await client.put(f"{C}/{cid}", json={"title": "W", "items": [a]}, headers=rt("ben"))).status_code == 404


async def test_refusals(client, rt):  # noqa: F811
    for q in ({"since": "x"}, {"limit": "0"}, {"limit": "501"}, {"after": "1.2"}, {"after": "a.b.c"}):
        assert (await client.get(S, params=q, headers=rt("ben"))).status_code == 400, q
    assert (await client.get(S, params={"since": "99"}, headers=rt("ben"))).status_code == 410
    assert (await client.get(S)).status_code == 401


async def test_if_match_that_is_not_a_quoted_revision_is_400(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    cid = await _album(client, rt, "T", [a])
    for bad in ("*", "3", '"x"', '""'):
        r = await client.put(f"{C}/{cid}", json={"title": "U", "items": [a]}, headers={**rt("ben"), "If-Match": bad})
        assert r.status_code == 400, bad


# Step C2: `Idempotency-Key` on every action (§16 Writes) and the declaration.

def _key(rt, who, op):  # noqa: F811
    return {**rt(who), "Idempotency-Key": op}


async def test_a_repeated_create_makes_one_album_and_answers_the_first_answer(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    body = {"title": "Once", "items": [a]}
    first = await client.post(C, json=body, headers=_key(rt, "ben", "op-1"))
    again = await client.post(C, json=body, headers=_key(rt, "ben", "op-1"))
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json() and again.headers["etag"] == first.headers["etag"]
    assert again.headers["location"] == first.headers["location"] == \
        f"hm://{first.headers['location'].split('/')[2]}/collection/{first.json()['id']}"
    assert [ch["item"]["title"] for ch in _albums((await client.get(S, headers=rt("ben"))).json())["changes"]] == ["Once"]
    # Keys are per person: the same key from another person is their own write.
    other = await client.post(C, json=body, headers=_key(rt, "boss", "op-1"))
    assert other.status_code == 201 and other.json()["id"] != first.json()["id"]


async def test_the_same_key_for_another_request_is_409_and_runs_nothing(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    cid = await _album(client, rt, "T", [a])
    assert (await client.put(f"{C}/{cid}", json={"title": "U", "items": [a]},
                             headers=_key(rt, "ben", "op-2"))).status_code == 200
    clash = await client.put(f"{C}/{cid}", json={"title": "V", "items": [b]}, headers=_key(rt, "ben", "op-2"))
    assert clash.status_code == 409
    assert (await client.get(f"{C}/{cid}", headers=rt("ben"))).json()["title"] == "U"
    assert (await client.post("/api/hm/items/date", json={"items": [a], "taken": "2020-01-01"},
                              headers=_key(rt, "ben", "op-2"))).status_code == 409


async def test_a_repeated_delete_and_a_refusal_answer_as_the_first_time(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    cid = await _album(client, rt, "T", [a])
    for _ in range(2):
        assert (await client.delete(f"{C}/{cid}", headers=_key(rt, "ben", "op-3"))).status_code == 204
    # A 412 is kept too: the retry sees the same refusal, not a write.
    cid = await _album(client, rt, "T2", [a])
    for _ in range(2):
        r = await client.put(f"{C}/{cid}", json={"title": "X", "items": [a]},
                             headers={**_key(rt, "ben", "op-4"), "If-Match": '"999"'})
        assert r.status_code == 412


async def test_photo_actions_take_the_key(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    path = f"/api/hm/items/{a}/report"
    first = await client.post(path, json={"body": "blurred"}, headers=_key(rt, "ben", "op-5"))
    again = await client.post(path, json={"body": "blurred"}, headers=_key(rt, "ben", "op-5"))
    assert first.status_code < 300 and again.status_code == first.status_code and again.content == first.content
    from sqlalchemy import func, select
    from app.models import Report
    async with test_session_factory() as s:
        assert (await s.execute(select(func.count()).select_from(Report))).scalar() == 1


async def test_a_malformed_key_is_400_and_no_key_is_unchanged(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    r = await client.post(C, json={"title": "T", "items": [a]}, headers=_key(rt, "ben", "x" * 201))
    assert r.status_code == 400
    for _ in range(2):
        assert (await client.post(C, json={"title": "T", "items": [a]}, headers=rt("ben"))).status_code == 201
    assert len(_albums((await client.get(S, headers=rt("ben"))).json())["changes"]) == 2


async def test_every_profile_declares_sync_with_its_photos(client, rt, monkeypatch):  # noqa: F811
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["sync"]["kinds"] == [feed.kind(), "collection"]
    assert [c["id"] for c in doc["sync"]["offline"]] == ["thumbnails", "originals"]
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get("/.well-known/hm-app.json")).json()["sync"]["kinds"] == ["meme"]
