"""Video is a meme too.

Until 2.4.0 this app took an animated GIF and refused an mp4 outright, so a
whole kind of meme could not be archived at all. Accepting the upload is the
easy half; the point of these tests is the other one - **a video goes through
the same pipeline as a picture**, so it is OCR'd, embedded, thumbnailed and
searchable. A video that were merely stored would be findable only by a tag
somebody remembered to type, which is invisible to the search box this app
exists to be.
"""
import io
import os
import subprocess
import tempfile

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import media
from app.models import Meme
from tests.conftest import test_session_factory

pytestmark = pytest.mark.skipif(
    not media.available(),
    reason="ffmpeg/ffprobe are not installed in this environment",
)


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def a_video(seconds=2, colour="red", size="120x80") -> bytes:
    """A real clip, made by ffmpeg rather than checked in.

    Generated rather than committed because a binary fixture in a repo is a
    thing nobody can read a diff of - and because the harness that would have
    to make it is exactly the dependency under test. If ffmpeg cannot produce
    this, the whole module is skipped and says so.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "clip.mp4")
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={colour}:s={size}:d={seconds}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), path,
        ], check=True, capture_output=True)
        with open(path, "rb") as fh:
            return fh.read()


async def upload_video(client, token, name="funny.mp4", **kw):
    resp = await client.post(
        "/api/memes/", headers=auth(token),
        files={"file": (name, a_video(**kw), "video/mp4")},
    )
    return resp


# ---- the module itself ---------------------------------------------------

def test_a_mov_is_labelled_as_something_a_browser_will_play():
    """A .mov off an iPhone is H.264 in a QuickTime box: it plays everywhere as
    video/mp4 and nowhere as video/quicktime. The bytes are not changed; the
    honest label is the one that makes the file work."""
    assert media.mime_for("mov") == "video/mp4"
    assert media.mime_for("m4v") == "video/mp4"
    assert media.mime_for("webm") == "video/webm"


def test_mkv_is_deliberately_not_accepted():
    """It is a container for codecs a browser will not play, and storing a meme
    the app cannot show is not support for it."""
    assert media.is_video_ext("mkv") is False
    assert media.is_video_ext("mp4") is True


def test_the_still_is_not_taken_from_frame_zero():
    """A video very often opens on black or a fade, and a poster frame of black
    is indistinguishable in a grid from a thumbnail that failed - it is also
    what the OCR and the embedding would then be computed from."""
    assert media._seek_to(6.0) == 1.0
    assert media._seek_to(0.4) == 0.2
    assert media._seek_to(None) == 0.0


def test_a_still_really_comes_out_and_it_is_an_image():
    with tempfile.TemporaryDirectory() as tmp:
        clip = os.path.join(tmp, "c.mp4")
        with open(clip, "wb") as fh:
            fh.write(a_video(colour="blue", size="64x48"))
        out = os.path.join(tmp, "still.jpg")
        assert media.still(clip, out) is True
        with Image.open(out) as img:
            assert img.size == (64, 48)


def test_probing_a_file_that_is_not_a_video_says_so_rather_than_raising():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "nope.mp4")
        with open(path, "wb") as fh:
            fh.write(b"this is not a video at all")
        assert media.probe(path) == (None, None, None)
        assert media.still(path, os.path.join(tmp, "out.jpg")) is False


# ---- through the app -----------------------------------------------------

async def test_a_video_uploads_and_is_stored_as_a_video(
    client: AsyncClient, auth_token: str
):
    resp = await upload_video(client, auth_token)
    assert resp.status_code == 200, resp.text
    meme_id = resp.json()["id"]

    detail = await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))
    body = detail.json()
    assert body["is_video"] is True
    assert body["mime_type"] == "video/mp4"
    # Dimensions come off the still, so they are the video's own.
    assert (body["width"], body["height"]) == (120, 80)


async def test_a_video_gets_a_thumbnail_served_as_an_image(
    client: AsyncClient, auth_token: str
):
    """The thumbnail is a JPEG whatever the meme's extension says. Serving it
    as `video/mp4` - which is what the route did before it knew about this -
    means the browser refuses to draw the one picture standing in for the
    clip."""
    resp = await upload_video(client, auth_token)
    meme_id = resp.json()["id"]

    thumb = await client.get(f"/api/memes/{meme_id}/thumbnail", headers=auth(auth_token))
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(thumb.content)) as img:
        assert img.width > 0 and img.height > 0


async def test_a_video_has_no_pixel_hash(client: AsyncClient, auth_token: str):
    """It would be the hash of the still, and two different videos routinely
    share a frame - a title card, a black opening, the same source cut two
    ways. The dedupe pass MERGES on this column and deletes the loser, so a
    collision destroys a meme."""
    resp = await upload_video(client, auth_token)
    async with test_session_factory() as db:
        meme = (await db.execute(
            select(Meme).where(Meme.id == resp.json()["id"]))).scalar_one()
        assert meme.pixel_hash is None
        # ...while the FILE hash still catches the case that matters.
        assert meme.content_hash


async def test_the_same_video_twice_is_one_meme(client: AsyncClient, auth_token: str):
    first = await upload_video(client, auth_token, seconds=2, colour="green")
    second = await client.post(
        "/api/memes/", headers=auth(auth_token),
        files={"file": ("again.mp4", a_video(seconds=2, colour="green"), "video/mp4")},
    )
    assert second.json().get("duplicate") is True
    assert second.json()["id"] == first.json()["id"]


async def test_a_file_pretending_to_be_a_video_is_refused_and_not_left_on_disk(
    client: AsyncClient, auth_token: str
):
    """ffprobe is the only thing here that can say whether these bytes really
    are a video, and it needs a path - so the file is written first and taken
    back off if it turns out not to be one. A stored row whose bytes nothing
    can decode is a broken card in the grid forever."""
    resp = await client.post(
        "/api/memes/", headers=auth(auth_token),
        files={"file": ("liar.mp4", b"definitely not a video", "video/mp4")},
    )
    assert resp.status_code == 400
    assert "video" in resp.json()["detail"].lower()

    listing = await client.get("/api/memes/", headers=auth(auth_token))
    assert listing.json()["memes"] == []


async def test_a_video_is_searchable_like_anything_else(
    client: AsyncClient, auth_token: str
):
    """The whole point of taking a still: a clip that were merely STORED would
    be findable only by a word somebody typed, and invisible to the search box
    this app exists to be."""
    resp = await client.post(
        "/api/memes/", headers=auth(auth_token),
        files={"file": ("clip.mp4", a_video(colour="orange"), "video/mp4")},
    )
    meme_id = resp.json()["id"]
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"description": "смешно"})
    found = await client.get("/api/search/?q=смешно", headers=auth(auth_token))
    hit = [m for m in found.json() if m["id"] == meme_id]
    assert hit and hit[0]["is_video"] is True


async def test_a_videos_text_can_be_corrected_like_any_other_meme(
    client: AsyncClient, auth_token: str
):
    """The OCR runs on the still, so a caption burnt into a clip is read - and
    where it is read badly it is fixable, which is the point of 2.4.0."""
    resp = await upload_video(client, auth_token)
    meme_id = resp.json()["id"]
    edited = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                                json={"ocr_text": "он вам не Димон"})
    assert edited.status_code == 200
    assert edited.json()["text_source"] == "human"

    found = await client.get("/api/search/?q=Димон", headers=auth(auth_token))
    assert any(m["id"] == meme_id for m in found.json())


async def test_health_reports_whether_video_can_be_ingested(client: AsyncClient):
    """Both `recognition` and `video` degrade silently, and 'video uploads are
    being refused' should be answerable without reading the logs."""
    resp = await client.get("/api/health")
    assert resp.json()["video"] is True


@pytest.mark.parametrize("codec", ["h263", "mpeg4"])
async def test_legacy_3gp_upload_retry_and_playback(client, auth_token, tmp_path, codec):
    """Legacy codecs must become decodable H.264/AAC without changing identity."""
    import json
    import hashlib
    from app import renditions
    from app.config import settings
    source = tmp_path / "invented.3gp"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
        "color=c=teal:s=176x144:d=1", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=8000:duration=1", "-c:v", codec,
        "-c:a", "aac", "-shortest", str(source),
    ], check=True, capture_output=True, timeout=30)
    payload = source.read_bytes()
    r = await client.post("/api/memes/", headers=auth(auth_token),
                          files={"file": (source.name, payload, "video/3gpp")})
    assert r.status_code == 200, r.text
    mid = r.json()["id"]
    again = await client.post("/api/memes/", headers=auth(auth_token),
                              files={"file": (source.name, payload, "video/3gpp")})
    assert again.status_code == 200 and again.json()["id"] == mid, again.text
    async with test_session_factory() as s:
        m = await s.get(Meme, mid)
        assert m.content_hash == hashlib.sha256(payload).hexdigest()
        assert m.mime_type == "video/3gpp"
        dest = renditions.path_for(m, "display")
        os.unlink(dest)  # Lost cache must regenerate on playback after a retry.
    for suffix in ("file", "view?size=display"):
        r = await client.get(f"/api/memes/{mid}/{suffix}", headers=auth(auth_token))
        assert r.status_code == 200
        assert r.headers["content-type"] == "video/mp4"
        playable = tmp_path / "play.mp4"
        playable.write_bytes(r.content)
        p = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                            str(playable)], check=True, capture_output=True, timeout=30)
        codecs = {x["codec_name"] for x in json.loads(p.stdout)["streams"]}
        assert codecs == {"h264", "aac"}
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(playable), "-f", "null", "-"],
                       check=True, capture_output=True, timeout=30)
    ranged = await client.get(f"/api/memes/{mid}/file", headers={**auth(auth_token), "Range": "bytes=0-31"})
    assert ranged.status_code == 206 and len(ranged.content) == 32
    original = await client.get(f"/api/memes/{mid}/file?original=1", headers=auth(auth_token))
    assert original.content == payload
    await client.delete(f"/api/memes/{mid}", headers=auth(auth_token))
    assert not os.path.exists(dest)


async def test_failed_legacy_conversion_refuses_storage(client, auth_token, tmp_path, monkeypatch):
    from app import renditions
    source = tmp_path / "synthetic.3gp"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=176x144:d=1", "-c:v", "h263", str(source)],
                   check=True, capture_output=True, timeout=30)
    monkeypatch.setattr(renditions, "video_copy", lambda m: None)
    r = await client.post("/api/memes/", headers=auth(auth_token),
                          files={"file": (source.name, source.read_bytes(), "video/3gpp")})
    assert r.status_code == 400
    async with test_session_factory() as s:
        assert (await s.execute(select(Meme))).scalars().all() == []
