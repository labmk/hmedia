"""Photo correction stored and run, end to end (hmedia#289, the retired photo-correction plan part 2).

The issue's verify: on invented photos with added dust a run proposes corrections for the defect
pictures only; pixels outside each mask equal the original; accepting makes a corrected version
and reverting restores the original. Pictures are the engine tests' invented scenes.
"""
import asyncio
import hashlib
import io

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

cv2 = pytest.importorskip("cv2")

from app import corrections, inpaint, jobs, storage  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import Face, Meme  # noqa: E402
from tests.conftest import test_session_factory  # noqa: E402
from tests.test_correction import DUST, add_dust, add_glare, scene  # noqa: E402


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    """Correction is a module of the photo profile only."""
    monkeypatch.setattr(settings, "PROFILE", "photos")


def jpeg(rgb, orientation=None):
    buf = io.BytesIO()
    im = Image.fromarray(rgb)
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        im.save(buf, format="JPEG", quality=97, exif=exif.tobytes())
    else:
        im.save(buf, format="JPEG", quality=97)
    return buf.getvalue()


def h(token):
    return {"Authorization": f"Bearer {token}"}


async def upload(client, token, name, data):
    r = await client.post("/api/memes/", headers=h(token), files={"file": (name, io.BytesIO(data), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def run(client, token, **body):
    r = await client.post("/api/corrections/runs", headers=h(token), json=body)
    assert r.status_code == 200, r.text
    job_id = r.json()["job"]["id"]
    await asyncio.wait_for(jobs._run_correction(job_id), timeout=60)
    return job_id


async def proposed(client, token, **params):
    r = await client.get("/api/corrections", headers=h(token), params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def row(mid):
    async with test_session_factory() as db:
        return await db.get(Meme, mid)


async def test_run_accept_revert(client, auth_token):
    dusty = await upload(client, auth_token, "dusty.jpg", jpeg(add_dust(scene(1), DUST)))
    clean = await upload(client, auth_token, "clean.jpg", jpeg(scene(2)))
    original = await row(dusty)
    original_bytes = open(storage.meme_file(original, settings.UPLOAD_DIR), "rb").read()

    job_id = await run(client, auth_token, ids=[dusty, clean])
    r = await client.get(f"/api/corrections/runs/{job_id}", headers=h(auth_token))
    assert r.json()["job"]["state"] == "done"
    items = await proposed(client, auth_token)
    assert items and {i["meme_id"] for i in items} == {dusty}
    for x, y, *_ in DUST:
        assert any(i["box"]["x"] <= x < i["box"]["x"] + i["box"]["w"]
                   and i["box"]["y"] <= y < i["box"]["y"] + i["box"]["h"] for i in items)

    r = await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    assert r.json() == {"accepted": len(items), "photos": 1}
    meme = await row(dusty)
    assert meme.corrected_hash and meme.content_hash == original.content_hash
    r = await client.get(f"/api/corrections/memes/{dusty}/corrected", headers=h(auth_token))
    assert r.status_code == 200 and hashlib.sha256(r.content).hexdigest() == meme.corrected_hash
    corrected_bytes = r.content
    # Below the rendition floor the view serves the file itself: the corrected one, not the original.
    view = await client.get(f"/api/memes/{dusty}/view?size=display", headers=h(auth_token))
    assert view.content == corrected_bytes
    fixed = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"))
    shown, _ = corrections.load(meme)
    inside = np.zeros(shown.shape[:2], bool)
    for i in items:
        m = corrections.mask_from((await client.get(f"/api/corrections/{i['id']}/mask", headers=h(auth_token))).content)
        b = i["box"]
        inside[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]] |= m
    assert np.array_equal(fixed[~inside], shown[~inside])
    assert not np.array_equal(fixed[inside], shown[inside])

    r = await client.post(f"/api/corrections/memes/{dusty}/revert", headers=h(auth_token))
    assert r.json()["reverted"] == len(items)
    meme = await row(dusty)
    assert meme.corrected_hash is None and meme.content_hash == original.content_hash
    assert open(storage.meme_file(meme, settings.UPLOAD_DIR), "rb").read() == original_bytes
    assert (await client.get(f"/api/corrections/memes/{dusty}/corrected", headers=h(auth_token))).status_code == 404
    assert (await client.get(f"/api/memes/{dusty}/view?size=display", headers=h(auth_token))).content == original_bytes

    # A rerun proposes nothing already decided (here: reverted counts as decided).
    await run(client, auth_token, ids=[dusty])
    assert await proposed(client, auth_token) == []


async def test_rejected_stays_rejected_and_face_needs_review(client, auth_token, test_user):
    mid = await upload(client, auth_token, "a.jpg", jpeg(add_dust(scene(3), DUST)))
    async with test_session_factory() as db:
        # A face box over the first spot, as fractions of the shown picture x 10000.
        x, y = DUST[0][0], DUST[0][1]
        db.add(Face(meme_id=mid, x=int((x - 40) / 1600 * 10000), y=int((y - 40) / 1200 * 10000),
                    w=int(80 / 1600 * 10000), h=int(80 / 1200 * 10000), score=0.9,
                    embedding=b"\0", model="test"))
        await db.commit()
    await run(client, auth_token, ids=[mid])
    items = await proposed(client, auth_token)
    flagged = [i for i in items if i["review"]]
    assert len(flagged) == 1
    others = [i for i in items if not i["review"]]
    await client.post(f"/api/corrections/{others[0]['id']}/reject", headers=h(auth_token))
    r = await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    assert r.json()["accepted"] == len(others) - 1          # neither the flagged nor the rejected
    left = await proposed(client, auth_token)
    assert [i["id"] for i in left] == [flagged[0]["id"]]

    await run(client, auth_token, ids=[mid])
    after = await proposed(client, auth_token)
    assert len(after) == 1 and after[0]["review"]           # the rejected one did not come back


async def test_exif_orientation_is_the_shown_frame(client, auth_token):
    shown = add_dust(scene(1), DUST)
    stored = np.ascontiguousarray(np.rot90(shown, 1))       # orientation 6 rotates it back
    mid = await upload(client, auth_token, "rot.jpg", jpeg(stored, orientation=6))
    await run(client, auth_token, ids=[mid])
    items = await proposed(client, auth_token)
    for x, y, *_ in DUST:
        assert any(i["box"]["x"] <= x < i["box"]["x"] + i["box"]["w"]
                   and i["box"]["y"] <= y < i["box"]["y"] + i["box"]["h"] for i in items)
    await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    r = await client.get(f"/api/corrections/memes/{mid}/corrected", headers=h(auth_token))
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (1600, 1200) and im.getexif().get(0x0112, 1) == 1


async def test_only_the_owner_or_an_admin(client, auth_token, admin_token):
    mid = await upload(client, admin_token, "admins.jpg", jpeg(add_dust(scene(1), DUST)))
    r = await client.post("/api/corrections/runs", headers=h(auth_token), json={"ids": [mid]})
    assert r.json()["job"]["total"] == 0
    await run(client, admin_token, ids=[mid])
    cid = (await proposed(client, admin_token))[0]["id"]
    assert await proposed(client, auth_token) == []
    assert (await client.post(f"/api/corrections/{cid}/accept", headers=h(auth_token))).status_code == 404
    assert (await client.post(f"/api/corrections/memes/{mid}/revert", headers=h(auth_token))).status_code == 404


async def test_glare_patch_is_made_once_and_never_bulk_accepted(client, auth_token, monkeypatch):
    """Glare (plan part 4): the job makes the fill once and stores it; preview and accept use the
    stored fill with no model; "accept all" leaves glare to a person. A stand-in replaces LaMa
    (not in CI); the real model is measured in the retired photo-correction plan."""
    calls = []

    def fill(rgb, f):
        calls.append(f.kind)
        return np.full((f.h, f.w, 3), (10, 200, 30), np.uint8)

    monkeypatch.setattr(inpaint, "glare", fill)
    mid = await upload(client, auth_token, "glare.jpg", jpeg(add_glare(scene(6), 900, 450, 40)))
    await run(client, auth_token, ids=[mid], kinds=["glare"])
    items = await proposed(client, auth_token)
    assert [i["kind"] for i in items] == ["glare"] and items[0]["correctable"] and calls == ["glare"]

    r = await client.post("/api/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    assert r.json() == {"accepted": 0, "photos": 0}
    assert await proposed(client, auth_token) == items

    monkeypatch.setattr(inpaint, "glare", lambda *a: pytest.fail("the model ran outside the job"))
    after = await client.get(f"/api/corrections/{items[0]['id']}/preview?side=after", headers=h(auth_token))
    assert after.status_code == 200
    r = await client.post(f"/api/corrections/{items[0]['id']}/accept", headers=h(auth_token))
    assert r.status_code == 200, r.text
    meme = await row(mid)
    fixed = np.asarray(Image.open(corrections.path(meme)).convert("RGB"))
    shown, _ = corrections.load(meme)
    b = items[0]["box"]
    m = corrections.mask_from((await client.get(f"/api/corrections/{items[0]['id']}/mask", headers=h(auth_token))).content)
    inside = np.zeros(shown.shape[:2], bool)
    inside[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]] = m
    assert (fixed[inside] == (10, 200, 30)).all()
    assert np.array_equal(fixed[~inside], shown[~inside])


async def test_glare_without_the_model_is_found_not_corrected(client, auth_token, monkeypatch):
    monkeypatch.setattr(inpaint, "model_path", lambda: "/nonexistent/lama_fp32.onnx")
    mid = await upload(client, auth_token, "glare.jpg", jpeg(add_glare(scene(6), 900, 450, 40)))
    r = await client.get("/api/corrections", headers=h(auth_token))
    assert r.json()["glare"] is False
    await run(client, auth_token, ids=[mid], kinds=["glare"])
    items = await proposed(client, auth_token)
    assert [(i["kind"], i["correctable"]) for i in items] == [("glare", False)]
