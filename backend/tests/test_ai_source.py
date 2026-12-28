"""Every AI answer says where it came from (SRQ-2.11.4).

The two AI routes do fundamentally different things and used to return
indistinguishable-looking results: /meme-from-db picks a meme that is really in
this archive, /meme-from-internet returns a suggestion for one that is not here
and may not exist as described. Presenting both as "here is your meme" invites
the reader to trust the second as much as the first.

AI is off in the test settings, which is the interesting case rather than a
limitation: the fallback path is what a household with AI_ENABLED=false gets
every time, and it must be labelled just as carefully as a real answer.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from app.api.ai import SOURCE_INTERNET, SOURCE_NO_ANSWER, SOURCE_OWN_DB

VALID_SOURCES = {SOURCE_OWN_DB, SOURCE_INTERNET, SOURCE_NO_ANSWER}


def image_bytes(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def upload_one(client: AsyncClient, token: str, color="red"):
    return await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"{color}.jpg", image_bytes(color), "image/jpeg")},
    )


async def test_from_db_falls_back_labelled_when_ai_is_off(
    client: AsyncClient, auth_token: str
):
    """TC-2.11.2, rewritten 2026-09-01: NO MEME, not a random one.

    It used to assert that an unreachable model produced a random meme labelled
    `random_fallback`. The operator's objection is the right one - a random
    meme is the answer to a question nobody asked, in the place where the
    answer to the question they did ask belongs, and the label does not undo
    the picture. Still a 200, not a 500: the model being switched off is not a
    server error, and an error gives the screen nothing to say.

    And NOT labelled own_db: the model did not choose it, and a fallback
    wearing the same label as a real selection is the confusion this field
    exists to remove.
    """
    await upload_one(client, auth_token)
    resp = await client.get("/api/ai/meme-from-db?prompt=anything",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == SOURCE_NO_ANSWER
    # NO MEME AT ALL. This is the whole assertion: it used to be
    # `body["meme"]["id"] is not None`.
    assert body["meme"] is None
    # ...and it says which of "off", "unconfigured" or "unreachable" it was,
    # so a broken integration is distinguishable from a working one.
    assert "ai_response" in body and body["ai_response"]


async def test_from_internet_is_always_labelled_internet(
    client: AsyncClient, auth_token: str
):
    """Even with no AI reachable. A search link IS an answer from the internet,
    and it is not a meme from the archive - so it must not be labelled as one."""
    resp = await client.get("/api/ai/meme-from-internet?prompt=cats%20and%20dogs",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == SOURCE_INTERNET
    assert "search_url" in body["meme"]


async def test_the_two_routes_never_share_a_label(client: AsyncClient, auth_token: str):
    """TC-2.11.3. The whole point: a reader can always tell the two apart."""
    await upload_one(client, auth_token)
    h = {"Authorization": f"Bearer {auth_token}"}
    a = (await client.get("/api/ai/meme-from-db?prompt=x", headers=h)).json()
    b = (await client.get("/api/ai/meme-from-internet?prompt=x", headers=h)).json()
    assert a["source"] != b["source"]
    assert a["source"] in VALID_SOURCES
    assert b["source"] in VALID_SOURCES


async def test_every_ai_response_carries_a_source(client: AsyncClient, auth_token: str):
    """An unlabelled answer is a claim about provenance that nobody made."""
    await upload_one(client, auth_token)
    h = {"Authorization": f"Bearer {auth_token}"}
    for path in ("/api/ai/meme-from-db?prompt=q", "/api/ai/meme-from-internet?prompt=q"):
        body = (await client.get(path, headers=h)).json()
        assert body.get("source") in VALID_SOURCES, f"{path} returned {body.get('source')!r}"


async def test_from_db_with_an_empty_archive_is_404_not_a_lie(
    client: AsyncClient, auth_token: str
):
    """With nothing stored there is no honest answer, so it says so rather than
    returning an empty meme object that renders as a broken image."""
    resp = await client.get("/api/ai/meme-from-db?prompt=anything",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert resp.status_code == 404


async def test_ai_routes_require_authentication(client: AsyncClient):
    for path in ("/api/ai/meme-from-db?prompt=q", "/api/ai/meme-from-internet?prompt=q"):
        assert (await client.get(path)).status_code == 401


async def test_a_model_naming_a_meme_outside_the_candidates_is_refused(
    client: AsyncClient, auth_token: str, monkeypatch
):
    """The model is asked to choose FROM A LIST and is not trusted to have.

    Without this check an id it invented - or one belonging to a meme that was
    never offered - comes back labelled own_db as though it had been selected
    on merit.
    """
    import app.api.ai as ai

    await upload_one(client, auth_token, "red")
    # Give it OCR text so it enters the candidate list at all.
    from app.models import Meme
    from tests.conftest import test_session_factory
    async with test_session_factory() as s:
        meme = (await s.execute(__import__("sqlalchemy").select(Meme))).scalars().first()
        meme.ocr_text = "hello"
        await s.commit()
        real_id = meme.id

    async def fake_ai(prompt, system_message=None):
        return str(real_id + 9999)          # an id that is not on offer

    monkeypatch.setattr(ai, "call_ai_api", fake_ai)
    body = (await client.get("/api/ai/meme-from-db?prompt=q",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert body["source"] == SOURCE_NO_ANSWER
    assert "not among the ones it was offered" in body["ai_response"]
    assert body["meme"] is None


async def test_a_model_choosing_a_real_candidate_is_labelled_own_db(
    client: AsyncClient, auth_token: str, monkeypatch
):
    """And the happy path is labelled own_db - TC-2.11.1 with the model stubbed."""
    import app.api.ai as ai
    import sqlalchemy

    await upload_one(client, auth_token, "green")
    from app.models import Meme
    from tests.conftest import test_session_factory
    async with test_session_factory() as s:
        meme = (await s.execute(sqlalchemy.select(Meme))).scalars().first()
        meme.ocr_text = "deadline"
        await s.commit()
        real_id = meme.id

    async def fake_ai(prompt, system_message=None):
        return f" {real_id} "               # models pad their answers

    monkeypatch.setattr(ai, "call_ai_api", fake_ai)
    body = (await client.get("/api/ai/meme-from-db?prompt=deadline",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert body["source"] == SOURCE_OWN_DB
    assert body["meme"]["id"] == real_id


async def test_ask_offers_described_items_and_picture_guesses_without_ocr(
    client: AsyncClient, auth_token: str, monkeypatch
):
    """hmobile#75: hmfoto reads no text off photos, so Ask offered the model
    nothing and answered "nothing has readable text" over 1043 photos.
    A description and the picture model's guesses are candidates too."""
    import app.api.ai as ai
    import sqlalchemy
    from app import similarity
    from app.models import Meme
    from tests.conftest import test_session_factory

    await upload_one(client, auth_token, "green")
    await upload_one(client, auth_token, "blue")
    async with test_session_factory() as s:
        described, pictured = (await s.execute(sqlalchemy.select(Meme).order_by(Meme.id))).scalars().all()[:2]
        described.description = "a woman at the station clock"
        await s.commit()
        described_id, pictured_id = described.id, pictured.id

    async def picture_search(db, query, limit=6):
        return [(pictured_id, 0.31)]
    monkeypatch.setattr(similarity, "search", picture_search)
    monkeypatch.setattr(ai.profiles, "runs", lambda analyser, key=None: analyser == "clip")
    offered = {}

    async def fake_ai(prompt, system_message=None):
        for row in system_message.split("ID: ")[1:]:
            offered[int(row.split(",")[0])] = row
        return str(described_id)

    monkeypatch.setattr(ai, "call_ai_api", fake_ai)
    body = (await client.get("/api/ai/meme-from-db?prompt=woman",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert body["source"] == SOURCE_OWN_DB and body["meme"]["id"] == described_id
    assert "a woman at the station clock" in offered[described_id]
    assert "looks like the question" in offered[pictured_id]
    assert "looks like the question" not in offered[described_id]
