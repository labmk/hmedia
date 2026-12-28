"""What a thing IS, as opposed to what is written on it (4.8.0).

Asked for as *"bring description into meme and make bot accept telegram
text"*, pointing at one upload: a video went into the channel and a text
message arrived ten seconds later, and the log shows it suppressed and gone.

`Meme.ocr_text`'s own comment argues against a second box, and it is still
right about what it was arguing against - two boxes for the same question.
This is a different question, and the proof is what happened to the other
three profiles: a photo has no words on it, so the box had to be
relabelled "Description" to mean anything, and one field meaning two things on
different deployments is how a search stops being able to tell them apart.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select, text

from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory

_n = iter(range(1, 10_000))


def jpeg():
    tint = next(_n)
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), ((tint * 37) % 256, 90, (tint * 13) % 256)).save(
        buf, "JPEG")
    buf.seek(0)
    return buf


async def upload(client, token):
    return await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"d{next(_n)}.jpg", jpeg(), "image/jpeg")})


async def test_a_description_is_written_read_back_and_cleared(
        client: AsyncClient, auth_token: str):
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token)).json()["id"]

    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["description"] is None

    r = await client.patch(f"/api/memes/{mid}", headers=h,
                           json={"description": "  grandmother's kitchen  "})
    assert r.status_code == 200, r.text
    assert r.json()["description"] == "grandmother's kitchen"

    # EMPTY CLEARS, absent leaves alone - the same rule as `ocr_text`, and the
    # difference is what makes a sparse PATCH safe from a form that only knows
    # about half the record.
    await client.patch(f"/api/memes/{mid}", headers=h, json={"is_favorite": True})
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["description"] \
        == "grandmother's kitchen"
    await client.patch(f"/api/memes/{mid}", headers=h, json={"description": ""})
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["description"] is None


async def test_the_description_does_not_touch_the_ocr_text(
        client: AsyncClient, auth_token: str):
    """Two questions, two columns. Writing one must not disturb the other -
    which is the whole reason this is a second field rather than a relabelling
    of the first."""
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token)).json()["id"]
    await client.patch(f"/api/memes/{mid}", headers=h,
                       json={"ocr_text": "WHEN YOU SEE IT"})
    await client.patch(f"/api/memes/{mid}", headers=h,
                       json={"description": "the cat one"})
    body = (await client.get(f"/api/memes/{mid}", headers=h)).json()
    assert body["ocr_text"] == "WHEN YOU SEE IT"
    assert body["description"] == "the cat one"


async def test_a_description_is_searchable(client: AsyncClient, auth_token: str):
    """Somebody typing "birthday" neither knows nor cares which of the two
    columns holds it, so both are indexed."""
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token)).json()["id"]
    await client.patch(f"/api/memes/{mid}", headers=h,
                       json={"description": "zzqqxx unmistakable word"})
    got = await client.get("/api/search/?q=zzqqxx", headers=h)
    assert got.status_code == 200, got.text
    # THE ROUTE ANSWERS A LIST, not an envelope - checked rather than assumed,
    # because the first version of this test called `.get()` on it and the
    # AttributeError read as a missing key rather than the wrong shape.
    body = got.json()
    items = body if isinstance(body, list) else (
        body.get("results") or body.get("memes") or [])
    assert mid in [m["id"] for m in items], got.text


async def test_a_profile_without_ocr_reports_so(client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    assert (await client.get("/api/version")).json()["runs_ocr"] is False
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get("/api/version")).json()["runs_ocr"] is True


# ------------------------------------------------------- from Telegram

async def test_a_caption_becomes_the_description(client: AsyncClient,
                                                 auth_token: str):
    """`_store_upload` is the one definition of what storing an item does, so
    the caption goes in through it rather than by a second write afterwards."""
    from app.api.memes import _store_upload
    from fastapi import UploadFile

    async with test_session_factory() as db:
        up = UploadFile(filename=f"cap{next(_n)}.jpg", file=jpeg())
        stored = await _store_upload(up, 1, db,
                                     source="telegram",
                                     description="posted with a line under it")
        await db.commit()
        meme = (await db.execute(
            select(Meme).where(Meme.id == stored["id"]))).scalar_one()
        assert meme.description == "posted with a line under it"
        # AND NOT into the OCR column, which is tesseract's.
        assert meme.ocr_text != "posted with a line under it"


async def test_search_answers_newest_first(client: AsyncClient, auth_token: str):
    """hmtree#94 (about this app's search): results by time, newest first, by
    the date the timeline shows. It was bm25 rank, so the item that said the
    word most often came first, whatever its year."""
    h = {"Authorization": f"Bearer {auth_token}"}
    ids = {}
    # the OLDEST says the word most often: under bm25 it would come first
    for year, words in ((2019, "vvkkww " * 6), (2024, "vvkkww"), (2021, "vvkkww vvkkww")):
        r = await client.post(
            "/api/memes/", headers=h, data={"year": str(year), "month": "6", "day": "1"},
            files={"file": (f"t{next(_n)}.jpg", jpeg(), "image/jpeg")})
        assert r.status_code in (200, 201), r.text
        ids[year] = r.json()["id"]
        await client.patch(f"/api/memes/{ids[year]}", headers=h, json={"description": words})
    body = (await client.get("/api/search/?q=vvkkww", headers=h)).json()
    got = [m["id"] for m in body if m["id"] in ids.values()]
    assert got == [ids[2024], ids[2021], ids[2019]], body
