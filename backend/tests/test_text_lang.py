"""The RU/EN button (hmedia#132): Ru/En shows everything, Ru shows memes with
Russian words, En those with English, both show a meme with both, and a meme
with no words is shown under every choice.

Every route the button reaches answers the same question: Random, the
timeline list, its scrubber histogram, and search (a filter that drops when
you start typing is worse than one that is not offered).
"""
from httpx import AsyncClient
from sqlalchemy import select, update

from app import text_lang
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_timeline_filters import auth, upload


def test_detect_by_script():
    assert text_lang.detect(None) == ""
    assert text_lang.detect("   ") == ""
    assert text_lang.detect("Когда пятница") == "ru"
    assert text_lang.detect("When it's Friday") == "en"
    assert text_lang.detect("Когда say LOL") == "both"
    # OCR noise: a stray Latin glyph or two in Russian lettering is not English.
    assert text_lang.detect("Пятница l I") == "ru"
    assert text_lang.detect("12:30 !!") == ""


async def _tagged(client, token, name, colour, words):
    mid = await upload(client, token, name, colour)
    if words is not None:
        resp = await client.patch(f"/api/memes/{mid}", headers=auth(token),
                                  json={"ocr_text": words})
        assert resp.status_code == 200, resp.text
    return mid


async def test_every_route_filters_the_same(client: AsyncClient, auth_token: str):
    ru = await _tagged(client, auth_token, "ru.jpg", (200, 0, 0), "Когда пятница")
    en = await _tagged(client, auth_token, "en.jpg", (0, 200, 0), "When it's Friday")
    both = await _tagged(client, auth_token, "both.jpg", (0, 0, 200), "Пятница, Friday")
    blank = await _tagged(client, auth_token, "none.jpg", (90, 90, 90), None)

    # The listener keeps the column with the words.
    async with test_session_factory() as db:
        rows = dict((await db.execute(select(Meme.id, Meme.text_lang))).all())
    assert rows[ru] == "ru" and rows[en] == "en" and rows[both] == "both"
    assert rows[blank] in (None, "")

    want = {None: {ru, en, both, blank}, "ru": {ru, both, blank}, "en": {en, both, blank}}
    for lang, ids in want.items():
        q = f"&lang={lang}" if lang else ""
        listed = (await client.get(f"/api/memes/?limit=50{q}", headers=auth(auth_token))).json()
        assert {m["id"] for m in listed["memes"]} == ids, lang
        hist = (await client.get(f"/api/memes/histogram?by=month{q}", headers=auth(auth_token))).json()
        assert sum(b["count"] for b in hist["buckets"]) == len(ids), lang
        picks = {(await client.get(f"/api/memes/random?x=1{q}", headers=auth(auth_token))).json()["id"]
                 for _ in range(30)}
        assert picks <= ids, lang

    found = (await client.get("/api/search/?q=Friday&lang=ru", headers=auth(auth_token))).json()
    assert {m["id"] for m in found} == {both}
    found = (await client.get("/api/search/?q=Friday&lang=en", headers=auth(auth_token))).json()
    assert {m["id"] for m in found} == {en, both}

    bad = await client.get("/api/memes/random?lang=de", headers=auth(auth_token))
    assert bad.status_code == 422


async def test_backfill_tags_older_rows(client: AsyncClient, auth_token: str):
    mid = await _tagged(client, auth_token, "old.jpg", (10, 10, 10), "Старый мем")
    async with test_session_factory() as db:
        await db.execute(update(Meme).where(Meme.id == mid).values(text_lang=None))
        await db.commit()
        assert await text_lang.backfill(db) >= 1
        got = (await db.execute(select(Meme.text_lang).where(Meme.id == mid))).scalar_one()
    assert got == "ru"
