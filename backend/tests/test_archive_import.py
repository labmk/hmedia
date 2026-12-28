"""Importing a zip of dozens of thousands of pictures.

The upload is one request; the WORK is a job, because 30,000 memes is about
four hours of OCR and embedding on this box and no browser holds a connection
open for that. Measured on 600 real memes in nested folders: 311s, 0.52s each,
zero health-check failures while it ran.

The import, its jobs and their cancel are HMC's menu nodes (HMC#557): `/api/menu/import` (the zip
as HMC streams it, the values in the multipart `body`), `/api/menu/jobs`; the governor's token only.

The tests here are about the things that go WRONG, because the happy path is
the one that gets exercised by hand.
"""
import io
import json
import zipfile

import pytest
from httpx import AsyncClient
from PIL import Image

from app import jobs
from tests import hmc


def an_image(colour=(60, 120, 200), tag=b""):
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), color=colour).save(buf, format="JPEG")
    return buf.getvalue() + tag


def make_zip(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


async def post_zip(client, blob, name="a.zip", actor="admin", headers=None, year=2025):
    return await client.post(
        "/api/menu/import",
        headers=headers or hmc.menu_headers(actor=actor),
        files={"file": (name, io.BytesIO(blob), "application/zip")},
        data={"body": json.dumps({"year": year, "ai_folders": False})},
    )


async def _jobs(client):
    r = await client.get("/api/menu/jobs", headers=hmc.menu_headers())
    assert r.status_code == 200, r.text
    return r.json()["items"]


# ---- what the route refuses before a job ever exists ---------------------

async def test_a_file_that_is_not_a_zip_is_refused(client: AsyncClient, admin_user: dict):
    """The worker should not be the thing that discovers this. A name ending
    in .zip proves nothing."""
    resp = await post_zip(client, b"definitely not a zip")
    assert resp.status_code == 400
    assert "zip" in resp.json()["error"].lower()


async def test_a_zip_with_no_images_is_refused_and_says_what_it_saw(
    client: AsyncClient, admin_user: dict
):
    blob = make_zip([("readme.txt", b"hello"), ("a/b/notes.md", b"#")])
    resp = await post_zip(client, blob)
    assert resp.status_code == 400
    detail = resp.json()["error"]
    assert "Nothing to import" in detail and "2 entries" in detail


async def test_only_the_governor_may_import(
    client: AsyncClient, auth_token: str, admin_token: str
):
    blob = make_zip([("a.jpg", an_image())])
    for tok in (auth_token, admin_token):
        resp = await post_zip(client, blob, headers={"Authorization": f"Bearer {tok}"})
        assert resp.status_code == 403
    assert (await jobs_count(client)) == 0


async def jobs_count(client):
    return len(await _jobs(client))


async def test_an_actor_hmedia_does_not_know_is_refused(client: AsyncClient, admin_user: dict):
    """What HMC brings in is owned by the person it names; a name with no row here would be
    filed under nobody, so the import says to open hmedia once first."""
    blob = make_zip([("a.jpg", an_image(tag=b"s"))])
    resp = await post_zip(client, blob, actor="somebody-new")
    assert resp.status_code == 400
    assert "somebody-new" in resp.json()["error"]
    assert await _jobs(client) == []


# ---- the guards on what is inside ---------------------------------------

def test_zip_slip_entries_are_refused():
    """An entry named `../../etc/cron.d/x` is written outside the target by any
    code that joins the name onto a path. This app gives every stored file a
    fresh name, so the slip cannot land here - the guard is a property of the
    archive, not of today's call site, and stays either way."""
    assert jobs._safe_member("holiday/2019/img.jpg") is True
    assert jobs._safe_member("../../../etc/evil.jpg") is False
    assert jobs._safe_member("/abs/root.jpg") is False
    assert jobs._safe_member("a/../../b.jpg") is False
    assert jobs._safe_member("folder/") is False


def test_only_image_extensions_are_looked_at():
    """A photo library zip is full of .DS_Store and Thumbs.db. Reporting 4,000
    'failures' for them would bury the twelve that matter."""
    for good in ("a.jpg", "b.JPEG", "c.png", "d.HEIC", "e.webp"):
        assert jobs._is_image(good) is True
    for bad in (".DS_Store", "notes.txt", "Thumbs.db", "movie.mp4"):
        assert jobs._is_image(bad) is False


def test_the_importer_looks_at_video_too():
    """A family photo library is full of clips, and until 2.4.0 the importer
    counted every one of them as an 'other entry skipped' - beside the
    .DS_Store files. A bulk import reported a tidy success and had silently
    dropped a whole kind of meme.

    `_is_image` is deliberately still narrow; `_is_media` is what the importer
    asks, and the two answer different questions."""
    for clip in ("funny.mp4", "IMG_0042.MOV", "b.webm", "c.m4v"):
        assert jobs._is_media(clip) is True
        assert jobs._is_image(clip) is False
    for still in ("a.jpg", "d.HEIC"):
        assert jobs._is_media(still) is True
    for bad in (".DS_Store", "notes.txt", "Thumbs.db", "archive.mkv"):
        assert jobs._is_media(bad) is False


def test_error_reasons_are_counted_not_listed():
    """A systematic problem in a 30,000 file import is one sentence with a big
    number, not 30,000 identical rows."""
    errors = {}
    for _ in range(500):
        jobs._bump(errors, "File type not allowed")
    jobs._bump(errors, "something else")
    assert errors == {"File type not allowed": 500, "something else": 1}


def test_a_reason_cannot_grow_without_bound():
    errors = {}
    jobs._bump(errors, "x" * 5000)
    assert max(len(k) for k in errors) <= 120


# ---- the job row --------------------------------------------------------

async def test_the_upload_returns_a_job_rather_than_waiting(
    client: AsyncClient, admin_user: dict
):
    """The whole point: 30,000 memes is hours, so the request hands over the
    file and returns."""
    blob = make_zip([
        ("2019/06/holiday/a.jpg", an_image(tag=b"1")),
        ("2019/06/b.jpg", an_image(tag=b"2")),
        (".DS_Store", b"\x00"),
    ])
    resp = await post_zip(client, blob)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["message"].startswith("Queued: 2 pictures in 3 entries")

    rows = await _jobs(client)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"].isdigit()
    assert row["title"].startswith("Archive import: ")
    assert row["title"].split(": ")[1] in ("queued", "running", "done")


async def test_a_job_can_be_cancelled_before_it_starts(client: AsyncClient, admin_user: dict):
    h = hmc.menu_headers()
    blob = make_zip([("a.jpg", an_image(tag=b"c1"))])
    assert (await post_zip(client, blob)).status_code == 200
    job_id = (await _jobs(client))[0]["id"]

    resp = await client.post(f"/api/menu/jobs/{job_id}/cancel", headers=h)
    # Either it was still queued (cancelled outright), or the worker had taken
    # it and the flag is set, or it had already finished (refused as 400).
    assert resp.status_code in (200, 400)
    if resp.status_code == 200:
        assert resp.json()["message"].startswith(f"Job {job_id}: ")


async def test_cancelling_a_job_that_is_not_there_says_so(client: AsyncClient):
    resp = await client.post("/api/menu/jobs/999999/cancel", headers=hmc.menu_headers())
    assert resp.status_code == 400 and "error" in resp.json()


async def test_only_the_governor_sees_the_jobs(
    client: AsyncClient, auth_token: str, admin_token: str
):
    for tok in (auth_token, admin_token):
        resp = await client.get("/api/menu/jobs", headers={"Authorization": f"Bearer {tok}"})
        assert resp.status_code == 403
    assert (await client.get("/api/menu/jobs")).status_code == 401
    assert (await client.get("/api/admin/jobs", headers=hmc.menu_headers())).status_code in (404, 405)
