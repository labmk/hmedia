"""Correcting what the machines wrote.

Until 2.4.0 a meme was immutable: no route of any kind changed one after
upload. Tesseract's reading was permanent and a correction thought of later
had nowhere to go.
"""
import io

from httpx import AsyncClient
from PIL import Image

from app.models import Meme


def an_image(colour=(200, 60, 60)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=colour).save(buf, format="JPEG")
    return buf.getvalue()


async def upload(client, token, name="m.jpg", colour=(200, 60, 60)):
    resp = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (name, an_image(colour), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_the_text_can_be_corrected(client: AsyncClient, auth_token: str):
    meme_id = await upload(client, auth_token)
    resp = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                              json={"ocr_text": "Одын раз - не пидорас"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ocr_text"] == "Одын раз - не пидорас"
    # And it is recorded as a person's, which is the half that protects it.
    assert body["text_source"] == "human"

    again = await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))
    assert again.json()["ocr_text"] == "Одын раз - не пидорас"


async def test_an_empty_string_clears_the_text_and_absent_leaves_it(
    client: AsyncClient, auth_token: str
):
    """Two different intentions that a single nullable field must tell apart:
    tesseract producing a page of noise off a photo of a wall is a real
    reason to want the field empty, and a form that only knows about the
    OTHER fields must not blank it by omission."""
    meme_id = await upload(client, auth_token)
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "something"})

    cleared = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                                 json={"ocr_text": ""})
    assert cleared.json()["ocr_text"] is None

    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "kept"})
    untouched = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                                   json={"is_favorite": True})
    assert untouched.json()["ocr_text"] == "kept"


async def test_confirming_the_text_unchanged_still_marks_it_human(
    client: AsyncClient, auth_token: str
):
    """Somebody who reads a caption against the picture and presses save has
    made a statement about it. Requiring the bytes to differ before recording
    that would lose the confirmation - and it is exactly the case the merge
    guard exists for."""
    meme_id = await upload(client, auth_token)
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "as read"})
    resp = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                              json={"ocr_text": "as read"})
    assert resp.json()["text_source"] == "human"


async def test_an_edit_reaches_the_search_index(client: AsyncClient, auth_token: str):
    """The FTS triggers watch `memes.ocr_text`, `description` and `attrs`, so
    this is free - but 'free' is a claim about triggers that exist, and a
    search that silently stops matching is the failure mode this whole index
    has already had once."""
    meme_id = await upload(client, auth_token)
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "чебурашка", "description": "мультик"})

    for needle in ("чебурашка", "мультик"):
        found = await client.get(f"/api/search/?q={needle}", headers=auth(auth_token))
        assert any(m["id"] == meme_id for m in found.json()), needle


async def test_a_hidden_meme_is_not_editable_by_an_ordinary_reader(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """404, not 403: being told the edit is forbidden is being told the meme is
    there."""
    meme_id = await upload(client, auth_token)
    from tests import hmc
    await client.post("/api/menu/items", headers=hmc.menu_headers(),
                      json={"ids": [str(meme_id)], "action": "hide"})

    resp = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                              json={"ocr_text": "nope"})
    assert resp.status_code == 404

    allowed = await client.patch(f"/api/memes/{meme_id}", headers=auth(admin_token),
                                 json={"ocr_text": "an admin can"})
    assert allowed.status_code == 200


async def test_anybody_signed_in_may_correct_somebody_elses_meme(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """Deliberately wider than deletion: the person who knows the right words
    is usually not the person who uploaded the picture."""
    meme_id = await upload(client, admin_token)
    resp = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                              json={"ocr_text": "corrected by a reader"})
    assert resp.status_code == 200
    # ...and deletion is still not open to them.
    detail = await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))
    assert detail.json()["can_edit"] is True
    assert detail.json()["can_delete"] is False


async def test_a_duplicate_merge_never_writes_over_a_persons_words(
    client: AsyncClient, admin_token: str
):
    """The dedupe pass copies the LONGER OCR text onto the survivor, and
    tesseract routinely emits the noise a person has just deleted - so without
    a guard, pressing 'find duplicates' silently replaces a hand-corrected
    caption with a machine reading of the same picture."""
    from app.api.admin import _merge_into

    keeper = Meme(filename="a", original_filename="a", file_size=1,
                  mime_type="image/jpeg", content_hash="a" * 64,
                  ocr_text="Short but right", text_source="human", uploader_id=1)
    loser = Meme(filename="b", original_filename="b", file_size=1,
                 mime_type="image/jpeg", content_hash="b" * 64,
                 ocr_text="A much longer pile of tesseract noise indeed truly",
                 text_source="ocr", uploader_id=1)
    _merge_into(keeper, loser)
    assert keeper.ocr_text == "Short but right"

    # And the other way round: if the LOSER is the corrected one, its text wins
    # whatever the lengths say.
    keeper2 = Meme(filename="c", original_filename="c", file_size=1,
                   mime_type="image/jpeg", content_hash="c" * 64,
                   ocr_text="A much longer pile of tesseract noise indeed truly",
                   text_source="ocr", uploader_id=1)
    loser2 = Meme(filename="d", original_filename="d", file_size=1,
                  mime_type="image/jpeg", content_hash="d" * 64,
                  ocr_text="Short but right", text_source="human", uploader_id=1)
    _merge_into(keeper2, loser2)
    assert keeper2.ocr_text == "Short but right"
    assert keeper2.text_source == "human"
