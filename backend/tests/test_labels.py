"""Labels (docs/architecture.md, 6.44.0): Art and Food inside HMfoto.

hmart and hmfood became two labels of the photos profile. A label is set by a
person (one item, many items), by HMC's routing (a label hint, contract 1.48)
and filters the list, search, the histogram and the Places pins. A Food item is
read for text whatever the OCR switch. All pictures and words are synthetic.
"""
import json

import pytest
from sqlalchemy import select

from app import jobs, ocr_settings, profiles
from app.config import settings
from app.models import Job, Meme
from tests.conftest import test_session_factory
from tests.test_ocr_toggle import WORDS, reader, run_backfill, seed  # noqa: F401
from tests.test_routing import _ingest, _png, hc, hmc_identity, rt  # noqa: F401


def H(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def photos(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


@pytest.fixture
def ocr_off(monkeypatch):
    monkeypatch.setattr(ocr_settings, "enabled", lambda: False)


async def _label_of(mid):
    async with test_session_factory() as s:
        return (await s.get(Meme, mid)).label


async def test_only_photos_declares_labels():
    assert profiles.labels("photos") == ("art", "food")
    assert profiles.get("photos").ocr_labels == ("food",)
    for key in profiles.PROFILES:
        if key != "photos":
            assert profiles.labels(key) == ()


async def test_version_names_the_labels(client, photos):
    assert (await client.get("/api/version")).json()["labels"] == ["art", "food"]


async def test_patch_sets_clears_and_refuses(client, photos, ocr_off, reader, admin_user, admin_token):
    mid = await seed(1, uploader_id=admin_user["id"])
    r = await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": "art"})
    assert r.status_code == 200 and r.json()["label"] == "art" and "label" in r.json()["changed"]
    assert (await client.get(f"/api/memes/{mid}", headers=H(admin_token))).json()["label"] == "art"
    # One shelf at most: Food replaces Art.
    r = await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": "food"})
    assert r.json()["label"] == "food"
    r = await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": ""})
    assert r.json()["label"] is None
    r = await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": "memes"})
    assert r.status_code == 400 and await _label_of(mid) is None


async def test_filters_narrow_list_search_and_histogram(
        client, photos, ocr_off, reader, admin_user, admin_token):
    art = await seed(1, uploader_id=admin_user["id"], description="cat in a museum")
    food = await seed(2, uploader_id=admin_user["id"], description="cat on a plate")
    plain = await seed(3, uploader_id=admin_user["id"], description="cat on a sofa")
    for mid, label in ((art, "art"), (food, "food")):
        await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": label})

    async def listed(**params):
        r = await client.get("/api/memes/", headers=H(admin_token), params={"sort_by": "taken", **params})
        assert r.status_code == 200, r.text
        return {m["id"] for m in r.json()["memes"]}

    assert await listed() == {art, food, plain}
    assert await listed(label="art") == {art}
    assert await listed(label="food") == {food}
    assert (await client.get("/api/memes/", headers=H(admin_token), params={"label": "x"})).status_code == 400

    found = await client.get("/api/search/", headers=H(admin_token), params={"q": "cat", "label": "food"})
    assert found.status_code == 200 and [m["id"] for m in found.json()] == [food]
    assert found.json()[0]["label"] == "food"

    hist = await client.get("/api/memes/histogram", headers=H(admin_token), params={"label": "art"})
    assert hist.status_code == 200 and hist.json()["total"] == 1


async def test_bulk_labels_and_clears(client, photos, ocr_off, reader, admin_user, admin_token):
    ids = [await seed(n, uploader_id=admin_user["id"]) for n in (1, 2)]
    r = await client.post("/api/bulk/attrs", headers=H(admin_token), json={"ids": ids, "label": "art"})
    assert r.status_code == 200 and r.json()["changed"] == 2
    assert [await _label_of(i) for i in ids] == ["art", "art"]
    r = await client.post("/api/bulk/attrs", headers=H(admin_token), json={"ids": ids, "label": ""})
    assert r.json()["changed"] == 2 and [await _label_of(i) for i in ids] == [None, None]
    r = await client.post("/api/bulk/attrs", headers=H(admin_token), json={"ids": ids, "label": "nope"})
    assert r.status_code == 400


async def test_food_is_read_whatever_the_switch(client, photos, ocr_off, reader, admin_user, admin_token,
                                                monkeypatch):
    monkeypatch.setattr(jobs, "wake", lambda: None)
    art = await seed(1, uploader_id=admin_user["id"])
    food = await seed(2, uploader_id=admin_user["id"])
    async with test_session_factory() as s:
        # The switch is off: nothing is read for an unlabelled or Art item.
        assert ocr_settings.model() is None
        assert ocr_settings.model("art") is None
        assert ocr_settings.model("food") is not None
    await client.patch(f"/api/memes/{art}", headers=H(admin_token), json={"label": "art"})
    async with test_session_factory() as s:
        assert (await s.execute(select(Job))).scalars().all() == []
    await client.patch(f"/api/memes/{food}", headers=H(admin_token), json={"label": "food"})
    async with test_session_factory() as s:
        job = (await s.execute(select(Job))).scalars().one()
        assert json.loads(job.params)["label"] == "food" and job.total == 1
    await run_backfill(job.id)
    async with test_session_factory() as s:
        got, other = await s.get(Meme, food), await s.get(Meme, art)
        # The words go into the searchable text, never into the description.
        assert got.ocr_text == WORDS and got.text_source == "ocr" and got.description is None
        assert other.ocr_text is None
        assert (await s.get(Job, job.id)).state == "done"


@pytest.mark.parametrize("read, again", [("", 1), (None, 2)])
async def test_a_wordless_food_photo_is_read_once(client, photos, ocr_off, reader, admin_user, admin_token,
                                                  monkeypatch, read, again):
    """Read and wordless is done; one that could not be read stays in the queue."""
    monkeypatch.setattr(jobs, "wake", lambda: None)
    reader.return_value = read
    for number, total in ((1, 1), (2, again)):
        mid = await seed(number, uploader_id=admin_user["id"])
        await client.patch(f"/api/memes/{mid}", headers=H(admin_token), json={"label": "food"})
        async with test_session_factory() as s:
            job = (await s.execute(select(Job).order_by(Job.id.desc()).limit(1))).scalar_one()
            assert job.total == total
        await run_backfill(job.id)
    async with test_session_factory() as s:
        # A pass over everything (a new reader, the switch) still reads them.
        assert (await ocr_settings.queue_backfill(s)).total == 2


async def test_ingest_declares_and_applies_labels(client, rt, photos, ocr_off, reader):  # noqa: F811
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert hc.routing_doc_errors(doc) == []
    assert doc["ingest"]["hints"] == ["favorite", "art", "food"]
    assert doc["ingest"]["labels"] == ["art", "food"]
    r = await _ingest(client, rt, hint="art")
    assert r.status_code == 201 and "labelled" not in r.json()
    assert hc.ingest_errors(r.json(), r.json()["from"]["app"]) == []
    mid = int(r.json()["from"]["uri"].rsplit("/", 1)[1])
    assert await _label_of(mid) == "art"


async def test_a_label_hint_labels_a_duplicate_and_undo_keeps_the_photo(
        client, rt, photos, ocr_off, reader, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "wake", lambda: None)
    body = _png("blue")
    first = await _ingest(client, rt, body=body)
    uri = first.json()["from"]["uri"]
    mid = int(uri.rsplit("/", 1)[1])
    # HMC's rule files hmfoto's own photo under Food: a duplicate, labelled.
    r = await _ingest(client, rt, body=body, hint="food")
    assert r.status_code == 200 and r.json() == {**first.json(), "duplicate": True, "labelled": True}
    assert hc.ingest_errors(r.json(), r.json()["from"]["app"]) == []
    assert await _label_of(mid) == "food"
    # Labelled already: a repeat changed nothing, so it says nothing.
    again = await _ingest(client, rt, body=body, hint="food")
    assert "labelled" not in again.json()
    # The undo of a labelling takes the label off and keeps the photo.
    bad = await client.delete("/api/hm/resolve", params={"uri": uri, "hint": "memes"}, headers=rt("anna"))
    assert bad.status_code == 400
    for _ in range(2):  # already off is the same answer
        gone = await client.delete("/api/hm/resolve", params={"uri": uri, "hint": "food"}, headers=rt("anna"))
        assert gone.status_code == 204
    async with test_session_factory() as s:
        assert (await s.get(Meme, mid)).label is None
    # Anybody who sees it may label it (`may_edit`), and an undo takes off its
    # OWN label only: Food's undo leaves Art, which came later, in place.
    other = await _ingest(client, rt, sub="ben", body=body, hint="art")
    assert other.json()["labelled"] is True
    gone = await client.delete("/api/hm/resolve", params={"uri": uri, "hint": "food"}, headers=rt("ben"))
    assert gone.status_code == 204 and await _label_of(mid) == "art"
    async with test_session_factory() as s:
        assert len((await s.execute(select(Meme))).scalars().all()) == 1


async def test_views_declare_and_filter_the_label(client, rt, photos, ocr_off, reader):  # noqa: F811
    views = (await client.get("/api/hm/views", headers=rt("anna"))).json()
    entity = views["entities"][0]
    assert {"key": "label"} in entity["list"]["filters"]
    assert any(f["key"] == "label" and f["choices"] == ["art", "food"] for f in entity["fields"])
    labelled = await _ingest(client, rt, body=_png("green"), hint="art")
    await _ingest(client, rt, body=_png("white"))
    mid = labelled.json()["from"]["uri"].rsplit("/", 1)[1]
    page = await client.get("/api/hm/items", params={"label": "art"}, headers=rt("anna"))
    assert page.status_code == 200 and [i["id"] for i in page.json()["items"]] == [mid]
    assert page.json()["items"][0]["label"] == "art"
    assert (await client.get("/api/hm/items", params={"label": "x"}, headers=rt("anna"))).status_code == 400
