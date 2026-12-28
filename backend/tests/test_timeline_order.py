"""The timeline in the order the pictures are FROM, in both directions (6.42.0).

Reported from the live hmfoto, 2026-11-14: a phone upload of an old camera roll
listed by when it arrived, newest upload first, and the web had no way to turn
it round. Two surfaces answer it and they must agree: the web's
`/api/memes/?sort_by=taken` and the native `/api/hm/items` (contract 1.46,
`list.order`). Both page by a KEYSET on (TAKEN, id), and what goes wrong in one
is silent - a row repeated or skipped at a page boundary, and the boundary that
breaks is the one where several rows share a TAKEN.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import rt  # noqa: F401


_n = iter(range(1, 100_000))


async def _rows():
    """Rows straight into the table: a spread of capture dates with a TIE of
    three at one instant, two undated items that fall back to their upload
    date, and one with the server's own `uploaded_at` (stored WITHOUT the
    fractional part SQLAlchemy writes - the very mismatch the keyset avoids)."""
    spec = [
        ("a", datetime(2015, 1, 1, 10, 0, 0), datetime(2026, 11, 1)),
        ("b", datetime(2020, 5, 5, 12, 0, 0), datetime(2026, 11, 1)),
        ("c", datetime(2020, 5, 5, 12, 0, 0), datetime(2026, 11, 1)),
        ("d", datetime(2020, 5, 5, 12, 0, 0), datetime(2026, 11, 1)),
        ("e", None, datetime(2018, 3, 3, 9, 0, 0)),
        ("f", None, datetime(2024, 4, 4, 9, 0, 0)),
        ("g", datetime(2024, 4, 4, 9, 0, 0), datetime(2026, 11, 2)),   # ties f's fallback
        ("h", None, None),                                             # server default: now
    ]
    out = []
    async with test_session_factory() as s:
        for tag, taken, up in spec:
            k = next(_n)
            m = Meme(filename=f"{tag}{k}.png", original_filename=f"{tag}.png", file_size=1,
                     mime_type="image/png", content_hash=f"{k:064x}", uploader_id=1,
                     file_created_at=taken)
            if up is not None:
                m.uploaded_at = up
            s.add(m)
            await s.flush()
            out.append((m.id, taken or up or datetime(2999, 1, 1)))
        await s.commit()
    return out


def _expected(rows, newest_first):
    return [i for i, _ in sorted(rows, key=lambda r: (r[1], r[0]), reverse=newest_first)]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _walk_web(client, token, order, limit=2, **extra):
    seen, cursor, pages = [], None, 0
    while True:
        params = {"sort_by": "taken", "order": order, "limit": limit, **extra}
        if cursor:
            params["cursor"] = cursor
        body = (await client.get("/api/memes/", params=params, headers=auth(token))).json()
        seen += [m["id"] for m in body["memes"]]
        cursor = body["next_cursor"]
        pages += 1
        if not cursor:
            return seen
        assert pages < 30, "cursor never terminated"


@pytest.mark.parametrize("order", ["desc", "asc"])
async def test_taken_pages_by_keyset_across_ties_and_undated_rows(client, auth_token, order):
    rows = await _rows()
    seen = await _walk_web(client, auth_token, order, limit=2)
    # Whole traversal against whole traversal: nothing twice, nothing missing,
    # and the three-way tie falls on a page boundary at limit 2.
    assert seen == _expected(rows, order == "desc")
    assert await _walk_web(client, auth_token, order, limit=3) == seen
    assert await _walk_web(client, auth_token, order, limit=100) == seen


async def test_taken_keeps_offset_for_callers_that_send_skip(client, auth_token):
    rows = await _rows()
    body = (await client.get("/api/memes/", params={"sort_by": "taken", "limit": 3, "skip": 2},
                             headers=auth(auth_token))).json()
    assert [m["id"] for m in body["memes"]] == _expected(rows, True)[2:5]
    assert body["next_cursor"]            # and it hands over a cursor to carry on with


async def test_the_taken_window_composes_with_the_cursor(client, auth_token):
    rows = await _rows()
    want = [i for i, t in sorted(rows, key=lambda r: (r[1], r[0]), reverse=True)
            if 2018 <= t.year <= 2024]
    seen = await _walk_web(client, auth_token, "desc", limit=2, since="2018", until="2024")
    assert seen == want


async def test_a_cursor_is_only_for_its_own_sort(client, auth_token):
    await _rows()
    h = auth(auth_token)
    first = (await client.get("/api/memes/", params={"sort_by": "taken", "limit": 2}, headers=h)).json()
    idc = (await client.get("/api/memes/", params={"limit": 2}, headers=h)).json()["next_cursor"]
    assert (await client.get("/api/memes/", params={"sort_by": "taken", "cursor": idc}, headers=h)).status_code == 400
    assert (await client.get("/api/memes/", params={"cursor": first["next_cursor"]}, headers=h)).status_code == 400
    assert (await client.get("/api/memes/", params={"sort_by": "taken", "cursor": "garbage"}, headers=h)).status_code == 400
    assert (await client.get("/api/memes/", params={"sort_by": "file_created_at", "cursor": first["next_cursor"]},
                             headers=h)).status_code == 400


# ------------------------------------------------------ native list.order

async def _walk_native(client, rt, order=None, limit=2, **extra):
    seen, after, pages = [], None, 0
    while True:
        params = {"limit": str(limit), **extra}
        if order:
            params["order"] = order
        if after:
            params["after"] = after
        body = (await client.get("/api/hm/items", params=params, headers=rt("ben"))).json()
        seen += [int(i["id"]) for i in body["items"]]
        after = body["next"]
        pages += 1
        if not after:
            return seen
        assert pages < 30


async def test_the_native_list_is_newest_first_by_default_and_oldest_on_request(client, rt):  # noqa: F811
    rows = await _rows()
    assert await _walk_native(client, rt) == _expected(rows, True)
    assert await _walk_native(client, rt, "newest") == _expected(rows, True)
    assert await _walk_native(client, rt, "oldest") == _expected(rows, False)
    assert await _walk_native(client, rt, "oldest", limit=3) == _expected(rows, False)


async def test_a_next_from_one_order_is_400_in_the_other(client, rt):  # noqa: F811
    await _rows()
    h = rt("ben")
    newest = (await client.get("/api/hm/items", params={"limit": "2"}, headers=h)).json()["next"]
    oldest = (await client.get("/api/hm/items", params={"limit": "2", "order": "oldest"}, headers=h)).json()["next"]
    assert newest and oldest and newest != oldest
    assert (await client.get("/api/hm/items", params={"order": "oldest", "after": newest}, headers=h)).status_code == 400
    assert (await client.get("/api/hm/items", params={"after": oldest}, headers=h)).status_code == 400
    assert (await client.get("/api/hm/items", params={"order": "newest", "after": oldest}, headers=h)).status_code == 400
    # A bare id (the old cursor) and noise are refused, with the contract's error key.
    bad = await client.get("/api/hm/items", params={"after": "3"}, headers=h)
    assert bad.status_code == 400 and bad.json()["error"] == "malformed after"


async def test_an_unknown_order_is_400(client, rt):  # noqa: F811
    await _rows()
    for bad in ("sideways", "asc", "NEWEST", ""):
        r = await client.get("/api/hm/items", params={"order": bad}, headers=rt("ben"))
        assert r.status_code == 400, bad
        assert r.json()["error"].startswith("order:")
    assert (await client.get("/api/hm/items", params={"order": "random"}, headers=rt("ben"))).status_code == 200


async def test_until_keeps_its_newest_first_window_whatever_order_says(client, rt):  # noqa: F811
    rows = await _rows()
    want = [i for i, t in sorted(rows, key=lambda r: (r[1], r[0]), reverse=True)
            if (t.year, t.month) <= (2024, 4) and t.year > 2000]
    for order in (None, "oldest"):
        assert await _walk_native(client, rt, order, until="2024-04") == want, order


async def test_the_native_filters_and_search_still_combine_with_order(client, rt):  # noqa: F811
    rows = await _rows()
    async with test_session_factory() as s:
        firsts = (await s.execute(select(Meme.id).where(Meme.original_filename.in_(["a.png", "c.png", "e.png"])))).scalars().all()
        await s.execute(Meme.__table__.update().where(Meme.id.in_(firsts)).values(is_favorite=True))
        await s.commit()
    want = [i for i in _expected(rows, False) if i in set(firsts)]
    assert await _walk_native(client, rt, "oldest", favorite="true") == want
    assert await _walk_native(client, rt, None, favorite="true") == want[::-1]
    # A search is ranked unless a direction is asked for; then it is by date.
    found = await _walk_native(client, rt, "oldest", q="png")
    assert found == _expected(rows, False)[:len(found)] and len(found) >= 1


async def test_the_entity_declares_list_order():
    from app.api import views
    assert views.document()["entities"][0]["list"]["order"] is True
