"""Deleting the selection from the timeline (5.1.0).

Asked for as: delete in addition to modify, by multiple choice at the
timeline. `app/api/bulk.py`'s own docstring used to refuse this, and the
sentence it refused it with is still the danger — *putting it behind the same
button as "set the year" is how somebody deletes an archive meaning to tidy
it* — so what these tests are really about is the three things that make it
not that button:

  - `may_delete` is checked PER ITEM, so a bulk verb cannot become the way
    round a permission the single delete enforces;
  - the confirmed COUNT is checked on the server, so a selection that moved
    between the confirmation and the press is refused rather than half
    deleted;
  - what is refused is reported, because deleting eleven of fourteen and
    answering 200 is indistinguishable from deleting fourteen.
"""
import io
import os

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import renditions, storage
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory

_n = iter(range(1, 10_000))


@pytest.fixture(autouse=True)
def bulk_profile(monkeypatch):
    """SELECT MODE ONLY EXISTS WHERE THE `bulk` MODULE DOES, which is the
    photos profile - `paintings` had it taken off on the operator's call
    in 2026-09-07. So these tests run as that deployment, and the first run
    without this fixture answered 404 for every one of them: the module gate
    is a ROUTER dependency and fires before the body is even validated, which
    is the 4.5.0 lesson working."""
    monkeypatch.setattr(settings, "PROFILE", "photos")


def jpeg(px=64, noise=False):
    import random
    tint = next(_n)
    im = Image.new("RGB", (px, px), ((tint * 37) % 256, 80, (tint * 7) % 256))
    if noise:
        # Random 4 px blocks, made at a quarter of the size and scaled up: the
        # per-pixel Python loop this replaced took 2.5 s a call at 2400 px and
        # was the slowest thing in the suite (2026-11-14).
        import random
        side = -(-px // 4)
        raw = random.Random(px + tint).randbytes(side * side * 3)
        im = Image.frombytes("RGB", (side, side), raw).resize((px, px), Image.NEAREST)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    buf.seek(0)
    return buf


async def upload(client, token, **kw):
    return await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"b{next(_n)}.jpg", jpeg(**kw), "image/jpeg")})


async def test_the_selection_is_deleted_and_the_count_reported(
        client: AsyncClient, auth_token: str):
    h = {"Authorization": f"Bearer {auth_token}"}
    ids = [(await upload(client, auth_token)).json()["id"] for _ in range(3)]

    r = await client.post("/api/bulk/delete", headers=h,
                          json={"ids": ids, "confirm_count": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] == 3 and body["refused"] == 0

    async with test_session_factory() as s:
        left = (await s.execute(select(Meme).where(Meme.id.in_(ids)))).scalars().all()
    assert not left


async def test_a_selection_that_moved_is_REFUSED_not_half_deleted(
        client: AsyncClient, auth_token: str):
    """The count the person was shown goes back to the server. If the
    selection changed underneath them - a page finished loading, another tab
    moved something - this must refuse rather than delete a different set than
    the one that was confirmed."""
    h = {"Authorization": f"Bearer {auth_token}"}
    ids = [(await upload(client, auth_token)).json()["id"] for _ in range(2)]

    r = await client.post("/api/bulk/delete", headers=h,
                          json={"ids": ids, "confirm_count": 5})
    # 409: the request is well formed and what is wrong is that the world moved.
    assert r.status_code == 409, r.text
    async with test_session_factory() as s:
        left = (await s.execute(select(Meme).where(Meme.id.in_(ids)))).scalars().all()
    assert len(left) == 2, "a refused bulk delete deleted something anyway"


async def test_somebody_elses_upload_is_left_and_counted(
        client: AsyncClient, auth_token: str, admin_token: str):
    """`may_delete` PER ITEM. An admin may delete anything and anybody else
    only their own uploads - enforced on every row rather than by a role check
    at the door, or this route is the way round the single delete's rule."""
    mine = (await upload(client, auth_token)).json()["id"]
    theirs = (await upload(client, admin_token)).json()["id"]

    r = await client.post("/api/bulk/delete",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          json={"ids": [mine, theirs], "confirm_count": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] == 1 and body["refused"] == 1

    async with test_session_factory() as s:
        left = {m.id for m in (await s.execute(
            select(Meme).where(Meme.id.in_([mine, theirs])))).scalars().all()}
    assert left == {theirs}, "the other person's upload was deleted"


async def test_an_admin_may_delete_anybodys(client: AsyncClient,
                                            auth_token: str, admin_token: str):
    theirs = (await upload(client, auth_token)).json()["id"]
    r = await client.post("/api/bulk/delete",
                          headers={"Authorization": f"Bearer {admin_token}"},
                          json={"ids": [theirs], "confirm_count": 1})
    assert r.json()["deleted"] == 1


async def test_a_stranger_is_refused(client: AsyncClient, auth_token: str):
    mid = (await upload(client, auth_token)).json()["id"]
    client.cookies.clear()
    r = await client.post("/api/bulk/delete",
                          json={"ids": [mid], "confirm_count": 1})
    assert r.status_code in (401, 403)


async def test_an_empty_selection_is_refused_by_the_schema(
        client: AsyncClient, auth_token: str):
    """A delete of nothing is a request nobody meant to send."""
    r = await client.post("/api/bulk/delete",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          json={"ids": [], "confirm_count": 1})
    assert r.status_code == 422


# ------------------------------------------------- what a delete takes with it

async def test_deleting_removes_the_SCALED_COPIES_too(
        client: AsyncClient, auth_token: str):
    """THE BUG THIS FOUND, and it was mine: 4.7.0 added a third tree of
    derived files and the two delete paths each carried their own list of
    directories, so every deleted picture left its renditions on disk -
    invisible, for ever, two files per item.

    One definition now (`memes.remove_files`), used by both.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token, px=2400, noise=True)).json()["id"]
    from app import readlater
    await readlater.run_once(test_session_factory)      # makes the copies

    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
        if meme.file_size <= renditions.FLOOR_BYTES:
            pytest.skip("the fixture compressed below the floor - no renditions")
        paths = [renditions.path_for(meme, size) for size in renditions.SIZES]
        original = storage.meme_file(meme, settings.UPLOAD_DIR)
        thumb = storage.meme_file(meme, settings.THUMBNAIL_DIR)

    assert all(os.path.exists(p) for p in paths), "nothing to delete"

    r = await client.post("/api/bulk/delete", headers=h,
                          json={"ids": [mid], "confirm_count": 1})
    assert r.json()["deleted"] == 1
    leftover = [p for p in paths if os.path.exists(p)]
    assert not leftover, f"scaled copies left behind: {leftover}"
    assert not os.path.exists(original)
    assert not os.path.exists(thumb)


async def test_the_single_delete_removes_them_as_well(
        client: AsyncClient, auth_token: str):
    """Both paths, because the fix is one shared function and a test of one
    caller proves nothing about the other - which is exactly how the two
    copies drifted in the first place."""
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token, px=2400, noise=True)).json()["id"]
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
        if meme.file_size <= renditions.FLOOR_BYTES:
            pytest.skip("the fixture compressed below the floor - no renditions")
        paths = [renditions.path_for(meme, size) for size in renditions.SIZES]

    assert (await client.delete(f"/api/memes/{mid}", headers=h)).status_code == 200
    leftover = [p for p in paths if os.path.exists(p)]
    assert not leftover, f"scaled copies left behind: {leftover}"
