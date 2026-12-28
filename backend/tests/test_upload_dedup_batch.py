"""Deduplication and the batch upload path.

Both were listed as untested in the pre-1.2.0 `todo.md` (now `CHANGELOG.md`),
and the batch route was a near-verbatim copy of the single-upload handler that
had already drifted: it silently dropped one of the form fields the single
route took, so what a person chose there was discarded with no error and no
way to tell from the response. These tests pin the two paths to the same
behaviour so a future copy cannot reintroduce the divergence quietly.

Covers TC-2.1.1 (upload), TC-DEDUP-001..004, TC-BATCH-001..004.
"""
import io
import json

import pytest
from httpx import AsyncClient
from PIL import Image


def image_bytes(color="red", fmt="JPEG", size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format=fmt)
    return buf.getvalue()


def upload_file(data: bytes, name="test.jpg", mime="image/jpeg"):
    return {"file": (name, io.BytesIO(data), mime)}


# --------------------------------------------------------------------------
# Deduplication
# --------------------------------------------------------------------------

async def test_dedup_same_bytes_returns_existing(client: AsyncClient, auth_token: str):
    """TC-DEDUP-001: identical content is stored once and reported as a duplicate."""
    data = image_bytes("red")
    h = {"Authorization": f"Bearer {auth_token}"}

    first = await client.post("/api/memes/", headers=h, files=upload_file(data))
    assert first.status_code == 200
    assert first.json().get("duplicate") is not True

    second = await client.post("/api/memes/", headers=h, files=upload_file(data, "other-name.jpg"))
    assert second.status_code == 200
    body = second.json()
    assert body["duplicate"] is True
    # Same row, not a second one - a different FILENAME must not defeat it.
    assert body["id"] == first.json()["id"]

    listing = await client.get("/api/memes/", headers=h)
    assert len(listing.json()["memes"]) == 1


async def test_dedup_different_bytes_are_separate(client: AsyncClient, auth_token: str):
    """TC-DEDUP-002: different content is not collapsed."""
    h = {"Authorization": f"Bearer {auth_token}"}
    a = await client.post("/api/memes/", headers=h, files=upload_file(image_bytes("red")))
    b = await client.post("/api/memes/", headers=h, files=upload_file(image_bytes("blue")))
    assert a.json()["id"] != b.json()["id"]
    assert b.json().get("duplicate") is not True


async def test_dedup_is_cross_user(client: AsyncClient, auth_token: str, admin_token: str):
    """TC-DEDUP-003: the hash is a property of the ARCHIVE, not of the uploader.

    Two people sending the same picture must not produce two rows - that is the
    whole point of storing a content hash rather than a per-user one.
    """
    data = image_bytes("green")
    first = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {auth_token}"}, files=upload_file(data)
    )
    second = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {admin_token}"}, files=upload_file(data)
    )
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == first.json()["id"]


async def test_dedup_applies_in_batch_too(client: AsyncClient, auth_token: str):
    """TC-DEDUP-004: the batch path dedupes on the same hash, within one request."""
    data = image_bytes("purple")
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[
            ("files", ("a.jpg", io.BytesIO(data), "image/jpeg")),
            ("files", ("b.jpg", io.BytesIO(data), "image/jpeg")),
        ],
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    statuses = [r.get("status") for r in results]
    assert statuses.count("ok") == 1
    assert statuses.count("duplicate") == 1

    listing = await client.get("/api/memes/", headers=h)
    assert len(listing.json()["memes"]) == 1


# --------------------------------------------------------------------------
# Batch upload
# --------------------------------------------------------------------------

async def test_batch_uploads_every_file(client: AsyncClient, auth_token: str):
    """TC-BATCH-001: each file in the batch becomes its own meme."""
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[
            ("files", (f"{c}.jpg", io.BytesIO(image_bytes(c)), "image/jpeg"))
            for c in ("red", "blue", "green")
        ],
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] == 3
    assert body["errors"] == 0
    assert len((await client.get("/api/memes/", headers=h)).json()["memes"]) == 3


async def test_batch_one_bad_file_does_not_lose_the_others(client: AsyncClient, auth_token: str):
    """TC-BATCH-002: a rejected file is named, and the rest still land.

    The point of a per-file result list is that a nineteen-photo upload whose
    fourth file is a PDF still stores the other eighteen.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[
            ("files", ("good1.jpg", io.BytesIO(image_bytes("red")), "image/jpeg")),
            ("files", ("notes.pdf", io.BytesIO(b"%PDF-1.4 not an image"), "application/pdf")),
            ("files", ("good2.jpg", io.BytesIO(image_bytes("blue")), "image/jpeg")),
        ],
    )
    body = resp.json()
    assert body["ok"] == 2
    assert body["errors"] == 1
    failed = [r for r in body["results"] if "error" in r]
    assert len(failed) == 1
    assert failed[0]["filename"] == "notes.pdf"
    assert len((await client.get("/api/memes/", headers=h)).json()["memes"]) == 2


async def test_batch_lying_extension_is_rejected(client: AsyncClient, auth_token: str):
    """TC-BATCH-003: an extension is a claim; the header is the evidence."""
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[("files", ("payload.jpg", io.BytesIO(b"MZ\x90\x00 not an image"), "image/jpeg"))],
    )
    body = resp.json()
    assert body["ok"] == 0
    assert "not a valid image" in body["results"][0]["error"].lower()


async def test_batch_honours_the_picked_date(client: AsyncClient, auth_token: str):
    """TC-BATCH-004: what the person chose on the form is applied.

    THE regression shape this file exists for. The batch route once took no
    `category_ids` at all, so a selection made before dropping in several files
    was silently dropped; categories went in 5.3.0 and the shape did not. The
    date is now the field both routes take and the one where losing it is worst
    - an undated import files twenty years of memes under this afternoon.
    """
    h = {"Authorization": f"Bearer {auth_token}"}

    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[("files", ("a.jpg", io.BytesIO(image_bytes("orange")), "image/jpeg"))],
        data={"year": "2019"},
    )
    assert resp.json()["ok"] == 1
    meme_id = resp.json()["results"][0]["id"]

    detail = await client.get(f"/api/memes/{meme_id}", headers=h)
    assert detail.json()["file_created_at"].startswith("2019-01-01")


async def test_batch_and_single_agree(client: AsyncClient, auth_token: str):
    """TC-BATCH-005: the two routes give the same answer for the same input.

    Both go through `_store_upload`. This asserts the property directly, so a
    future divergence fails here rather than being discovered in production.
    """
    h = {"Authorization": f"Bearer {auth_token}"}

    single = await client.post(
        "/api/memes/",
        headers=h,
        files=upload_file(image_bytes("yellow")),
        data={"year": "2021", "month": "3"},
    )
    batch = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[("files", ("b.jpg", io.BytesIO(image_bytes("black")), "image/jpeg"))],
        data={"year": "2021", "month": "3"},
    )

    a = (await client.get(f"/api/memes/{single.json()['id']}", headers=h)).json()
    b = (await client.get(f"/api/memes/{batch.json()['results'][0]['id']}", headers=h)).json()

    assert a["file_created_at"][:10] == b["file_created_at"][:10] == "2021-03-01"
    assert a["source"] == b["source"]


async def test_batch_rejects_over_100_files(client: AsyncClient, auth_token: str):
    """TC-BATCH-006: the documented ceiling is enforced."""
    h = {"Authorization": f"Bearer {auth_token}"}
    tiny = image_bytes(size=(4, 4))
    resp = await client.post(
        "/api/memes/batch",
        headers=h,
        files=[("files", (f"{i}.jpg", io.BytesIO(tiny), "image/jpeg")) for i in range(101)],
    )
    assert resp.status_code == 400
    assert "100" in resp.json()["detail"]
