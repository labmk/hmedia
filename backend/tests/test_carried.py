"""The photos carried to the phones (contract §16, 2.25, app/api/carried.py): the trigger-fed
revision log, the two storage classes, who sees what, and §16's If-Match on a photo edit or delete.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select, text, update

from app import feed
from app.config import settings
from app.database import create_sync_log
from app.models import Meme, SyncLog
from tests.conftest import test_session_factory
from tests.test_collections import _entity, _photos
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import rt  # noqa: F401

S = "/api/hm/sync"
CLASSES = {"thumbnails", "originals"}


@pytest.fixture(autouse=True)
def _hmfoto(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


async def _walk(client, rt, who="ben", **params):  # noqa: F811
    body = (await client.get(S, params=params, headers=rt(who))).json()
    kinds = [feed.kind(), "collection"]
    errs = hc.sync_page_errors(body, kinds=kinds, entities={k: _entity(k) for k in kinds}, classes=CLASSES)
    assert errs == [], errs
    return body


async def _sql(stmt, **kw):
    async with test_session_factory() as s:
        await s.execute(text(stmt) if isinstance(stmt, str) else stmt, kw)
        await s.commit()


async def test_a_snapshot_carries_each_photo_with_its_thumbnail_and_original(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    page = await _walk(client, rt)
    assert [c["item"]["id"] for c in page["changes"]] == [a, b] and page["as_of"] == page["changes"][-1]["rev"]
    async with test_session_factory() as s:
        meme = await s.get(Meme, int(a))
    thumb, original = page["changes"][0]["resources"]
    assert thumb["class"] == "thumbnails" and thumb["path"] == page["changes"][0]["item"]["picture"]
    assert original == {"path": f"api/memes/{a}/file", "sha256": meme.content_hash, "bytes": meme.file_size,
                        "mime": meme.mime_type, "optional": True, "class": "originals", "at": None}
    got = await client.get("/api/memes/" + a + "/thumbnail", headers=rt("ben"))
    import hashlib
    assert hashlib.sha256(got.content).hexdigest() == thumb["sha256"] and len(got.content) == thumb["bytes"]
    # `at` is when it was taken, by the file; the upload is when it arrived.
    await _sql(update(Meme).where(Meme.id == int(a)).values(file_created_at=datetime(2019, 7, 1, 10, 0)))
    since = await _walk(client, rt, since=str(page["as_of"]))
    assert [r["at"] for r in since["changes"][0]["resources"]] == ["2019-07-01T10:00:00Z"] * 2
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert {c["id"]: (c["default"], c["mode_default"]) for c in doc["sync"]["offline"]} == {
        "thumbnails": ({"days": None, "bytes": 300 * 10**6}, "carry"),
        "originals": ({"days": None, "bytes": 5 * 10**9}, "cache")}


async def test_an_edit_takes_the_next_rev_and_answers_it_as_the_etag(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    held = (await _walk(client, rt))["as_of"]
    r = await client.patch(f"/api/hm/items/{a}", json={"favorite": True}, headers=rt("ben"))
    assert r.status_code == 200, r.text
    page = await _walk(client, rt, since=str(held))
    (ch,) = page["changes"]
    assert ch["item"]["favorite"] is True and r.headers["etag"] == f'"{ch["rev"]}"' and ch["rev"] == held + 1
    assert (await _walk(client, rt, since=str(page["as_of"])))["changes"] == []


async def test_a_write_that_changes_nothing_shown_moves_no_rev(client, rt):  # noqa: F811
    a, = await _photos(client, rt, 1)
    held = (await _walk(client, rt))["as_of"]
    await _sql(update(Meme).where(Meme.id == int(a)).values(embedding=b"\x00" * 8, is_favorite=False))
    assert (await _walk(client, rt, since=str(held)))["changes"] == []


async def test_a_hidden_photo_is_revoked_for_a_reader_and_stays_for_an_admin(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    held = (await _walk(client, rt))["as_of"]
    assert (await _walk(client, rt))["scope"] != (await _walk(client, rt, who="boss"))["scope"]
    await _sql(update(Meme).where(Meme.id == int(b)).values(is_hidden=True))
    (gone,) = (await _walk(client, rt, since=str(held)))["changes"]
    assert gone == {"uri": f"hm://{gone['uri'].split('/')[2]}/{feed.kind()}/{b}", "rev": held + 1,
                    "deleted": True, "reason": "revoked"}
    assert [c["item"]["id"] for c in (await _walk(client, rt))["changes"]] == [a]
    assert [c["item"]["id"] for c in (await _walk(client, rt, who="boss"))["changes"]] == [a, b]


async def test_a_delete_is_a_tombstone_and_if_match_answers_412_and_410(client, rt):  # noqa: F811
    # anna uploaded it: only the uploader deletes.
    a, = await _photos(client, rt, 1)
    etag = (await client.patch(f"/api/hm/items/{a}", json={"favorite": True}, headers=rt("anna"))).headers["etag"]
    assert (await client.patch(f"/api/hm/items/{a}", json={"favorite": False}, headers=rt("anna"))).status_code == 200
    stale = await client.patch(f"/api/hm/items/{a}", json={"description": "x"}, headers={**rt("anna"), "If-Match": etag})
    assert stale.status_code == 412 and stale.json()["current"]["favorite"] is False
    assert f'"{stale.json()["rev"]}"' == stale.headers["etag"] != etag
    assert (await client.delete(f"/api/hm/items/{a}", headers={**rt("anna"), "If-Match": etag})).status_code == 412
    for bad in ("*", "3", '"x"'):
        assert (await client.patch(f"/api/hm/items/{a}", json={"favorite": True},
                                   headers={**rt("anna"), "If-Match": bad})).status_code == 400, bad
    held = (await _walk(client, rt, who="anna"))["as_of"]
    r = await client.delete(f"/api/hm/items/{a}", headers={**rt("anna"), "If-Match": stale.headers["etag"]})
    assert r.status_code == 204, r.text
    (gone,) = (await _walk(client, rt, who="anna", since=str(held)))["changes"]
    assert gone["deleted"] is True and "reason" not in gone and r.headers["etag"] == f'"{gone["rev"]}"'
    again = await client.patch(f"/api/hm/items/{a}", json={"favorite": True}, headers={**rt("anna"), "If-Match": etag})
    assert again.status_code == 410 and again.json()["tombstone"] == gone
    assert (await client.patch(f"/api/hm/items/{a}", json={"favorite": True}, headers=rt("anna"))).status_code == 404
    assert (await _walk(client, rt, who="anna"))["changes"] == []


async def test_a_person_renamed_moves_every_photo_they_are_in(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    await _sql("INSERT INTO people (id, name, is_hidden) VALUES (7, 'Ann', 0)")
    await _sql("INSERT INTO meme_person (meme_id, person_id) VALUES (:m, 7)", m=int(a))
    held = (await _walk(client, rt))["as_of"]
    await _sql("UPDATE people SET name = 'Anna' WHERE id = 7")
    assert [c["item"]["id"] for c in (await _walk(client, rt, since=str(held)))["changes"]] == [a]


async def test_photos_made_before_the_log_get_their_first_rows(client, rt):  # noqa: F811
    a, b = await _photos(client, rt, 2)
    await _sql("DELETE FROM sync_log")
    async with test_session_factory() as s:
        assert await create_sync_log(s) == 2
        await s.commit()
        assert await create_sync_log(s) == 0
        uris = list((await s.execute(select(SyncLog.uri).order_by(SyncLog.rev))).scalars())
    assert uris == [f"item/{a}", f"item/{b}"]
