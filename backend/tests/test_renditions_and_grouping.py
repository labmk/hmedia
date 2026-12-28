"""Scaled copies, and dividing the timeline into days and months (4.7.0).

Both reported together and they are not the same fault:

  - *"no thumbnails, full size photos are provided straight in the timeline
    and random view"* and *"CPU spikes in the browser and extremely slow"* -
    the timeline drew every card from the ORIGINAL, which on hmfoto averages
    4.5 MB and reaches 18.
  - *"introduce a day and a month view ... and a switch in administration"*.
"""
import io
import json

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import grouping, renditions
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory

_n = iter(range(1, 10_000))


def jpeg(px=64, noise=False):
    """A JPEG of a given size, and EVERY CALL IS A DIFFERENT PICTURE.

    `noise` because a flat image compresses to nothing - a 5000px gradient is
    200 KB and would sit under the size floor, proving the opposite of what
    the test says.

    The per-call tint is the other half, and it cost a run to find: three
    identical 64px black squares are three identical BYTE STREAMS, so the
    archive deduplicates them on content hash and a test that uploaded three
    pictures had one. The histogram was right and the fixture was wrong.
    """
    import random
    tint = next(_n)
    im = Image.new("RGB", (px, px), ((tint * 37) % 256, (tint * 11) % 256, 30))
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


async def upload(client, token, buf, name=None):
    return await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (name or f"r{next(_n)}.jpg", buf, "image/jpeg")})


# ------------------------------------------------------------- renditions

def test_a_small_original_is_its_own_rendition():
    """The floor is what keeps this from costing a meme archive gigabytes of
    copies of pictures that were already 200 KB."""
    class Small:
        filename, content_hash, file_size, mime_type = "a.jpg", "h" * 64, 1000, "image/jpeg"
    assert renditions.wanted(Small(), "card") is False
    assert renditions.ensure(Small(), "card") is None


def test_a_video_never_gets_one():
    """What a card shows for a clip is its poster, which is the thumbnail.
    Scaling a video is a transcode - a different feature with a different
    cost."""
    class Clip:
        filename, content_hash = "a.mp4", "h" * 64
        file_size, mime_type = 50_000_000, "video/mp4"
    assert renditions.wanted(Clip(), "display") is False


async def test_a_big_picture_gets_both_sizes_after_upload(
        client: AsyncClient, auth_token: str):
    """Made right after the answer (app/readlater.py), so the first scroll past a
    fresh upload is as cheap as every later one."""
    r = await upload(client, auth_token, jpeg(2400, noise=True))
    assert r.status_code in (200, 201), r.text
    mid = r.json()["id"]
    from app import readlater
    await readlater.run_once(test_session_factory)
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    if meme.file_size <= renditions.FLOOR_BYTES:
        pytest.skip("the fixture compressed below the floor - nothing to test")
    assert renditions.missing_for(meme) == []


async def test_the_view_route_serves_a_smaller_file_than_the_original(
        client: AsyncClient, auth_token: str):
    """The whole point, measured rather than asserted structurally."""
    h = {"Authorization": f"Bearer {auth_token}"}
    r = await upload(client, auth_token, jpeg(2400, noise=True))
    mid = r.json()["id"]
    original = await client.get(f"/api/memes/{mid}/file", headers=h)
    card = await client.get(f"/api/memes/{mid}/view?size=card", headers=h)
    display = await client.get(f"/api/memes/{mid}/view?size=display", headers=h)
    assert original.status_code == card.status_code == display.status_code == 200
    if len(original.content) <= renditions.FLOOR_BYTES:
        pytest.skip("the fixture compressed below the floor - nothing to test")
    assert len(card.content) < len(display.content) < len(original.content)
    assert card.headers["content-type"] == "image/jpeg"


async def test_an_unknown_size_serves_the_original_rather_than_failing(
        client: AsyncClient, auth_token: str):
    """A picture that is present must never answer "not found" because a
    derived copy is missing or because a client asked for a size this build
    does not have. That is what lets the client ask unconditionally and carry
    no `onerror` fallback - which is how an app fetches every picture twice."""
    h = {"Authorization": f"Bearer {auth_token}"}
    r = await upload(client, auth_token, jpeg(2400, noise=True))
    mid = r.json()["id"]
    got = await client.get(f"/api/memes/{mid}/view?size=enormous", headers=h)
    assert got.status_code == 200
    original = await client.get(f"/api/memes/{mid}/file", headers=h)
    assert len(got.content) == len(original.content)


async def test_a_small_picture_is_served_whole_by_the_view_route(
        client: AsyncClient, auth_token: str):
    h = {"Authorization": f"Bearer {auth_token}"}
    r = await upload(client, auth_token, jpeg(64))
    mid = r.json()["id"]
    got = await client.get(f"/api/memes/{mid}/view?size=card", headers=h)
    original = await client.get(f"/api/memes/{mid}/file", headers=h)
    assert got.status_code == 200
    assert len(got.content) == len(original.content)


async def test_the_view_route_refuses_a_stranger(client: AsyncClient,
                                                 auth_token: str):
    """It serves the same pictures `/file` does, so it takes the same reader."""
    r = await upload(client, auth_token, jpeg(64))
    mid = r.json()["id"]
    client.cookies.clear()
    got = await client.get(f"/api/memes/{mid}/view?size=card")
    assert got.status_code in (401, 403)


# --------------------------------------------------------------- grouping

def test_an_unknown_grouping_is_the_default_and_never_an_error():
    """This is read on the first paint of every screen. A 500 here would be an
    app that will not start because somebody typed into a settings table."""
    assert grouping.clean("weekly") == grouping.DEFAULT
    assert grouping.clean(None) == grouping.DEFAULT
    assert grouping.clean("  MONTH ") == "month"
    for choice in grouping.CHOICES:
        assert grouping.clean(choice) == choice


async def test_the_deployment_reports_its_grouping_unauthenticated(
        client: AsyncClient):
    """The client has to know before it can draw the timeline, and it draws
    the timeline before anybody has done anything else."""
    body = (await client.get("/api/version")).json()
    assert body["grouping"] in grouping.CHOICES


async def test_the_grouping_is_the_value_hmc_holds(client: AsyncClient):
    """7.11.0: a household setting is declared and set in HMC, not in the app's own
    Administration page, so `/api/version` follows the pulled copy and the old routes are gone."""
    from app import runtime, settings_schema

    declared = {s["key"]: s for s in settings_schema.settings_list()}["grouping"]
    assert declared["type"] == "enum" and declared["choices"] == list(grouping.CHOICES)
    assert declared["default"] == grouping.DEFAULT and declared["layer"] == "instance"

    saved = runtime.STATE
    try:
        runtime.use({"grouping": "month"})
        assert (await client.get("/api/version")).json()["grouping"] == "month"
        runtime.use({"grouping": "fortnight"})   # not a choice: the default, never an error
        assert (await client.get("/api/version")).json()["grouping"] == grouping.DEFAULT
    finally:
        runtime.STATE = saved

    assert (await client.put("/api/admin/grouping", json={"grouping": "day"})).status_code in (401, 403, 404, 405)


# -------------------------------------------------------------- histogram

async def test_the_histogram_counts_what_the_timeline_shows(
        client: AsyncClient, auth_token: str):
    """Both features read it and they need the same numbers - the headings
    want a count and the scrubber wants to lay its labels out in proportion to
    where the archive actually is."""
    h = {"Authorization": f"Bearer {auth_token}"}
    for _ in range(3):
        await upload(client, auth_token, jpeg(64))
    got = await client.get("/api/memes/histogram?by=month", headers=h)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["by"] == "month"
    assert body["total"] >= 3
    assert body["buckets"], "an archive with rows has periods"
    # Built from the data: every bucket has something in it, so a reader who
    # drags onto one cannot land on an empty screen.
    assert all(b["count"] > 0 for b in body["buckets"])
    # Newest first, like the timeline itself.
    keys = [b["key"] for b in body["buckets"]]
    assert keys == sorted(keys, reverse=True)
    # A month key is a month.
    assert all(len(k) == 7 and k[4] == "-" for k in keys)

    day = (await client.get("/api/memes/histogram?by=day", headers=h)).json()
    assert all(len(b["key"]) == 10 for b in day["buckets"])
    assert day["total"] == body["total"]


async def test_the_histogram_refuses_a_period_it_does_not_have(
        client: AsyncClient, auth_token: str):
    got = await client.get("/api/memes/histogram?by=fortnight",
                           headers={"Authorization": f"Bearer {auth_token}"})
    assert got.status_code == 422


# ------------------------------------------------------------ the window

async def test_the_timeline_can_be_windowed_to_one_month(
        client: AsyncClient, auth_token: str):
    """What the scrubber does: it does not scroll a list it has not loaded, it
    restarts the list at a month."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await upload(client, auth_token, jpeg(64))
    hist = (await client.get("/api/memes/histogram?by=month", headers=h)).json()
    month = hist["buckets"][0]["key"]

    got = await client.get(
        f"/api/memes/?sort_by=taken&limit=50&until={month}", headers=h)
    assert got.status_code == 200, got.text
    memes = got.json()["memes"]
    assert memes, "the window the histogram just named has to contain something"
    # INCLUSIVE of the whole named month: a bound of the string itself would
    # cut the month off at its first instant and return nothing.
    for m in memes:
        taken = m["file_created_at"] or m["uploaded_at"]
        assert taken <= month + "~"


async def test_sorting_by_taken_never_sorts_on_a_null(
        client: AsyncClient, auth_token: str):
    """`file_created_at` is nullable and `taken` is not - which is the property
    grouping needs. A list ordered by one date and grouped by another repeats
    the same day every few cards."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await upload(client, auth_token, jpeg(64))
    got = await client.get("/api/memes/?sort_by=taken&limit=50", headers=h)
    assert got.status_code == 200
    for m in got.json()["memes"]:
        assert (m["file_created_at"] or m["uploaded_at"])
