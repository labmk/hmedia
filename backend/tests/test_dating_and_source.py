"""When a meme is from, and where it came from.

Two fields that are easy to get almost right. The dating rule is a **prefix**
rule — you may say as much as you know and no more — and the failure it exists
to prevent is a month without a year being helpfully completed with the current
one, which files a batch under whenever the import happened to run.

`source` is the other: it is recorded, never inferred. The bulk import and the
manual uploads were made by the same account here, and the dedupe pass keeps
the copy that arrived FIRST — so a backfill would have labelled a mixture
confidently and wrongly.
"""
import io
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.api.memes import UploadRejected, partial_date
from app.models import Meme
from tests.conftest import test_session_factory


def an_image(colour, size=(30, 20)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG")
    return buf.getvalue()


async def _upload(client, token, name, colour, **form):
    return await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (name, io.BytesIO(an_image(colour)), "image/jpeg")},
        data={k: str(v) for k, v in form.items()})


# ------------------------------------------------------------- partial dates

def test_a_prefix_is_a_date():
    assert partial_date(2025, None, None) == datetime(2025, 1, 1, tzinfo=timezone.utc)
    assert partial_date(2025, 6, None) == datetime(2025, 6, 1, tzinfo=timezone.utc)
    assert partial_date(2025, 6, 14) == datetime(2025, 6, 14, tzinfo=timezone.utc)
    assert partial_date(None, None, None) is None


def test_a_fragment_is_not_a_date():
    """The whole point. Completing these with the current year would file the
    batch under whenever the upload happened."""
    for y, m, d in ((None, 6, None), (None, None, 14), (None, 6, 14)):
        with pytest.raises(UploadRejected):
            partial_date(y, m, d)


def test_a_day_needs_a_month():
    with pytest.raises(UploadRejected):
        partial_date(2025, None, 14)


def test_the_calendar_still_applies():
    with pytest.raises(UploadRejected):
        partial_date(2025, 2, 31)


# --------------------------------------------------------------- the routes

async def test_a_picked_year_dates_a_meme_with_no_exif(client: AsyncClient, auth_token: str):
    """A generated JPEG carries no capture date, which is also true of every
    screenshot and every meme Telegram has re-encoded."""
    r = await _upload(client, auth_token, "y.jpg", (12, 34, 56), year=2019)
    assert r.status_code == 200, r.text
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme))).scalar_one()
    assert m.file_created_at.year == 2019
    assert m.file_created_at.month == 1 and m.file_created_at.day == 1


async def test_year_and_month_default_to_the_first(client: AsyncClient, auth_token: str):
    await _upload(client, auth_token, "ym.jpg", (12, 34, 57), year=2019, month=7)
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme))).scalar_one()
    assert (m.file_created_at.year, m.file_created_at.month, m.file_created_at.day) \
        == (2019, 7, 1)


async def test_a_month_without_a_year_is_refused(client: AsyncClient, auth_token: str):
    r = await _upload(client, auth_token, "m.jpg", (12, 34, 58), month=7)
    assert r.status_code == 400
    assert "year" in r.json()["detail"].lower()


async def test_no_date_given_leaves_it_alone(client: AsyncClient, auth_token: str):
    await _upload(client, auth_token, "n.jpg", (12, 34, 59))
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme))).scalar_one()
    assert m.file_created_at is None


# -------------------------------------------------------------------- source

async def test_a_manual_upload_is_labelled_upload(client: AsyncClient, auth_token: str):
    r = await _upload(client, auth_token, "s.jpg", (60, 60, 60))
    body = (await client.get(f"/api/memes/{r.json()['id']}",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert body["source"] == "upload"


async def test_the_listing_carries_the_source(client: AsyncClient, auth_token: str):
    """The card draws the MoM badge from this, so it has to be on the LIST and
    not only on the detail - the badge is on the grid."""
    await _upload(client, auth_token, "s2.jpg", (61, 61, 61))
    body = (await client.get("/api/memes/",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert body["memes"][0]["source"] == "upload"


def test_a_zip_entry_with_the_dos_epoch_is_not_a_date():
    """1980 is what a zip entry gets when it has no real date. Treating it as
    one would put a shelf of memes in 1980, which reads as a bug in the
    timeline rather than as a missing value."""
    from app.jobs import _entry_date

    class Info:
        date_time = (1980, 1, 1, 0, 0, 0)

    assert _entry_date(Info()) is None

    class Real:
        date_time = (2021, 3, 4, 5, 6, 7)

    assert _entry_date(Real()) == datetime(2021, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
