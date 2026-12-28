"""Large archives must fit a small model without dropping the best word hit."""
import re

from sqlalchemy import select

from app.api import ai
from app.database import create_fts_table
from app.models import Meme, User
from tests.conftest import test_session_factory


async def archive():
    async with test_session_factory() as db:
        user = User(username="ask-reader", email="ask@example.invalid")
        db.add(user)
        await db.flush()
        rows = []
        for i in range(110):
            row = Meme(filename=f"synthetic-{i}.png", original_filename=f"synthetic-{i}.png",
                       content_hash=f"{i:064x}", file_size=1, mime_type="image/png", uploader_id=user.id,
                       ocr_text=("ordinary meme words русский текст 日本語 " * 10),
                       description="synthetic description " * 10)
            db.add(row)
            rows.append(row)
        rows[0].ocr_text = "A rigorous and objective analysis of synthetic results"
        # A private hit must not spend any of the model's input budget.
        rows[1].ocr_text = rows[0].ocr_text
        rows[1].is_hidden = True
        await db.commit()
        assert await create_fts_table(db)
        return user, rows[0].id, rows[1].id


async def test_large_multilingual_archive_fits_and_keeps_the_best_match(client, monkeypatch):
    user, expected, hidden = await archive()
    monkeypatch.setattr(ai.profiles, "runs", lambda *_args, **_kwargs: False)

    async def model(prompt, system):
        # A byte per token is deliberately conservative. Reserve framing and
        # output in the same 4096-token window that rejected the live request.
        assert len((system + prompt).encode("utf-8")) + 512 < 4096
        ids = [int(n) for n in re.findall(r"^ID: (\d+),", system, re.M)]
        assert ids[0] == expected
        assert hidden not in ids
        assert len(ids) < 100
        return str(expected)

    monkeypatch.setattr(ai, "call_ai_api", model)
    async with test_session_factory() as db:
        result = await ai.pick_from_archive(
            db, user, "What is being compared in the meme that says A rigorous and objective analysis?")
    assert result["source"] == ai.SOURCE_OWN_DB
    assert result["meme"]["id"] == expected


async def test_a_real_id_omitted_from_the_prompt_cannot_be_selected(client, monkeypatch):
    user, _expected, _hidden = await archive()
    monkeypatch.setattr(ai.profiles, "runs", lambda *_args, **_kwargs: False)

    async def model(prompt, system):
        offered = {int(n) for n in re.findall(r"^ID: (\d+),", system, re.M)}
        async with test_session_factory() as db:
            candidates = (await db.execute(select(Meme.id).where(Meme.is_hidden == False))).scalars().all()
        omitted = next(i for i in candidates if i not in offered)
        return str(omitted)

    monkeypatch.setattr(ai, "call_ai_api", model)
    async with test_session_factory() as db:
        result = await ai.pick_from_archive(db, user, "ordinary meme")
    assert result["source"] == ai.SOURCE_NO_ANSWER
    assert result["meme"] is None
    assert "not among the ones it was offered" in result["ai_response"]


async def test_question_that_cannot_fit_makes_no_model_call(client, monkeypatch):
    user, _expected, _hidden = await archive()
    monkeypatch.setattr(ai.profiles, "runs", lambda *_args, **_kwargs: False)

    async def model(*_args, **_kwargs):
        raise AssertionError("an oversized input must not reach the model")

    monkeypatch.setattr(ai, "call_ai_api", model)
    async with test_session_factory() as db:
        result = await ai.pick_from_archive(db, user, "😀" * 1000)
    assert result["source"] == ai.SOURCE_NO_ANSWER
    assert "shorter question" in result["ai_response"]
