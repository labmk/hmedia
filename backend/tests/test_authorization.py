"""Authorization and input-validation regressions.

Every test here fails against the commit that introduced this file's fixes.
"""
import io
import pytest
from httpx import AsyncClient
from PIL import Image

from app import mount
from tests import hmc


def an_image(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=color).save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def test_meme_file_requires_authentication(client: AsyncClient, auth_token: str):
    """TC-AUTHZ-001: the stored image is not world-readable.

    /api/memes/{id}/file and /thumbnail were unauthenticated, so the whole
    library could be read by anyone who could reach the port by walking ids.
    """
    upload = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("a.jpg", an_image(), "image/jpeg")},
    )
    meme_id = upload.json()["id"]

    # `client._transport`, not a bare "http://test": the base_url has to
    # carry `mount.BASE` too (tests/conftest.py's `client` fixture), or this
    # second client asks for the wrong path under a mounted test run and
    # gets 404 rather than the 401 this test is checking for.
    anonymous = AsyncClient(transport=client._transport, base_url=f"http://test{mount.BASE}")
    async with anonymous as anon:
        assert (await anon.get(f"/api/memes/{meme_id}/file")).status_code == 401
        assert (await anon.get(f"/api/memes/{meme_id}/thumbnail")).status_code == 401

    ok = await client.get(
        f"/api/memes/{meme_id}/file",
        headers={"Authorization": f"Bearer {auth_token}"},
    )
    assert ok.status_code == 200


async def test_hm_access_cookie_authenticates_image_requests(client: AsyncClient, test_user: dict,
                                                              auth_token: str):
    """TC-AUTHZ-002: <img src> works without a bearer header.

    An <img> tag cannot set Authorization, which is why the image routes were
    once left open. HMC's `hm_access` cookie (Path=/, so every mounted app gets
    it) is what authenticates them now, like every other route.
    """
    upload = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("b.jpg", an_image("blue"), "image/jpeg")},
    )
    meme_id = upload.json()["id"]

    # cookie only - no Authorization header, exactly as a browser sends <img>
    hmc.sign_in(client, test_user["username"], "user")
    served = await client.get(f"/api/memes/{meme_id}/file")
    assert served.status_code == 200
    hmc.sign_out(client)
    assert (await client.get(f"/api/memes/{meme_id}/file")).status_code == 401


async def test_settings_do_not_leak_the_database_url(client: AsyncClient, auth_token: str, admin_token: str):
    """TC-AUTHZ-003: a plain user must not see the DSN or the storage layout.

    TC-2.8.2 requires a `user` to be denied system settings; GET /api/settings/
    returned database_url, upload_dir, thumbnail_dir, ocr_dir and plugins_dir to
    anyone signed in.
    """
    as_user = await client.get("/api/settings/", headers={"Authorization": f"Bearer {auth_token}"})
    assert as_user.status_code == 200
    body = as_user.json()
    for leaked in ("database_url", "upload_dir", "thumbnail_dir", "ocr_dir", "plugins_dir"):
        assert leaked not in body, f"{leaked} is visible to a non-admin"

    # Nobody's token reads them any more: the admin view went with Administration (HMC#557).
    for token in (auth_token, admin_token):
        r = await client.get("/api/settings/admin", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 404


@pytest.mark.parametrize("method,path", [
    ("get", "/api/menu/jobs"),             # app/api/menu.py
    ("get", "/api/admin/hmc/backup"),      # app/api/hmc_backup.py
    ("get", "/api/admin/backup/export"),   # app/api/portability_api.py
])
async def test_hmcs_routes_share_one_403_message(client, auth_token, admin_token, method, path):
    """TC-AUTHZ-004: every gate says the same thing, from DIFFERENT routers.

    It was one `require_admin` saying "Admin access required"; since HMC#557 no route answers an
    admin's own token differently from a person's, and the routes HMC calls as itself share
    `auth.governor`, so a person and an admin are refused alike and in the same words.
    """
    for token in (auth_token, admin_token):
        response = await getattr(client, method)(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 403
        assert response.json()["detail"] == "the governor's token is needed"


async def test_upload_filename_cannot_contain_a_path(client: AsyncClient, auth_token: str):
    """TC-AUTHZ-005: a client-chosen filename never reaches the filesystem raw.

    The stored name was f"{timestamp}_{file.filename}"; a filename with a "/"
    produced a non-existent directory component and an unhandled
    FileNotFoundError, i.e. a 500 from any client that names its own file.
    """
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("../../../../tmp/pwned.jpg", an_image("green"), "image/jpeg")},
    )
    assert response.status_code == 200
    stored = response.json()["filename"]
    assert "/" not in stored and ".." not in stored


async def test_text_fields_are_length_limited(client: AsyncClient, auth_token: str):
    """TC-AUTHZ-008: SRQ-2.9.1 length limits, which did not exist at all.

    It measured the category fields until 5.3.0 removed them. The limits that
    matter are the ones on what a person can still write into a row - the text
    on an item and what it is said to be - and an unbounded TEXT column
    reachable by any signed-in account is the same defect wherever it sits.
    """
    H = {"Authorization": f"Bearer {auth_token}"}
    up = await client.post("/api/memes/", headers=H,
                           files={"file": ("len.jpg", an_image("blue"), "image/jpeg")})
    meme_id = up.json()["id"]

    for field in ("ocr_text", "description"):
        too_long = await client.patch(f"/api/memes/{meme_id}", headers=H,
                                      json={field: "x" * 20001})
        assert too_long.status_code == 422, field
        fits = await client.patch(f"/api/memes/{meme_id}", headers=H,
                                  json={field: "x" * 20000})
        assert fits.status_code == 200, field
