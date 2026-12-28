import io

import pytest
from httpx import AsyncClient

from app.config import settings


def _an_image(colour="yellow"):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (100, 100), color=colour).save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def test_list_memes(client: AsyncClient, auth_token: str):
    # Upload a meme first
    image_data = io.BytesIO()
    try:
        from PIL import Image
        img = Image.new('RGB', (100, 100), color='green')
        img.save(image_data, format='JPEG')
        image_data.seek(0)
    except ImportError:
        image_data.write(b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00')
        image_data.seek(0)

    await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("test.jpg", image_data, "image/jpeg")}
    )

    response = await client.get(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 200
    data = response.json()["memes"]
    assert len(data) > 0


async def test_get_meme_not_found(client: AsyncClient, auth_token: str):
    response = await client.get(
        "/api/memes/99999",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 404


async def test_delete_meme_not_mine(client: AsyncClient, auth_token: str, admin_token: str):
    """A user may delete their OWN memes and nobody else's.

    This used to delete `/api/memes/1` in a database that had no meme 1, and
    assert 403 - which it got only because the admin check ran before the
    lookup. It was passing on a non-existent id and would have gone on passing
    if deletion had been opened to everybody. Now it uploads one as somebody
    else first, which is the condition the rule is about.
    """
    upload = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {admin_token}"},
        files={"file": ("theirs.jpg", _an_image("purple"), "image/jpeg")},
    )
    meme_id = upload.json()["id"]

    response = await client.delete(
        f"/api/memes/{meme_id}",
        headers={"Authorization": f"Bearer {auth_token}"},
    )
    assert response.status_code == 403


async def test_delete_meme_admin(client: AsyncClient, admin_token: str):
    # Upload a meme first
    image_data = io.BytesIO()
    try:
        from PIL import Image
        img = Image.new('RGB', (100, 100), color='yellow')
        img.save(image_data, format='JPEG')
        image_data.seek(0)
    except ImportError:
        image_data.write(b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00')
        image_data.seek(0)

    upload_response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {admin_token}"},
        files={"file": ("test.jpg", image_data, "image/jpeg")}
    )
    meme_id = upload_response.json()["id"]

    response = await client.delete(
        f"/api/memes/{meme_id}",
        headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert response.status_code == 200
    assert response.json()["message"] == "Meme deleted successfully"

async def test_a_damaged_picture_has_no_thumbnail_and_no_error(client, admin_user, admin_token, tmp_path, monkeypatch):
    from tests.test_ocr_toggle import seed
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "originals"))
    monkeypatch.setattr(settings, "THUMBNAIL_DIR", str(tmp_path / "thumbnails"))
    mid = await seed(1, uploader_id=admin_user["id"])      # its bytes are no picture
    r = await client.get(f"/api/memes/{mid}/thumbnail", headers={"Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 404
