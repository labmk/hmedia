"""Deployment OCR policy, HMC's switch and the existing background worker.

All pictures and words are synthetic. The OCR reader is stubbed; these tests
exercise when it is called and what may be written, without model files.
"""
import asyncio
import io
import threading
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import UploadFile
from PIL import Image
from sqlalchemy import select
from starlette.datastructures import Headers

import main
from app import jobs, ocr_settings, profiles, readlater, runtime, storage
from app.api import memes, views
from app.config import settings
from app.models import Job, Meme, User
from tests.conftest import test_session_factory as session_factory

WORDS = "Uhr улица"


def headers(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def reader(monkeypatch, tmp_path):
    from app import recognition
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "originals"))
    monkeypatch.setattr(settings, "THUMBNAIL_DIR", str(tmp_path / "thumbnails"))
    monkeypatch.setattr(settings, "OCR_DIR", str(tmp_path / "ocr"))
    monkeypatch.setattr(recognition, "embed", lambda path: None)
    read = Mock(return_value=WORDS)
    monkeypatch.setattr(memes, "_read_words", read)
    return read


async def seed(number, *, uploader_id, words=None, source=None, description=None, video=False):
    filename, digest = f"synthetic-{number}.jpg", f"{number:064x}"
    directory = settings.THUMBNAIL_DIR if video else settings.UPLOAD_DIR
    path = storage.stored_path(directory, filename, digest)
    storage.ensure_parent(path)
    with open(path, "wb") as out:
        out.write(b"synthetic picture; the reader is stubbed")
    async with session_factory() as db:
        row = Meme(filename=filename, original_filename=filename, file_size=48,
                   kind=profiles.get(settings.PROFILE).kind,
                   content_hash=digest, mime_type="video/mp4" if video else "image/jpeg",
                   ocr_text=words, text_source=source, description=description,
                   uploader_id=uploader_id)
        db.add(row)
        await db.commit()
        return row.id


@pytest.fixture
def seed_meme(admin_user):
    # Use the actual persisted account, never a guessed id or a nullable owner.
    return partial(seed, uploader_id=admin_user["id"])


async def run_backfill(job_id):
    # Test the finite pass, not the service's intentionally persistent worker.
    await asyncio.wait_for(jobs._run_ocr_backfill(job_id), timeout=10)


async def hmc_sets(**values):
    """HMC's copy changes: the values are held, then main.py's change handler follows (queue or
    cancel the backfill, bring the registry in line), as it does on the poll thread's callback."""
    before = dict(runtime.STATE.settings)
    runtime.use({**before, **values})
    await main._changed(before, dict(runtime.STATE.settings))


async def state():
    """What is in force: HMC's switch and the latest backfill. The admin's read-only route that
    answered this went with the Administration page (HMC#557); HMC's menu says it in words."""
    from app.api.admin import _job_row
    async with session_factory() as db:
        job = (await db.execute(select(Job).where(Job.kind == ocr_settings.JOB_KIND)
                                .order_by(Job.id.desc()).limit(1))).scalar_one_or_none()
        return {"enabled": ocr_settings.enabled(), "job": _job_row(job) if job else None}


async def toggle(client, token, enabled):
    await hmc_sets(**{ocr_settings.KEY: enabled})
    return await state()


@pytest.mark.parametrize("profile, expected", [
    ("memes", True), ("photos", False),
])
async def test_default_follows_the_profile_and_hmcs_value_overrides(client, admin_token, monkeypatch, profile, expected):
    monkeypatch.setattr(settings, "PROFILE", profile)
    assert (await state())["enabled"] is expected
    doc = (await client.get("/.well-known/hm-app.json")).json()
    declared = next(x for x in doc["settings"] if x["key"] == ocr_settings.KEY)
    assert declared["type"] == "bool" and declared["default"] is expected
    await toggle(client, admin_token, not expected)
    assert (await state())["enabled"] is (not expected)
    assert (await client.get("/api/version")).json()["runs_ocr"] is (not expected)
    # HMC clearing it returns the profile's default
    await hmc_sets(**{ocr_settings.KEY: None})
    assert (await state())["enabled"] is expected


async def test_a_value_that_is_not_a_boolean_is_ignored(client, admin_token, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    for value in ("true", 1, "false"):
        runtime.use({ocr_settings.KEY: value})
        assert (await state())["enabled"] is False


async def test_hmcs_menu_says_it_and_the_admin_route_is_gone(client, admin_token):
    from tests import hmc
    assert (await client.get("/api/settings/text-recognition",
                             headers=headers(admin_token))).status_code == 404
    r = await client.get("/api/menu/status", headers=hmc.menu_headers())
    assert r.status_code == 200 and r.json()["values"]["text"].startswith(("on", "off"))


async def test_backfill_only_blanks_preserves_existing_and_human_text(client, admin_token, monkeypatch, reader, seed_meme):
    from app.database import create_fts_table
    monkeypatch.setattr(settings, "PROFILE", "photos")
    async with session_factory() as db:
        assert await create_fts_table(db)
    blank = await seed_meme(1)
    whitespace = await seed_meme(2, words=" \n\t")
    described = await seed_meme(3, description="A person's description")
    existing = await seed_meme(4, words="old text", source="ocr")
    human = await seed_meme(5, words="", source="human")
    video = await seed_meme(6, video=True)
    made = await toggle(client, admin_token, True)
    assert made["job"]["total"] == 4
    again = await toggle(client, admin_token, True)
    assert again["job"]["id"] == made["job"]["id"]
    await run_backfill(made["job"]["id"])
    async with session_factory() as db:
        for mid in (blank, whitespace, video):
            row = await db.get(Meme, mid)
            assert row.ocr_text == row.description == WORDS
            assert row.text_source == "ocr" and row.text_lang == "both"
        row = await db.get(Meme, described)
        assert row.ocr_text == WORDS and row.description == "A person's description"
        assert (await db.get(Meme, existing)).ocr_text == "old text"
        assert (await db.get(Meme, human)).ocr_text == ""
        job = await db.get(Job, made["job"]["id"])
        assert (job.state, job.processed, job.succeeded) == ("done", 4, 4)
    assert reader.call_count == 4
    assert any(settings.THUMBNAIL_DIR in call.args[0] for call in reader.call_args_list)
    await toggle(client, admin_token, False)
    async with session_factory() as db:
        assert (await db.get(Meme, blank)).ocr_text == WORDS
        assert await ocr_settings.shows_text(db)
    # Text search and Ask use persisted words with recognition switched off.
    # Stub picture guesses before either request so no real model can load.
    from app.api import ai
    monkeypatch.setattr(ai.similarity, "search", AsyncMock(return_value=[]))
    response = await client.get("/api/search/", params={"q": "Uhr", "pictures": False},
                                headers=headers(admin_token))
    assert response.status_code == 200, response.text
    assert str(blank) in {str(x["id"]) for x in response.json()}
    async with session_factory() as db:
        admin = (await db.execute(select(User).where(User.role == "admin"))).scalars().first()
        candidates, _ = await ai._ask_candidates(db, admin, "Uhr")
        assert blank in {row.id for row in candidates}
    edited = await client.patch(f"/api/memes/{blank}", headers=headers(admin_token), json={"ocr_text": "Corrected"})
    assert edited.status_code == 200 and edited.json()["ocr_text"] == "Corrected"


@pytest.mark.parametrize("profile", ["memes", "photos"])
async def test_upload_obeys_switch_and_keeps_description(client, admin_token, admin_user, monkeypatch, reader, profile):
    monkeypatch.setattr(settings, "PROFILE", profile)
    await toggle(client, admin_token, False)

    def picture(colour):
        data = io.BytesIO()
        Image.new("RGB", (24, 24), colour).save(data, format="PNG")
        return data.getvalue()

    async def upload(colour):
        response = await client.post("/api/memes/", headers=headers(admin_token),
            files={"file": (f"{colour}.png", picture(colour), "image/png")})
        assert response.status_code == 200, response.text
        await readlater.run_once(session_factory)       # the words are read after the answer
        async with session_factory() as db:
            return await db.get(Meme, response.json()["id"])

    off = await upload("red")
    assert not off.ocr_text and reader.call_count == 0
    await toggle(client, admin_token, True)
    on = await upload("blue")
    assert on.ocr_text == WORDS and on.text_lang == "both"
    assert on.description == (WORDS if profile == "photos" else None)
    # The public upload form has no `description` field. Telegram supplies it
    # to the shared storage helper; exercise that supported path explicitly.
    async with session_factory() as db:
        supplied = UploadFile(filename="green.png", file=io.BytesIO(picture("green")),
                              headers=Headers({"content-type": "image/png"}))
        try:
            stored = await memes._store_upload(supplied, admin_user["id"], db,
                                               description="Keep this description")
            await db.commit()
            await readlater.run_once(session_factory)
            async with session_factory() as later:
                filled = await later.get(Meme, stored["id"])
        finally:
            await supplied.close()
    assert filled.description == "Keep this description" and filled.ocr_text == WORDS
    await toggle(client, admin_token, False)
    before = reader.call_count
    assert not (await upload("yellow")).ocr_text
    assert reader.call_count == before


async def test_off_cancels_queued_pass_and_on_starts_new_one(client, admin_token, monkeypatch, reader, seed_meme):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    await seed_meme(1)
    first = (await toggle(client, admin_token, True))["job"]
    stopped = (await toggle(client, admin_token, False))["job"]
    assert stopped["state"] == "cancelled"
    await run_backfill(first["id"])
    assert not reader.called
    second = (await toggle(client, admin_token, True))["job"]
    assert second["id"] != first["id"] and second["state"] == "queued"


@pytest.mark.parametrize("correct_text", [True, False])
async def test_edit_during_ocr_is_not_overwritten(client, admin_token, monkeypatch, reader, seed_meme, correct_text):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    mid = await seed_meme(1)
    made = await toggle(client, admin_token, True)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def read(*args):
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(5):
            raise RuntimeError("test did not release the stub reader")
        return WORDS

    monkeypatch.setattr(memes, "_read_words", read)
    task = asyncio.create_task(jobs._run_ocr_backfill(made["job"]["id"]))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        body = {"description": "Human description"}
        if correct_text:
            body["ocr_text"] = "Human correction"
        response = await client.patch(f"/api/memes/{mid}", headers=headers(admin_token), json=body)
        assert response.status_code == 200, response.text
    finally:
        release.set()
        await asyncio.wait_for(task, 5)
    async with session_factory() as db:
        row = await db.get(Meme, mid)
        assert row.ocr_text == ("Human correction" if correct_text else WORDS)
        assert row.description == "Human description"
        assert row.text_source == ("human" if correct_text else "ocr")


async def test_off_stops_running_pass_at_next_item(client, admin_token, monkeypatch, reader, seed_meme):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    await seed_meme(1)
    second = await seed_meme(2)
    made = await toggle(client, admin_token, True)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def read(*args):
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(5):
            raise RuntimeError("test did not release the stub reader")
        return WORDS

    monkeypatch.setattr(memes, "_read_words", read)
    task = asyncio.create_task(jobs._run_ocr_backfill(made["job"]["id"]))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await toggle(client, admin_token, False)
    finally:
        release.set()
        await asyncio.wait_for(task, 5)
    async with session_factory() as db:
        assert not (await db.get(Meme, second)).ocr_text
        row = await db.get(Job, made["job"]["id"])
        assert row.state == "cancelled" and row.processed == 1


async def test_purpose_none_and_ppocr_still_govern_the_reader(client, admin_token, monkeypatch, reader, seed_meme):
    from app import ppocr
    monkeypatch.setattr(settings, "PROFILE", "photos")
    await seed_meme(1)
    await hmc_sets(ai_ocr={"backend": "none"})
    made = await toggle(client, admin_token, True)
    await run_backfill(made["job"]["id"])
    assert not reader.called
    # The real shared dispatcher, with only PP-OCR itself stubbed.
    monkeypatch.setattr(memes, "_read_words", _REAL_READ_WORDS)
    pp = Mock(return_value=WORDS)
    monkeypatch.setattr(ppocr, "read", pp)
    await hmc_sets(ai_ocr={"backend": "onnx", "model": "ppocrv5-eslav"})
    made = (await state())
    assert made["job"]["state"] == "queued"
    await run_backfill(made["job"]["id"])
    assert pp.call_count == 1


_REAL_READ_WORDS = memes._read_words


async def test_native_schema_uses_runtime_switch_and_retains_description(client, admin_token, monkeypatch, reader, seed_meme):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    async with session_factory() as db:
        assert not await ocr_settings.shows_text(db)
        runtime.use({ocr_settings.KEY: True})
        doc = await views.views(user=None, db=db)
    form = doc["entities"][0]["actions"][0]["form"]
    assert next(x for x in form if x["key"] == "description")["label"] == "Description"
    assert "text" in {x["key"] for x in form}
    await seed_meme(1, words=WORDS)
    await toggle(client, admin_token, False)
    async with session_factory() as db:
        doc = await views.views(user=None, db=db)
        form = doc["entities"][0]["actions"][0]["form"]
        assert "text" in {x["key"] for x in form}
