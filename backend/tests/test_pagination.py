"""Paging the timeline by cursor lands on the same list as paging it by offset.

The point of the keyset (hmedia#17) is that it costs the same at page 1,000 as
at page 1. The point of THIS file is that it still returns the right rows -
because the ways a keyset goes wrong are all silent. It repeats the row the
cursor names, or skips it, or loops forever on a tie, and every one of those
looks like a working infinite scroll until somebody counts.

So the assertion is a whole traversal against a whole traversal, not a page
against a page: same ids, same order, nothing twice, nothing missing.
"""
import io

from httpx import AsyncClient
from PIL import Image


def an_image(colour, size=(24, 18)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


async def _upload_many(client, token, n):
    ids = []
    for i in range(n):
        # A distinct colour per image, or deduplication stores one meme and the
        # test pages through a list of 1.
        resp = await client.post(
            "/api/memes/", headers={"Authorization": f"Bearer {token}"},
            files={"file": (f"p{i}.jpg", an_image((i * 7 % 255, 40, 200 - i)), "image/jpeg")})
        assert resp.status_code == 200, resp.text
        ids.append(resp.json()["id"])
    return ids


async def _walk_by_cursor(client, headers, limit):
    seen, cursor, pages = [], None, 0
    while True:
        qs = f"/api/memes/?limit={limit}" + (f"&cursor={cursor}" if cursor else "")
        body = (await client.get(qs, headers=headers)).json()
        seen += [m["id"] for m in body["memes"]]
        cursor = body["next_cursor"]
        pages += 1
        if not cursor:
            return seen, pages
        assert pages < 50, "cursor never terminated"


async def _walk_by_offset(client, headers, limit):
    seen, skip = [], 0
    while True:
        body = (await client.get(f"/api/memes/?limit={limit}&skip={skip}",
                                 headers=headers)).json()
        page = [m["id"] for m in body["memes"]]
        seen += page
        if len(page) < limit:
            return seen
        skip += len(page)


async def test_cursor_and_offset_traversals_agree(client: AsyncClient, auth_token: str):
    await _upload_many(client, auth_token, 11)
    h = {"Authorization": f"Bearer {auth_token}"}

    by_cursor, pages = await _walk_by_cursor(client, h, limit=4)
    by_offset = await _walk_by_offset(client, h, limit=4)

    assert by_cursor == by_offset
    assert len(by_cursor) == 11
    assert len(set(by_cursor)) == 11, "a row was returned on two pages"
    assert pages >= 3


async def test_the_row_a_cursor_names_is_not_returned_again(
    client: AsyncClient, auth_token: str
):
    """The failure the timestamp keyset would have had, asserted directly.

    `(uploaded_at, id) < (:ts, :id)` is true for the cursor row itself here,
    because SQLite stores `func.now()` without fractional seconds and
    SQLAlchemy binds a datetime back with them - the larger string. Every page
    would then begin with the last row of the previous one.
    """
    await _upload_many(client, auth_token, 6)
    h = {"Authorization": f"Bearer {auth_token}"}

    first = (await client.get("/api/memes/?limit=3", headers=h)).json()
    second = (await client.get(f"/api/memes/?limit=3&cursor={first['next_cursor']}",
                               headers=h)).json()

    a = [m["id"] for m in first["memes"]]
    b = [m["id"] for m in second["memes"]]
    assert set(a).isdisjoint(b), f"page 2 repeated {set(a) & set(b)}"


async def test_ties_in_uploaded_at_do_not_lose_a_row(client: AsyncClient, auth_token: str):
    """Everything uploaded in one second shares a timestamp.

    Live data: 252 tied timestamps in 705 rows, because SQLite's CURRENT_TIMESTAMP
    has one-second resolution and a batch import runs faster than that. Without
    the id as the last term of the ORDER BY, two queries may order a tie either
    way and a row lands on two pages or on none.
    """
    ids = await _upload_many(client, auth_token, 9)
    h = {"Authorization": f"Bearer {auth_token}"}
    seen, _ = await _walk_by_cursor(client, h, limit=2)
    assert sorted(seen) == sorted(ids)


async def test_last_page_reports_no_cursor(client: AsyncClient, auth_token: str):
    await _upload_many(client, auth_token, 3)
    h = {"Authorization": f"Bearer {auth_token}"}
    body = (await client.get("/api/memes/?limit=10", headers=h)).json()
    assert len(body["memes"]) == 3
    assert body["next_cursor"] is None


async def test_a_full_last_page_ends_on_the_next_request(
    client: AsyncClient, auth_token: str
):
    """A page that is exactly `limit` long might be the last one.

    The server cannot tell without reading a row it was not asked for, so it
    offers a cursor and the next request comes back empty. That is the contract
    the client's `hasMore` depends on.
    """
    await _upload_many(client, auth_token, 4)
    h = {"Authorization": f"Bearer {auth_token}"}
    body = (await client.get("/api/memes/?limit=4", headers=h)).json()
    assert len(body["memes"]) == 4 and body["next_cursor"]
    tail = (await client.get(f"/api/memes/?limit=4&cursor={body['next_cursor']}",
                             headers=h)).json()
    assert tail["memes"] == [] and tail["next_cursor"] is None


async def test_a_garbled_cursor_is_a_400_not_page_one(client: AsyncClient, auth_token: str):
    """Silently restarting from the top is an infinite scroll that never ends."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await _upload_many(client, auth_token, 2)
    for bad in ("nonsense", "!!!!", "dj0y", ""):
        resp = await client.get(f"/api/memes/?cursor={bad}", headers=h)
        assert resp.status_code == 400, f"{bad!r} answered {resp.status_code}"


async def test_cursor_is_refused_for_the_exif_sort(client: AsyncClient, auth_token: str):
    """`file_created_at` is nullable and unrelated to insertion order.

    Answering with a cursor that silently means something else is worse than
    saying no: the caller would page through a list with holes in it.
    """
    await _upload_many(client, auth_token, 2)
    h = {"Authorization": f"Bearer {auth_token}"}
    body = (await client.get("/api/memes/?sort_by=file_created_at&limit=1",
                             headers=h)).json()
    assert body["next_cursor"] is None
    resp = await client.get("/api/memes/?sort_by=file_created_at&cursor=djE6MQ", headers=h)
    assert resp.status_code == 400


async def test_ascending_order_walks_the_other_way(client: AsyncClient, auth_token: str):
    ids = await _upload_many(client, auth_token, 5)
    h = {"Authorization": f"Bearer {auth_token}"}
    seen, cursor = [], None
    for _ in range(5):
        qs = "/api/memes/?limit=2&order=asc" + (f"&cursor={cursor}" if cursor else "")
        body = (await client.get(qs, headers=h)).json()
        seen += [m["id"] for m in body["memes"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert seen == sorted(ids)
