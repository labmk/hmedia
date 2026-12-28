"""Thumbnails the right way up, and the detail's full picture (hmedia#182).

A phone stores landscape pixels plus an EXIF "rotate 90"; a thumbnail saved
without applying it lost the tag and drew sideways in every client.
"""
from __future__ import annotations

import pytest
import io

from PIL import Image
from sqlalchemy import select

from app.api.memes import create_thumbnail
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import _ingest, rt  # noqa: F401


def _turned_jpeg(w=300, h=100) -> bytes:
    """Landscape pixels, Orientation 6: a portrait photo as a phone stores it."""
    exif = Image.Exif()
    exif[0x0112] = 6
    b = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(b, format="JPEG", exif=exif)
    return b.getvalue()


def test_a_thumbnail_applies_the_orientation(tmp_path):
    src, out = tmp_path / "a.jpg", tmp_path / "t.jpg"
    src.write_bytes(_turned_jpeg())
    create_thumbnail(str(src), str(out))
    with Image.open(out) as t:
        assert t.height > t.width


async def _one(client, rt):  # noqa: F811
    r = await _ingest(client, rt, body=_turned_jpeg(), name="p.jpg", ctype="image/jpeg")
    iid = int(r.json()["from"]["uri"].rsplit("/", 1)[1])
    async with test_session_factory() as s:
        return (await s.execute(select(Meme).where(Meme.id == iid))).scalar_one()


async def test_the_detail_names_the_file_and_the_list_does_not(client, rt):  # noqa: F811
    meme = await _one(client, rt)
    entity = __import__("app.api.views", fromlist=["x"]).document()["entities"][0]
    got = (await client.get(f"/api/hm/items/{meme.id}", headers=rt("anna"))).json()
    assert got["file"] == f"api/memes/{meme.id}/file" and hc.item_errors(got, entity) == []
    page = (await client.get("/api/hm/items", headers=rt("anna"))).json()
    assert all("file" not in i for i in page["items"])
    r = await client.get(f"/api/memes/{meme.id}/file", headers=rt("anna"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")


@pytest.mark.skipif(not __import__("app.media", fromlist=["x"]).available(),
                    reason="ffmpeg/ffprobe are not installed in this environment")
async def test_a_video_detail_streams_the_file_with_range(client, rt):  # noqa: F811
    """hmedia#185: `stream` (1.14 `video`), detail only, and /file answers Range."""
    from tests.test_video import a_video
    r = await _ingest(client, rt, body=a_video(), name="clip.mp4", ctype="video/mp4")
    iid = r.json()["from"]["uri"].rsplit("/", 1)[1]
    entity = __import__("app.api.views", fromlist=["x"]).document()["entities"][0]
    got = (await client.get(f"/api/hm/items/{iid}", headers=rt("anna"))).json()
    assert got["stream"] == f"api/memes/{iid}/file" and "file" not in got
    assert hc.item_errors(got, entity) == []
    page = (await client.get("/api/hm/items", headers=rt("anna"))).json()
    assert all("stream" not in i for i in page["items"])
    part = await client.get(f"/api/memes/{iid}/file", headers=rt("anna") | {"Range": "bytes=0-1"})
    assert part.status_code == 206 and len(part.content) == 2
    assert (await client.get(f"/api/memes/{iid}/file")).status_code in (401, 403)
