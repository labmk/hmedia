"""Importing a Telegram export: the metadata a file cannot carry.

The export's media is named `photo_5_0.jpg` and Telegram strips EXIF from
every photo it passes on, so the post date, the caption and the reactions
exist only in the export's HTML. These tests cover the server half - that the
upload route accepts them, applies them, and above all that IMPORTING TWICE
IS THE SAME AS IMPORTING ONCE, since a run over 19,000 files will be
interrupted and restarted.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.models import Meme
from tests.conftest import test_session_factory


def image_bytes(color="red", size=(32, 32)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def upload(client, token, *, color="red", size=(32, 32), **fields):
    return await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"{color}{size[0]}.jpg", image_bytes(color, size), "image/jpeg")},
        data=fields,
    )


async def meme_by_id(meme_id):
    async with test_session_factory() as s:
        return (await s.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()


async def test_the_post_date_caption_and_reaction_are_all_stored(client, auth_token):
    r = await upload(client, auth_token, year=2023, month=10, day=8,
                     caption="когда дедлайн завтра", favorite="true",
                     tg_message_id=4821)
    assert r.status_code == 200
    m = await meme_by_id(r.json()["id"])
    assert m.file_created_at.year == 2023 and m.file_created_at.month == 10
    assert m.file_created_at.day == 8
    assert "когда дедлайн завтра" in m.ocr_text
    assert m.is_favorite is True
    assert m.tg_message_id == 4821
    # Decided by the server from the message id, never taken from the client:
    # a field saying where a meme came from is worth nothing if the thing
    # sending it picks the answer.
    assert m.source == "telegram_export"


async def test_a_caption_is_a_persons_words_and_is_guarded_as_one(client, auth_token):
    """text_source must be `human`, or the duplicate merge overwrites it.

    admin.py's merge copies the loser's OCR onto the keeper and is blocked
    only by this flag. Without it the poster's own caption is replaced by
    tesseract's reading of the same picture the first time anybody presses
    "find duplicates".
    """
    r = await upload(client, auth_token, caption="the poster's own words")
    m = await meme_by_id(r.json()["id"])
    assert m.text_source == "human"


async def test_no_caption_leaves_the_text_machine_written(client, auth_token):
    r = await upload(client, auth_token)
    m = await meme_by_id(r.json()["id"])
    assert m.text_source in (None, "ocr")


async def test_importing_the_same_meme_twice_changes_nothing_the_second_time(
    client, auth_token
):
    """The run WILL be interrupted over 19,000 files, so this is the property
    the whole design rests on."""
    first = await upload(client, auth_token, color="blue", year=2024, month=1, day=2,
                         caption="hello", favorite="true", tg_message_id=7)
    mid = first.json()["id"]
    second = await upload(client, auth_token, color="blue", year=2024, month=1, day=2,
                          caption="hello", favorite="true", tg_message_id=7)
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == mid
    m = await meme_by_id(mid)
    assert m.ocr_text.count("hello") == 1
    assert m.is_favorite is True
    assert m.tg_message_id == 7


async def test_a_meme_already_in_the_archive_is_ENRICHED_by_the_import(
    client, auth_token
):
    """The point of the enrichment path.

    A picture may well have arrived months ago through the bot with no date,
    no caption and no reaction. Both duplicate branches used to return the
    existing row and discard everything the import knew - which is exactly the
    half that made importing worth doing.
    """
    plain = await upload(client, auth_token, color="green")
    mid = plain.json()["id"]
    before = await meme_by_id(mid)
    assert before.is_favorite is False and before.tg_message_id is None

    again = await upload(client, auth_token, color="green", year=2022, month=5, day=6,
                         caption="found later", favorite="true", tg_message_id=99)
    assert again.json()["duplicate"] is True
    m = await meme_by_id(mid)
    assert m.is_favorite is True
    assert m.tg_message_id == 99
    assert "found later" in m.ocr_text
    assert m.text_source == "human"


async def test_enrichment_never_switches_a_favourite_OFF(client, auth_token):
    """One-way, deliberately: a reaction can be retracted, and the family's
    judgement that a meme is good does not evaporate with it - and the heart
    in the app is the other source of the same flag."""
    r = await upload(client, auth_token, color="orange", favorite="true")
    mid = r.json()["id"]
    await upload(client, auth_token, color="orange", favorite="false")
    m = await meme_by_id(mid)
    assert m.is_favorite is True


async def test_enrichment_refuses_to_write_over_a_person(client, auth_token):
    """A machine may write over a machine; nothing writes over a person."""
    r = await upload(client, auth_token, color="purple")
    mid = r.json()["id"]
    await client.patch(f"/api/memes/{mid}",
                       headers={"Authorization": f"Bearer {auth_token}"},
                       json={"ocr_text": "corrected by hand"})
    await upload(client, auth_token, color="purple", caption="the import's version")
    m = await meme_by_id(mid)
    assert m.ocr_text == "corrected by hand"
    assert "the import's version" not in m.ocr_text


async def test_a_date_already_known_is_not_walked_back(client, auth_token):
    r = await upload(client, auth_token, color="cyan", year=2020, month=3, day=4)
    mid = r.json()["id"]
    await upload(client, auth_token, color="cyan", year=1999, month=1, day=1)
    m = await meme_by_id(mid)
    assert m.file_created_at.year == 2020


async def test_the_caption_wins_and_the_ocr_follows_it(client, auth_token):
    """Both, in that order - the caption is the deliberate half, and the first
    line is what a truncated preview shows."""
    from app.api.memes import _adds_nothing
    # The unit the ordering rests on, since a synthetic image OCRs to nothing.
    assert _adds_nothing("", "a caption") is True
    assert _adds_nothing("Когда дедлайн", "когда дедлайн завтра") is True
    assert _adds_nothing("something else entirely", "a caption") is False


async def test_an_import_without_a_message_id_is_still_an_ordinary_upload(
    client, auth_token
):
    r = await upload(client, auth_token, color="pink", caption="typed by hand")
    m = await meme_by_id(r.json()["id"])
    assert m.source == "upload"


async def test_two_uploads_of_one_picture_racing_do_not_500(
    client, auth_token, monkeypatch
):
    """The 500 that stopped a real import of 19,053 memes.

    `UNIQUE constraint failed: memes.content_hash` is what the dedup check
    cannot prevent: it is a SELECT, the insert is separate, and between them
    another request can commit the same bytes. The handler for it existed and
    sat on the WRONG FLUSH - a later one, where the row is already in and the
    constraint can no longer fire - so the one case it was written for went
    out as a 500 every time.

    THE WINDOW IS WIDENED RATHER THAN THE ERROR FAKED. A first version of this
    test simply gathered four uploads and passed against the broken build: the
    requests never interleaved inside the few microseconds between the SELECT
    and the insert, so it was asserting that a race it had not caused did not
    happen. Slowing the one step that sits in that window - writing the file,
    which already runs in a threadpool and therefore yields the loop - makes
    both requests pass the dedup check before either inserts, every time.
    """
    import asyncio
    import time

    import app.api.memes as memes_mod

    real_write = memes_mod._write_file

    def slow_write(path, content):
        time.sleep(0.4)          # in a threadpool: the loop is free meanwhile
        return real_write(path, content)

    monkeypatch.setattr(memes_mod, "_write_file", slow_write)

    results = await asyncio.gather(
        *[upload(client, auth_token, color="teal") for _ in range(3)],
        return_exceptions=True,
    )
    for r in results:
        assert not isinstance(r, Exception), f"a racing upload raised: {r!r}"
    codes = [r.status_code for r in results]
    assert all(c == 200 for c in codes), f"a racing upload did not return 200: {codes}"

    bodies = [r.json() for r in results]
    stored = [b for b in bodies if not b.get("duplicate")]
    assert len(stored) == 1, f"expected exactly one winner, got {len(stored)}"
    # The losers are pointed at the row the winner stored - losing the race
    # means somebody else stored the file, which is the outcome the caller
    # asked for.
    assert all(b["id"] == stored[0]["id"] for b in bodies)


async def test_a_duplicate_is_never_reported_about_our_own_row(client, auth_token):
    """Guarding the insert moved the second flush's meaning.

    With the row already in, a failure on the LATER flush is a lost race on a
    row inserted alongside it, not a duplicate meme - and looking the content hash up
    then finds the row this very request inserted. Reporting that as "you
    already had this" would be a lie about a meme nobody else has seen.
    """
    r = await upload(client, auth_token, color="maroon", caption="alpha beta")
    assert r.status_code == 200
    assert r.json().get("duplicate") is not True
