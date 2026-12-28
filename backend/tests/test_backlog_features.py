"""Video duration and the caption queue (hmedia#48/#49).

Browsing by year (#47) was here too, and its tests went with the feature:
`/api/memes/years` and the `year=` list filter were removed once the
scrubber replaced them as the year control and the operator approved
dropping the published route (hmedia#99 follow-up, 2026-09-19). See
CHANGELOG.md 5.7.1.
"""
import io

from httpx import AsyncClient
from PIL import Image

from app.models import Meme


def an_image(colour=(120, 90, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=colour).save(buf, format="JPEG")
    return buf.getvalue()


def auth(t):
    return {"Authorization": f"Bearer {t}"}


async def upload(client, token, name, colour, **form):
    r = await client.post("/api/memes/", headers=auth(token),
                          files={"file": (name, an_image(colour), "image/jpeg")},
                          data=form or None)
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---- #48 how long a clip is ----------------------------------------------

async def test_a_picture_has_no_duration(client: AsyncClient, auth_token: str):
    meme_id = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    body = (await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))).json()
    assert body["duration_s"] is None


# ---- #49 the caption queue -----------------------------------------------

async def test_the_queue_offers_a_meme_with_no_words(
    client: AsyncClient, auth_token: str, monkeypatch
):
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "")
    meme_id = await upload(client, auth_token, "a.jpg", (200, 0, 0))

    body = (await client.get("/api/memes/needs-text", headers=auth(auth_token))).json()
    assert body["remaining"] == 1
    assert body["meme"]["id"] == meme_id
    # Describe draws the heart and the shelf toggles (8.03.0), so it needs their state
    assert body["meme"]["is_favorite"] is False and "label" in body["meme"]


async def test_a_meme_with_words_is_not_in_the_queue(
    client: AsyncClient, auth_token: str, monkeypatch
):
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "one does not simply")
    await upload(client, auth_token, "a.jpg", (200, 0, 0))
    from app import readlater
    from tests.conftest import test_session_factory as factory
    await readlater.run_once(factory)     # the words are read after the answer
    body = (await client.get("/api/memes/needs-text", headers=auth(auth_token))).json()
    assert body["remaining"] == 0 and body["meme"] is None


async def test_saying_it_has_no_words_takes_it_out_of_the_queue(
    client: AsyncClient, auth_token: str, monkeypatch
):
    """The important one. "It has no words" is an ANSWER, not a skip - without
    it the queue would hand the same wordless picture to everybody for ever.

    An empty `ocr_text` marks `text_source` human, which is what removes it.
    """
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "")
    meme_id = await upload(client, auth_token, "a.jpg", (200, 0, 0))

    r = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                           json={"ocr_text": ""})
    assert r.status_code == 200
    assert r.json()["text_source"] == "human"
    assert r.json()["ocr_text"] is None

    body = (await client.get("/api/memes/needs-text", headers=auth(auth_token))).json()
    assert body["remaining"] == 0 and body["meme"] is None


async def test_describing_it_also_takes_it_out(
    client: AsyncClient, auth_token: str, monkeypatch
):
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "")
    meme_id = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "кот в шапке"})

    body = (await client.get("/api/memes/needs-text", headers=auth(auth_token))).json()
    assert body["remaining"] == 0

    # ...and it is findable now, which is the whole point of the queue.
    found = await client.get("/api/search/?q=шапке", headers=auth(auth_token))
    assert [m["id"] for m in found.json()] == [meme_id]


async def test_the_queue_is_oldest_first(client: AsyncClient, auth_token: str, monkeypatch):
    """Newest-first would put a fresh upload in front of somebody working
    through the backlog every time one arrived."""
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "")
    first = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    await upload(client, auth_token, "b.jpg", (0, 200, 0))
    body = (await client.get("/api/memes/needs-text", headers=auth(auth_token))).json()
    assert body["meme"]["id"] == first
