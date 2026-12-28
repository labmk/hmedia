"""Live Photos and edited photos as one item (hmedia#186, app/live.py).

Invented files only: a JPEG whose MakerNote carries a made-up content identifier
(live.tagged_jpeg) and, where ffmpeg is present, a one-second movie tagged with
the same identifier the way an iPhone tags a Live Photo's motion.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

import pytest
from sqlalchemy import select

from app import live, media
from app.models import Meme
from tests.conftest import test_session_factory
from tests.test_mount_s4 import hc, hmc_identity  # noqa: F401
from tests.test_routing import _ingest, rt  # noqa: F401

WHEN = "2026:10:23 10:00:00"
needs_ffmpeg = pytest.mark.skipif(not media.available(), reason="ffmpeg/ffprobe are not installed")


def _movie(content_id: str, colour: str = "red") -> bytes:
    """One second of colour in a QuickTime box, tagged as a Live Photo's motion."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "m.mov")
        subprocess.run(["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", f"color={colour}:s=64x48:d=1",
                        "-pix_fmt", "yuv420p", "-metadata", f"{live.QT_KEY}={content_id}",
                        "-movflags", "use_metadata_tags", out], check=True)
        return open(out, "rb").read()


_n = iter(range(1, 10_000))


def _jpg(cid, when=None):
    """A distinct picture each call: the same bytes twice is a duplicate, not a part."""
    k = next(_n)
    return live.tagged_jpeg(cid, colour=f"#{(k * 40503) % 0xFFFFFF:06x}", when=when)


async def _up(client, rt, body, name, ctype="image/jpeg"):  # noqa: F811
    r = await _ingest(client, rt, body=body, name=name, ctype=ctype)
    assert r.status_code == 201, r.text
    return int(r.json()["from"]["uri"].rsplit("/", 1)[1])


async def _row(i):
    async with test_session_factory() as s:
        return (await s.execute(select(Meme).where(Meme.id == i))).scalar_one()


def test_the_identifier_is_read_back_from_the_makernote(tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(live.tagged_jpeg("1F2E-INVENTED"))
    assert live.content_id(str(p), False) == "1F2E-INVENTED"
    assert live._from_makernote(b"not apple") is None
    q = tmp_path / "b.jpg"   # four bytes or fewer: stored inside the entry (TIFF)
    q.write_bytes(live.tagged_jpeg("L-1"))
    assert live.content_id(str(q), False) == "L-1"


async def test_an_edit_and_its_original_are_one_item_in_either_order(client, rt):  # noqa: F811
    orig = await _up(client, rt, _jpg("E-1", when=WHEN), "IMG_0007.JPG")
    edit = await _up(client, rt, _jpg("E-1", when=WHEN), "IMG_0007-edited.jpeg")
    o, e = await _row(orig), await _row(edit)
    assert (o.companion_of, o.companion_role, e.original_id) == (edit, live.ORIGINAL, orig)
    page = (await client.get("/api/hm/items", headers=rt("anna"))).json()
    assert [i["id"] for i in page["items"]] == [str(edit)]
    got = (await client.get(f"/api/hm/items/{edit}", headers=rt("anna"))).json()
    assert got["original"] == f"api/memes/{edit}/original" and got["live"] is False
    assert (await client.get(f"/api/hm/items/{orig}", headers=rt("anna"))).status_code == 404
    r = await client.get(f"/api/memes/{edit}/original", headers=rt("anna"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")
    assert (await client.get(f"/api/memes/{orig}/file", headers=rt("anna"))).status_code == 404
    # The other order: the edit first, its original later.
    e2 = await _up(client, rt, _jpg("E-2", when=WHEN), "IMG_0008-edited.jpeg")
    o2 = await _up(client, rt, _jpg("E-2", when=WHEN), "IMG_0008.JPG")
    assert (await _row(o2)).companion_of == e2 and (await _row(e2)).original_id == o2


async def test_without_the_same_capture_time_both_stay_items(client, rt):  # noqa: F811
    a = await _up(client, rt, _jpg("T-1", when=WHEN), "IMG_0009.JPG")
    b = await _up(client, rt, _jpg("T-2", when="2026:10:24 10:00:00"),
                  "IMG_0009-edited.jpeg")
    assert (await _row(a)).companion_of is None and (await _row(b)).original_id is None


async def test_deleting_the_item_takes_its_parts_and_undo_takes_one(client, rt):  # noqa: F811
    orig = await _up(client, rt, _jpg("D-1", when=WHEN), "IMG_0010.JPG")
    edit = await _up(client, rt, _jpg("D-1", when=WHEN), "IMG_0010-edited.jpeg")
    # HMC's undo of the original's upload removes that part only.
    from app import feed
    # The part's uri resolves to the item it belongs to.
    got = (await client.get("/api/hm/resolve", params={"uri": feed.uri(orig)}, headers=rt("anna"))).json()
    assert got["uri"] == feed.uri(edit)
    r = await client.delete("/api/hm/resolve", params={"uri": feed.uri(orig)}, headers=rt("anna"))
    assert r.status_code == 204 and (await _row(edit)).original_id is None
    o2 = await _up(client, rt, _jpg("D-2", when=WHEN), "IMG_0011.JPG")
    e2 = await _up(client, rt, _jpg("D-2", when=WHEN), "IMG_0011-edited.jpeg")
    assert (await client.delete(f"/api/memes/{e2}", headers=rt("anna"))).status_code == 200
    async with test_session_factory() as s:
        assert (await s.get(Meme, o2)) is None


@needs_ffmpeg
async def test_a_live_photo_is_one_item_with_its_motion_in_either_order(client, rt):  # noqa: F811
    still = await _up(client, rt, _jpg("L-1"), "IMG_0001.HEIC.jpg")
    motion = await _up(client, rt, _movie("L-1"), "IMG_0001.MOV", "video/quicktime")
    assert (await _row(motion)).companion_of == still and (await _row(still)).motion_id == motion
    page = (await client.get("/api/hm/items", headers=rt("anna"))).json()
    assert [(i["id"], i["live"]) for i in page["items"]] == [(str(still), True)]
    got = (await client.get(f"/api/hm/items/{still}", headers=rt("anna"))).json()
    assert got["motion"] == f"api/memes/{still}/motion"
    part = await client.get(f"/api/memes/{still}/motion", headers=rt("anna") | {"Range": "bytes=0-1"})
    assert part.status_code == 206 and len(part.content) == 2
    web = (await client.get(f"/api/memes/{still}", headers=rt("anna"))).json()
    assert web["motion_id"] == motion
    # Motion first, still second.
    m2 = await _up(client, rt, _movie("L-2", "blue"), "IMG_0002.MOV", "video/quicktime")
    s2 = await _up(client, rt, _jpg("L-2"), "IMG_0002.JPG")
    assert (await _row(m2)).companion_of == s2
    # An edited Live Photo: the edit's motion goes with the edit, not the original.
    s3 = await _up(client, rt, _jpg("L-3", when=WHEN), "IMG_0003.JPG")
    e3 = await _up(client, rt, _jpg("L-3", when=WHEN), "IMG_0003-edited.jpeg")
    em = await _up(client, rt, _movie("L-3", "green"), "IMG_0003-edited.mov", "video/quicktime")
    om = await _up(client, rt, _movie("L-3", "yellow"), "IMG_0003.MOV", "video/quicktime")
    assert (await _row(em)).companion_of == e3 and (await _row(om)).companion_of == s3
    assert (await _row(s3)).companion_of == e3


@needs_ffmpeg
async def test_a_movie_without_its_still_stays_a_video(client, rt):  # noqa: F811
    m = await _up(client, rt, _movie("ALONE"), "IMG_0004.MOV", "video/quicktime")
    page = (await client.get("/api/hm/items", headers=rt("anna"))).json()
    assert str(m) in [i["id"] for i in page["items"]]


def _heic(cid, when=None):
    """An invented HEIC whose MakerNote holds `cid`: what an iPhone sends as a Live still."""
    import io
    import pillow_heif
    from PIL import Image
    pillow_heif.register_heif_opener()
    exif = Image.Exif()
    sub = exif.get_ifd(live.EXIF_IFD)
    sub[live.MAKERNOTE] = live.makernote(cid)
    if when:
        sub[0x9003] = when
    buf = io.BytesIO()
    # A distinct picture each call, as `_jpg`: equal pixels are a duplicate.
    k = next(_n)
    Image.new("RGB", (64, 48), f"#{(k * 40503) % 0xFFFFFF:06x}").save(buf, format="HEIF", exif=exif.tobytes())
    return buf.getvalue()


def test_a_heic_keeps_its_identifier_through_the_jpeg(tmp_path):
    """hmedia#216: the transcode saved a bare JPEG and the Live identifier went with the EXIF."""
    from app.api.memes import transcode_to_jpeg
    p = tmp_path / "x.jpg"
    p.write_bytes(transcode_to_jpeg(_heic("H-INVENTED-1", when="2024:05:06 07:08:09")))
    assert live.content_id(str(p), False) == "H-INVENTED-1"
    from PIL import Image
    with Image.open(p) as im:
        assert im.getexif().get_ifd(live.EXIF_IFD).get(0x9003) == "2024:05:06 07:08:09"


@needs_ffmpeg
async def test_a_heic_live_photo_pairs_in_either_order(client, rt):  # noqa: F811
    """hmedia#216: HEIC + MOV from an iPhone, the live 1074/1075 shape, both arrival orders."""
    still = await _up(client, rt, _heic("H-1"), "IMG_1074.HEIC", "image/heic")
    motion = await _up(client, rt, _movie("H-1"), "IMG_1074.MOV", "video/quicktime")
    assert (await _row(motion)).companion_of == still and (await _row(still)).motion_id == motion
    m2 = await _up(client, rt, _movie("H-2", "blue"), "IMG_1075.MOV", "video/quicktime")
    s2 = await _up(client, rt, _heic("H-2"), "IMG_1075.HEIC", "image/heic")
    assert (await _row(m2)).companion_of == s2


def _bare_jpg():
    """A still with no MakerNote: what a HEIC became before 6.27.1."""
    import io
    from PIL import Image
    k = next(_n)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), f"#{(k * 40503) % 0xFFFFFF:06x}").save(buf, format="JPEG")
    return buf.getvalue()


@needs_ffmpeg
async def test_without_an_identifier_the_file_name_pairs_them(client, rt):  # noqa: F811
    """Live HMfoto 1074/1075: IMG_5766.HEIC with no identifier beside IMG_5766.MOV."""
    still = await _up(client, rt, _bare_jpg(), "IMG_2001.HEIC")
    motion = await _up(client, rt, _movie("N-1"), "IMG_2001.MOV", "video/quicktime")
    assert (await _row(motion)).companion_of == still and (await _row(still)).motion_id == motion
    m2 = await _up(client, rt, _movie("N-2", "blue"), "IMG_2002.MOV", "video/quicktime")
    s2 = await _up(client, rt, _bare_jpg(), "IMG_2002.HEIC")
    assert (await _row(m2)).companion_of == s2
    # Another name stays two items.
    s3 = await _up(client, rt, _bare_jpg(), "IMG_2003.HEIC")
    m3 = await _up(client, rt, _movie("N-3", "green"), "IMG_2004.MOV", "video/quicktime")
    assert (await _row(m3)).companion_of is None and (await _row(s3)).motion_id is None


@needs_ffmpeg
async def test_two_different_identifiers_never_pair_by_name(client, rt):  # noqa: F811
    still = await _up(client, rt, _jpg("X-1"), "IMG_2101.JPG")
    motion = await _up(client, rt, _movie("X-2"), "IMG_2101.MOV", "video/quicktime")
    assert (await _row(motion)).companion_of is None and (await _row(still)).motion_id is None


@needs_ffmpeg
async def test_backfill_pairs_what_was_stored_as_two_items(client, rt):  # noqa: F811
    still = await _up(client, rt, _bare_jpg(), "IMG_2201.HEIC")
    motion = await _up(client, rt, _movie("B-1"), "IMG_2201.MOV", "video/quicktime")
    async with test_session_factory() as s:
        st, mv = await s.get(Meme, still), await s.get(Meme, motion)
        st.motion_id = None
        mv.companion_of = mv.companion_role = None
        await s.commit()
    async with test_session_factory() as s:
        assert await live.backfill(s) == 1
    assert (await _row(motion)).companion_of == still and (await _row(still)).motion_id == motion
    async with test_session_factory() as s:
        assert await live.backfill(s) == 0


@needs_ffmpeg
async def test_backfill_pairs_a_timeless_still_with_a_motion_uploaded_days_later(client, rt):  # noqa: F811
    """Live HMfoto, 2026-11-14: 163 stills without a capture time on 10-21, their motions on
    10-23, all left as separate 0:03 videos by the one-day window."""
    from datetime import timedelta
    still = await _up(client, rt, _bare_jpg(), "IMG_2301.HEIC")
    motion = await _up(client, rt, _movie("D-1"), "IMG_2301.MOV", "video/quicktime")
    twins = [await _up(client, rt, _bare_jpg(), "IMG_2302.HEIC") for _ in range(2)]
    twin_motion = await _up(client, rt, _movie("D-2"), "IMG_2302.MOV", "video/quicktime")
    async with test_session_factory() as s:
        for i in [still, *twins]:
            st = await s.get(Meme, i)
            st.motion_id, st.file_created_at = None, None
            st.uploaded_at -= timedelta(days=2)
        for i in (motion, twin_motion):
            mv = await s.get(Meme, i)
            mv.companion_of = mv.companion_role = None
        await s.commit()
    async with test_session_factory() as s:
        assert await live.backfill(s) == 1
    assert (await _row(motion)).companion_of == still
    # two timeless stills of one name: nothing says which, so the motion stays a video
    assert (await _row(twin_motion)).companion_of is None


def test_pairing_gives_a_dateless_still_its_clips_date_and_never_overwrites():
    """Live HMfoto, 2026-11-15: 155 stills paired by name after capture's one-off pass kept
    their upload day although their clips carried the shot's date."""
    from datetime import datetime
    shot, other = datetime(2022, 6, 8, 8, 25, 21), datetime(2023, 1, 1)
    still, clip = Meme(id=1, file_created_at=None), Meme(id=2, file_created_at=shot)
    live._attach(clip, still, live.MOTION)
    assert still.file_created_at == shot and still.motion_id == 2
    dated = Meme(id=3, file_created_at=other)
    live._attach(Meme(id=4, file_created_at=shot), dated, live.MOTION)
    assert dated.file_created_at == other
    kept = Meme(id=5, file_created_at=None)
    live._attach(Meme(id=6, file_created_at=shot), kept, live.ORIGINAL)
    assert kept.file_created_at is None
