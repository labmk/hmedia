"""The review screen's server side (hmedia#289, the retired photo-correction plan part 3): before and
after around one finding, the text-in-region review flag, the thumbnail and the view URLs that
follow an accepted correction, and the module only a photo archive has."""
import io

import numpy as np
import pytest
from PIL import Image

cv2 = pytest.importorskip("cv2")

from app import ppocr, storage  # noqa: E402
from app.config import settings  # noqa: E402
from tests.test_correction import DUST, add_dust, scene  # noqa: E402
from tests.test_corrections_store import h, jpeg, photos, proposed, run, upload, row  # noqa: E402,F401


def png(content):
    return np.asarray(Image.open(io.BytesIO(content)).convert("RGB")).astype(int)


async def test_preview_before_and_after_differ_only_on_the_finding(client, auth_token):
    mid = await upload(client, auth_token, "dusty.jpg", jpeg(add_dust(scene(1), DUST)))
    await run(client, auth_token, ids=[mid])
    item = (await proposed(client, auth_token))[0]
    before = await client.get(f"/api/corrections/{item['id']}/preview", headers=h(auth_token))
    after = await client.get(f"/api/corrections/{item['id']}/preview?side=after", headers=h(auth_token))
    assert before.status_code == after.status_code == 200
    a, b = png(before.content), png(after.content)
    assert a.shape == b.shape and a.shape[0] == a.shape[1] >= 160
    changed = np.abs(a - b).sum(-1) > 0
    assert changed.any() and changed.mean() < 0.2
    assert (await client.get(f"/api/corrections/{item['id']}/preview?side=x", headers=h(auth_token))).status_code == 422


async def test_text_in_the_region_needs_review(client, auth_token, monkeypatch):
    monkeypatch.setattr(ppocr, "has_text", lambda rgb: True)
    mid = await upload(client, auth_token, "dusty.jpg", jpeg(add_dust(scene(1), DUST)))
    await run(client, auth_token, ids=[mid])
    items = await proposed(client, auth_token)
    assert items and all(i["review"] for i in items)
    r = await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    assert r.json()["accepted"] == 0


async def test_thumbnail_and_view_urls_follow_the_shown_picture(client, auth_token):
    mid = await upload(client, auth_token, "dusty.jpg", jpeg(add_dust(scene(1), DUST)))
    thumb = lambda: client.get(f"/api/memes/{mid}/thumbnail", headers=h(auth_token))  # noqa: E731
    first = (await thumb()).content
    meme = await row(mid)
    assert meme.corrected_hash is None
    await run(client, auth_token, ids=[mid])
    await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    assert (await thumb()).content != first
    one = (await client.get(f"/api/memes/{mid}", headers=h(auth_token))).json()
    assert one["corrected"] == (await row(mid)).corrected_hash[:12]
    await client.post(f"/api/corrections/memes/{mid}/revert", headers=h(auth_token))
    assert (await thumb()).content == first
    assert (await client.get(f"/api/memes/{mid}", headers=h(auth_token))).json()["corrected"] is None


async def test_a_meme_archive_has_no_correction(client, auth_token, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get("/api/corrections", headers=h(auth_token))).status_code == 404
