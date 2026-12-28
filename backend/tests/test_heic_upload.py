"""HEIC/HEIF, which is what an iPhone shoots by DEFAULT.

Reported from a phone as "Upload complete: 8 / 92 Error" - twice, once from
Files and once from the gallery, with the same 8 succeeding. The 8 were the
JPEGs: every HEIC was rejected with "File type not allowed", so uploading from
the gallery of the device this app is built for was refusing the majority of
what the device offered.

Stored as JPEG rather than as the original, because Chrome and Firefox cannot
display HEIC at all - keeping the original would put a broken image in the
archive for half the household.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from app.api.memes import HEIF_SUPPORTED

pytestmark = pytest.mark.skipif(
    not HEIF_SUPPORTED, reason="pillow-heif is not installed in this environment"
)


@pytest.fixture(autouse=True)
def heic_allowed():
    """Pin the extension list for these tests.

    An untracked `backend/.env` shadows the code default - which is how this
    change appeared to do nothing at first, and is the same override class as
    the VERSION field that could be set from the environment. A deployment may
    legitimately narrow the list; these tests are about the BEHAVIOUR when HEIC
    is allowed, and `test_the_default_extension_list_includes_heic` below is
    the one that asserts the default itself.
    """
    from app.config import settings

    before = settings.ALLOWED_EXTENSIONS
    settings.ALLOWED_EXTENSIONS = ["jpg", "jpeg", "png", "gif", "webp", "heic", "heif"]
    yield
    settings.ALLOWED_EXTENSIONS = before


def test_the_default_extension_list_includes_heic():
    """The CODE default, read straight from the class rather than the instance,
    so an untracked .env cannot make this pass or fail."""
    from app.config import Settings

    default = Settings.model_fields["ALLOWED_EXTENSIONS"].default
    assert "heic" in default and "heif" in default


def heic_bytes(size=(240, 180), colour=(200, 40, 40)):
    import pillow_heif

    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="HEIF")
    return buf.getvalue()


async def test_a_heic_upload_is_accepted(client: AsyncClient, auth_token: str):
    resp = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("IMG_4021.HEIC", io.BytesIO(heic_bytes()), "image/heic")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"]


async def test_it_is_stored_as_a_jpeg_a_browser_can_show(
    client: AsyncClient, auth_token: str
):
    """Chrome and Firefox cannot render HEIC. Storing the original would put a
    broken image in the archive for everyone not using Safari."""
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("IMG_4022.HEIC", io.BytesIO(heic_bytes()), "image/heic")},
    )
    meme = (await client.get(f"/api/memes/{resp.json()['id']}", headers=h)).json()
    assert meme["mime_type"] == "image/jpeg"
    assert meme["filename"].endswith(".jpg")

    served = await client.get(f"/api/memes/{meme['id']}/file", headers=h)
    assert served.status_code == 200
    with Image.open(io.BytesIO(served.content)) as img:
        assert img.format == "JPEG"


async def test_the_hash_describes_what_is_stored(client: AsyncClient, auth_token: str):
    """Deduplication must survive the transcode.

    The hash is taken AFTER the conversion. Hashing the original instead would
    be defensible in isolation and wrong in practice: the same photo sent
    twice would hash the same, but a JPEG exported from that HEIC by the phone
    would not, and worse, nothing downstream could verify the stored bytes.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    blob = heic_bytes()
    first = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("a.heic", io.BytesIO(blob), "image/heic")})
    second = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("b.heic", io.BytesIO(blob), "image/heic")})
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == first.json()["id"]


async def test_a_thumbnail_is_produced(client: AsyncClient, auth_token: str):
    """The whole point of transcoding: everything downstream works unchanged."""
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("c.heic", io.BytesIO(heic_bytes()), "image/heic")})
    thumb = await client.get(f"/api/memes/{resp.json()['id']}/thumbnail", headers=h)
    assert thumb.status_code == 200


async def test_lowercase_and_uppercase_extensions_both_work(
    client: AsyncClient, auth_token: str
):
    """A phone writes IMG_0001.HEIC; a share sheet may write .heic."""
    h = {"Authorization": f"Bearer {auth_token}"}
    for name, colour in (("upper.HEIC", (10, 200, 10)), ("lower.heif", (10, 10, 200))):
        resp = await client.post(
            "/api/memes/", headers=h,
            files={"file": (name, io.BytesIO(heic_bytes(colour=colour)), "image/heic")})
        assert resp.status_code == 200, f"{name}: {resp.text}"


async def test_a_file_that_is_not_an_image_is_still_refused(
    client: AsyncClient, auth_token: str
):
    """Widening the extension list must not widen what is accepted."""
    resp = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("lies.heic", io.BytesIO(b"not an image at all"), "image/heic")},
    )
    assert resp.status_code == 400
