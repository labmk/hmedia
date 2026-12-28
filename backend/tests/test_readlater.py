"""What an upload does not wait for (hmedia#338, app/readlater.py)."""
import asyncio
import io
import json
from itertools import count
from unittest.mock import MagicMock

import pytest
from fastapi import UploadFile
from PIL import Image

from app import ocr_settings, readlater, renditions
from app.api import memes
from app.models import Meme
from tests.conftest import test_session_factory as factory

_n = count(1)


@pytest.fixture
def reader(monkeypatch):
    got = MagicMock(return_value="printed words")
    monkeypatch.setattr(memes, "_read_words", got)
    monkeypatch.setattr(ocr_settings, "model", lambda label=None: "tesseract-eng-rus")
    return got


def picture():
    i = next(_n)
    data = io.BytesIO()
    Image.new("RGB", (40, 40), (i % 255, 91, i * 7 % 255)).save(data, format="PNG")
    return UploadFile(filename=f"later{i}.png", file=io.BytesIO(data.getvalue()))


async def store(**kw):
    async with factory() as db:
        got = await memes._store_upload(picture(), 1, db, **kw)
        await db.commit()
        return got["id"]


async def row(mid):
    async with factory() as db:
        return await db.get(Meme, mid)


async def test_the_answer_does_not_wait_for_the_words(client, auth_token, reader):
    mid = await store()
    assert not reader.called
    m = await row(mid)
    assert m.ocr_text is None and json.loads(m.read_later) == {"tries": 0, "caption": None}
    assert (await readlater.run_once(factory)) == {"done": 1, "failed": 0}
    m = await row(mid)
    assert (m.ocr_text, m.text_source, m.read_later) == ("printed words", "ocr", None)
    assert m.text_lang is not None
    assert (await readlater.run_once(factory)) == {"done": 0, "failed": 0} and reader.call_count == 1


async def test_a_video_is_read_off_a_still_not_off_the_clip(client, auth_token, reader, monkeypatch, tmp_path):
    mid, still = await store(), tmp_path / "still.jpg"
    still.write_bytes(b"frame")
    async with factory() as db:
        (await db.get(Meme, mid)).mime_type = "video/mp4"
        await db.commit()
    monkeypatch.setattr(memes, "_video_still", lambda path: str(still))
    monkeypatch.setattr(renditions, "ensure", lambda *a, **k: None)
    assert (await readlater.run_once(factory)) == {"done": 1, "failed": 0}
    assert reader.call_args.args[0] == str(still) and not still.exists()
    assert (await row(mid)).ocr_text == "printed words"


async def test_the_words_go_under_the_caption_unless_they_repeat_it(client, auth_token, reader):
    under, same = await store(caption="posted line"), await store(caption="Printed  words")
    await readlater.run_once(factory)
    m = await row(under)
    assert (m.ocr_text, m.text_source) == ("posted line\n\nprinted words", "human")
    assert (await row(same)).ocr_text == "Printed  words"


async def test_what_a_person_wrote_meanwhile_wins(client, auth_token, reader):
    before, during, emptied = await store(), await store(), await store(caption="line")

    async def write(mid, words):
        async with factory() as db:
            m = await db.get(Meme, mid)
            m.ocr_text, m.text_source = words, "human"
            await db.commit()
    await write(before, "typed")
    await write(emptied, None)
    one = readlater._read

    async def read(meme, model):
        words = await one(meme, model)
        await write(during, "typed while it was read")
        return words
    readlater._read = read
    try:
        await readlater.run_once(factory)
    finally:
        readlater._read = one
    assert [(await row(m)).ocr_text for m in (before, during, emptied)] == ["typed", "typed while it was read", None]
    assert reader.call_count == 1       # an item with a person's words is not read at all


async def test_a_picture_that_cannot_be_read_is_given_up_and_holds_up_no_other(client, auth_token, reader):
    bad, good = await store(), await store()
    name = (await row(bad)).filename
    reader.side_effect = lambda path, model: "fine" if name not in path else 1 / 0
    assert (await readlater.run_once(factory)) == {"done": 1, "failed": 1}
    assert (await row(good)).ocr_text == "fine" and json.loads((await row(bad)).read_later)["tries"] == 1
    for _ in range(readlater.TRIES):
        await readlater.run_once(factory)
    assert (await row(bad)).read_later is None and (await row(bad)).ocr_text is None
    assert reader.call_count == 1 + readlater.TRIES


async def test_a_restart_goes_on_with_what_was_left_and_a_commit_wakes_the_loop(client, auth_token, reader, monkeypatch):
    monkeypatch.setattr(readlater, "QUIET_S", 0)
    import asyncio
    from app import database
    monkeypatch.setattr(database, "async_session_factory", factory)
    left = await store()

    async def read_by(mid):
        for _ in range(200):
            if (await row(mid)).read_later is None:
                return True
            await asyncio.sleep(0.02)
        return False
    await readlater.start()
    try:
        assert await read_by(left)
        assert await read_by(await store())
    finally:
        await readlater.stop()


async def test_an_item_deleted_meanwhile_is_no_failure(client, auth_token, reader, monkeypatch):
    gone = MagicMock()
    monkeypatch.setattr(renditions, "remove", gone)
    mid = await store()
    one = readlater._read

    async def read(meme, model):
        async with factory() as db:
            await db.delete(await db.get(Meme, mid))
            await db.commit()
        return "late"
    readlater._read = read
    try:
        assert (await readlater.run_once(factory)) == {"done": 1, "failed": 0}
    finally:
        readlater._read = one
    assert await row(mid) is None and gone.call_count == 1      # no scaled copy of it stays


async def test_a_rendition_that_fails_does_not_cost_the_words(client, auth_token, reader, monkeypatch):
    monkeypatch.setattr(renditions, "ensure", MagicMock(side_effect=OSError("disk")))
    mid = await store()
    await readlater.run_once(factory)
    assert (await row(mid)).ocr_text == "printed words"


async def test_the_reader_waits_while_uploads_arrive_but_not_for_ever(client, auth_token, reader, monkeypatch):
    monkeypatch.setattr(readlater, "QUIET_S", 0.05)
    mid = await store()
    with readlater.uploading():
        task = asyncio.create_task(readlater.run_once(factory, yield_to_uploads=True))
        await asyncio.sleep(0.3)
        assert not reader.called
    assert (await task) == {"done": 1, "failed": 0} and (await row(mid)).ocr_text == "printed words"
    await store()
    monkeypatch.setattr(readlater, "HOLD_S", 0.1)
    with readlater.uploading():
        assert (await readlater.run_once(factory, yield_to_uploads=True))["done"] == 1
