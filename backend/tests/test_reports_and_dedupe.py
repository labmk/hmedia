"""Reporting a meme, the inbox, and folding duplicate pictures.

The inbox and the dedupe pass are HMC's menu nodes (HMC#557): `/api/menu/reports` and
`/api/menu/dedupe/...`, the governor's token only.

The dedupe half is the one with teeth: it deletes rows and files, so what it
must never do is merge two pictures that are not the same. It merges only on a
hash of the DECODED PIXELS, which is an equality rather than a judgement — the
near-duplicates it can see but must not touch are the ones a person decides.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.api import admin
from app.models import Meme, Report
from tests import hmc
from tests.conftest import test_session_factory


def an_image(colour, size=(40, 30)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def same_pixels_different_bytes(colour, size=(40, 30)):
    """The case content-hash dedup cannot see, and the reason this exists.

    Identical pixels, a different file: a JPEG comment changes the bytes and
    therefore the SHA-256, while the decoded image is byte-for-byte the same.
    Measured on the live archive: 706 files, 706 file hashes, 145 pixel hashes.
    """
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(
        buf, format="JPEG", quality=95, comment=b"a different file")
    return buf.getvalue()


async def _upload(client, token, name, data):
    return await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (name, io.BytesIO(data), "image/jpeg")})


# ------------------------------------------------------------------ dedupe

async def test_the_same_picture_in_a_different_file_is_caught_at_upload(
    client: AsyncClient, admin_token: str
):
    a = await _upload(client, admin_token, "one.jpg", an_image((10, 90, 200)))
    assert a.status_code == 200 and not a.json().get("duplicate")

    b = await _upload(client, admin_token, "two.jpg",
                      same_pixels_different_bytes((10, 90, 200)))
    assert b.status_code == 200
    assert b.json()["duplicate"] is True, "a re-encode with new metadata was stored again"
    assert b.json()["id"] == a.json()["id"]

    async with test_session_factory() as db:
        assert len((await db.execute(select(Meme))).scalars().all()) == 1


async def test_dedupe_reports_before_it_removes(client: AsyncClient, admin_token: str):
    """A pass that would delete most of the archive must say so first."""
    h = hmc.menu_headers()
    a = await _upload(client, admin_token, "keep.jpg", an_image((1, 2, 3)))
    # Insert the twin directly: the upload route now refuses it, which is the
    # point - this is the backlog of rows that arrived BEFORE it did.
    async with test_session_factory() as db:
        row = (await db.execute(select(Meme))).scalar_one()
        twin = Meme(filename="t.jpg", original_filename="t.jpg", file_size=1,
                    mime_type="image/jpeg", content_hash="deadbeef" * 8,
                    pixel_hash=row.pixel_hash, uploader_id=row.uploader_id)
        db.add(twin)
        await db.commit()

    # Exact numbers from the operation itself; the menu route's words are asserted below.
    async with test_session_factory() as db:
        me = await admin.actor(db, "admin")
        preview = await admin.dedupe_memes(admin.DedupeRequest(apply=False), db, me)
    assert preview["applied"] is False
    assert preview["would_remove"] == 1 and preview["groups"] == 1

    check = await client.post("/api/menu/dedupe/check", headers=h)
    assert check.status_code == 200, check.text
    assert check.json() == {"ok": True, "message": "1 duplicates in 1 groups would go."}

    async with test_session_factory() as db:
        assert len((await db.execute(select(Meme))).scalars().all()) == 2, \
            "the preview removed something"

    done = await client.post("/api/menu/dedupe/apply", headers=h, json={"confirm": "dedupe"})
    assert done.status_code == 200, done.text
    assert done.json() == {"ok": True, "message": "1 duplicates merged in 1 groups."}
    async with test_session_factory() as db:
        left = (await db.execute(select(Meme))).scalars().all()
    assert [m.id for m in left] == [a.json()["id"]], "the wrong copy survived"


async def test_dedupe_keeps_what_the_loser_knew(client: AsyncClient, admin_token: str):
    """A duplicate is not always the poorer row - it may be the tagged one."""
    h = hmc.menu_headers()
    await _upload(client, admin_token, "keep.jpg", an_image((9, 9, 9)))
    async with test_session_factory() as db:
        row = (await db.execute(select(Meme))).scalar_one()
        row.ocr_text = "short"
        twin = Meme(filename="t.jpg", original_filename="t.jpg", file_size=1,
                    mime_type="image/jpeg", content_hash="feedface" * 8,
                    pixel_hash=row.pixel_hash, uploader_id=row.uploader_id,
                    ocr_text="a much longer reading of the same picture",
                    is_hidden=True)
        db.add(twin)
        await db.commit()

    r = await client.post("/api/menu/dedupe/apply", headers=h, json={"confirm": "dedupe"})
    assert r.status_code == 200, r.text
    async with test_session_factory() as db:
        survivor = (await db.execute(select(Meme))).scalar_one()
    assert survivor.ocr_text.startswith("a much longer"), "the better OCR was dropped"
    assert survivor.is_hidden is True, "a hidden copy was merged into a visible one"


async def test_dedupe_leaves_different_pictures_alone(client: AsyncClient, admin_token: str):
    h = hmc.menu_headers()
    await _upload(client, admin_token, "a.jpg", an_image((200, 10, 10)))
    await _upload(client, admin_token, "b.jpg", an_image((10, 200, 10)))
    r = await client.post("/api/menu/dedupe/apply", headers=h, json={"confirm": "dedupe"})
    assert r.json() == {"ok": True, "message": "0 duplicates merged in 0 groups."}
    async with test_session_factory() as db:
        assert len((await db.execute(select(Meme))).scalars().all()) == 2


async def test_dedupe_is_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """HMC has checked the person is its admin; a person's or an admin's own token is not the
    governor's, and the old admin route is gone."""
    for route in ("check", "apply"):
        for tok in (auth_token, admin_token):
            r = await client.post(f"/api/menu/dedupe/{route}",
                                  headers={"Authorization": f"Bearer {tok}"},
                                  json={"confirm": "dedupe"})
            assert r.status_code == 403, (route, r.text)
    gone = await client.post("/api/admin/memes/dedupe", headers=hmc.menu_headers(),
                             json={"apply": True})
    assert gone.status_code in (404, 405)


# ----------------------------------------------------------------- reports

async def test_a_reader_can_report_and_an_admin_sees_it(
    client: AsyncClient, admin_token: str, auth_token: str
):
    up = await _upload(client, admin_token, "wrong.jpg", an_image((30, 30, 30)))
    mid = up.json()["id"]

    r = await client.post(f"/api/memes/{mid}/report",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          json={"body": "this one is upside down"})
    assert r.status_code == 200, r.text

    inbox = (await client.get("/api/menu/reports", headers=hmc.menu_headers())).json()["items"]
    assert len(inbox) == 1
    assert inbox[0]["title"] == "wrong.jpg"
    assert inbox[0]["facts"]["state"] == "open"
    assert inbox[0]["facts"]["report"] == "this one is upside down"
    assert inbox[0]["facts"]["item"] == f"#meme/{mid}"
    assert inbox[0]["facts"]["by"] == "testuser"


async def test_the_inbox_is_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str
):
    for tok in (auth_token, admin_token):
        r = await client.get("/api/menu/reports", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403
    assert (await client.get("/api/admin/reports", headers=hmc.menu_headers())).status_code in (404, 405)


async def test_a_report_survives_the_meme_being_deleted(
    client: AsyncClient, admin_token: str
):
    """The likeliest outcome of acting on a report is that the picture goes.

    A foreign key with a cascade would then remove exactly the reports that led
    to the deletion, which is the record you would want afterwards.
    """
    h = {"Authorization": f"Bearer {admin_token}"}
    mid = (await _upload(client, admin_token, "doomed.jpg", an_image((5, 5, 5)))).json()["id"]
    await client.post(f"/api/memes/{mid}/report", headers=h, json={"body": "take it down"})
    assert (await client.delete(f"/api/memes/{mid}", headers=h)).status_code == 200

    inbox = (await client.get("/api/menu/reports", headers=hmc.menu_headers())).json()["items"]
    assert len(inbox) == 1 and inbox[0]["facts"]["state"] == "open"
    assert inbox[0]["facts"]["report"] == "take it down"
    assert inbox[0]["title"] == "doomed.jpg"


async def test_reporting_a_meme_you_cannot_see_is_a_404(
    client: AsyncClient, admin_token: str, auth_token: str
):
    """Otherwise the route is a way to ask "does meme 412 exist", one id at a
    time, about pictures that were deliberately hidden."""
    mid = (await _upload(client, admin_token, "hidden.jpg", an_image((7, 7, 7)))).json()["id"]
    hid = await client.post("/api/menu/items", headers=hmc.menu_headers(),
                            json={"ids": [str(mid)], "action": "hide"})
    assert hid.status_code == 200, hid.text
    r = await client.post(f"/api/memes/{mid}/report",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          json={"body": "hello"})
    assert r.status_code == 404


async def test_resolve_toggles(client: AsyncClient, admin_token: str, auth_token: str):
    h = hmc.menu_headers()
    mid = (await _upload(client, admin_token, "x.jpg", an_image((4, 4, 4)))).json()["id"]
    await client.post(f"/api/memes/{mid}/report",
                      headers={"Authorization": f"Bearer {auth_token}"}, json={"body": "hm"})
    async with test_session_factory() as db:
        rid = (await db.execute(select(Report))).scalar_one().id
    assert (await client.post(f"/api/menu/reports/{rid}/resolve", headers=h)).json() == \
        {"ok": True, "message": "Resolved."}
    listed = (await client.get("/api/menu/reports", headers=h)).json()["items"]
    assert listed[0]["facts"]["state"] == "resolved"
    assert (await client.post(f"/api/menu/reports/{rid}/resolve", headers=h)).json() == \
        {"ok": True, "message": "Open again."}


async def test_duplicates_is_one_page_and_checks_every_night(client: AsyncClient, admin_user: dict):
    """Duplicates: the last check and the schedule as facts; Check, Merge and the schedule as
    commands on it; the night's check runs once a day after its time and changes nothing."""
    from datetime import datetime

    from app import dedupe
    h = hmc.menu_headers()
    menu_ = (await client.get("/api/menu", headers=h)).json()["children"]
    node = next(n for n in menu_ if n["id"] == "dedupe")
    assert node["kind"] == "facts" and [c["id"] for c in node["commands"]] == ["check", "apply", "schedule"]
    assert (await client.get("/api/menu/dedupe", headers=h)).json()["values"] == {
        "last": "never", "schedule": "every night at 03:30, counting only"}

    bad = await client.put("/api/menu/dedupe/schedule", headers=h, json={"nightly": True, "at": "25:00"})
    assert bad.status_code == 400
    ok = await client.put("/api/menu/dedupe/schedule", headers=h, json={"nightly": True, "at": "02:00", "merge": False})
    assert ok.status_code == 200, ok.text

    assert await dedupe.tick(datetime(2026, 12, 21, 1, 59)) is None          # before its time
    ran = await dedupe.tick(datetime(2026, 12, 21, 2, 5))
    assert ran is not None and ran["applied"] is False
    assert await dedupe.tick(datetime(2026, 12, 21, 23, 0)) is None          # once a night
    assert await dedupe.tick(datetime(2026, 12, 22, 2, 1)) is not None
    facts = (await client.get("/api/menu/dedupe", headers=h)).json()["values"]
    assert facts["last"] != "never" and facts["schedule"] == "every night at 02:00, counting only"

    await client.put("/api/menu/dedupe/schedule", headers=h, json={"nightly": False, "at": "02:00"})
    assert await dedupe.tick(datetime(2026, 12, 23, 3, 0)) is None
    assert (await client.get("/api/menu/dedupe", headers=h)).json()["values"]["schedule"] == "off"
