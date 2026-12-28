"""When and where an item was captured (6.42.0): video tags, a twin that brings
what the stored copy lost, and the versioned background-pass scheduling invariant.

Measured on the live hmfoto, 2026-11-14: 245 of 245 videos undated, and 726 of
1,878 photos - HEIC originals stored before 6.27.1, whose EXIF the
transcode dropped. What goes wrong quietly here is all one-way violations: a
machine overwriting a date a person corrected, or a place a person chose.
"""
import io
import os
from datetime import datetime

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select, update

from app import capture, media, places, storage
from app.api import memes as memes_api
from app.config import settings
from app.models import AppSetting, Meme
from tests.conftest import test_session_factory

needs_places = pytest.mark.skipif(not places.available(),
                                  reason="places.sqlite is not in this environment")

VIENNA = ((48.0, 12.0, 29.0), (16.0, 22.0, 25.0))
TAKEN_AT = datetime(2015, 1, 1, 3, 18, 14)


def jpeg(colour=(10, 80, 160), when=None, gps=None):
    """The same pixels with or without EXIF: `compute_pixel_hash` sees one
    picture, `compute_content_hash` sees two files - a twin."""
    img = Image.new("RGB", (48, 48), colour)
    buf = io.BytesIO()
    exif = Image.Exif()
    if gps:
        exif[34853] = {1: "N", 2: gps[0], 3: "E", 4: gps[1]}
    if when:
        exif.get_ifd(0x8769)[36867] = when.strftime("%Y:%m:%d %H:%M:%S")
    img.save(buf, "JPEG", exif=exif.tobytes() if (gps or when) else b"")
    return buf.getvalue()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def upload(client, token, data, name="a.jpg"):
    r = await client.post("/api/memes/", headers=auth(token),
                          files={"file": (name, io.BytesIO(data), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


async def row(mid):
    async with test_session_factory() as s:
        return (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()


# --------------------------------------------------------------- the tags

def test_the_apple_date_keeps_the_local_wall_clock():
    """03:18 in Berlin stays 03:18 - EXIF's DateTimeOriginal is local and
    naive too, and the day grouping is by that clock."""
    when, where = media.parse_capture_tags({
        "com.apple.quicktime.creationdate": "2015-01-01T03:18:14+0100",
        "creation_time": "2015-01-01T02:18:14.000000Z"})
    assert when == TAKEN_AT and when.tzinfo is None and where is None


def test_creation_time_is_the_fallback_and_is_utc():
    when, _ = media.parse_capture_tags({"creation_time": "2015-01-01T02:18:14.000000Z"})
    assert when == datetime(2015, 1, 1, 2, 18, 14) and when.tzinfo is None


def test_a_clockless_camera_is_not_a_date():
    """1904 and 1970 are what a camera with no clock writes, in each of the
    container's two spellings; a date in the future is a clock set wrong."""
    for tags in ({"creation_time": "1970-01-01T00:00:00.000000Z"},
                 {"creation_time": "1904-01-01T00:00:00.000000Z"},
                 {"com.apple.quicktime.creationdate": "1970-01-01T01:00:00+0100"},
                 {"creation_time": "2999-01-01T00:00:00.000000Z"},
                 {"creation_time": "not a date"}, {}):
        assert media.parse_capture_tags(tags) == (None, None), tags
    # A bad Apple date falls through to the next source rather than blanking both.
    when, _ = media.parse_capture_tags({
        "com.apple.quicktime.creationdate": "1970-01-01T01:00:00+0100",
        "creation_time": "2015-01-01T02:18:14.000000Z"})
    assert when == datetime(2015, 1, 1, 2, 18, 14)


def test_iso6709_in_each_tag_it_lives_in():
    for key in ("com.apple.quicktime.location.ISO6709", "location", "location-eng"):
        _, where = media.parse_capture_tags({key: "+52.5200+013.4050+034.000/"})
        assert where == (52.52, 13.405), key
    _, where = media.parse_capture_tags({"location": "-33.9200+018.4200/"})
    assert where == (-33.92, 18.42)


def test_zero_zero_and_out_of_range_are_not_places():
    for raw in ("+00.0000+000.0000/", "+95.0000+013.0000/", "+52.0000+190.0000/", "52.5,13.4", ""):
        assert media.parse_capture_tags({"location": raw}) == (None, None), raw


def test_capture_meta_degrades_to_nothing_without_ffprobe(monkeypatch):
    monkeypatch.setattr(media, "_bin", lambda name: None)
    assert media.capture_meta("/nonexistent.mov") == (None, None)


# ---------------------------------------------------------------- a twin

@needs_places
async def test_a_twin_fills_the_date_and_place_the_stored_copy_lost(
        client: AsyncClient, auth_token: str, monkeypatch):
    """A HEIC stored bare before 6.27.1, sent again now: same picture, so a
    twin, and it used to be discarded with its EXIF."""
    monkeypatch.setattr(settings, "PROFILE", "photos")
    first = await upload(client, auth_token, jpeg(), "bare.jpg")
    assert not (await row(first["id"])).file_created_at
    again = await upload(client, auth_token, jpeg(when=TAKEN_AT, gps=VIENNA), "exif.jpg")
    assert again["duplicate"] and again["id"] == first["id"]
    got = await row(first["id"])
    assert got.file_created_at == TAKEN_AT and got.attrs and '"where"' in got.attrs


@needs_places
async def test_a_twin_never_writes_over_a_date_or_a_place_that_is_set(
        client: AsyncClient, auth_token: str, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    first = await upload(client, auth_token, jpeg(when=TAKEN_AT), "dated.jpg")
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == first["id"]).values(
            attrs='{"where": "g:chosen-by-a-person"}'))
        await s.commit()
    other = datetime(2020, 6, 6, 6, 6, 6)
    again = await upload(client, auth_token, jpeg(when=other, gps=VIENNA), "later.jpg")
    assert again["duplicate"]
    got = await row(first["id"])
    assert got.file_created_at == TAKEN_AT
    assert got.attrs == '{"where": "g:chosen-by-a-person"}'


async def test_a_found_date_outranks_the_callers_fallback(client, auth_token):
    first = await upload(client, auth_token, jpeg(), "x.jpg")
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == first["id"]))).scalar_one()
        await memes_api._enrich_existing(
            s, meme, caption=None, favorite=False, tg_chat_id=None, tg_message_id=None,
            fallback_created_at=datetime(2024, 1, 1), found_created_at=TAKEN_AT)
        await s.commit()
    assert (await row(first["id"])).file_created_at == TAKEN_AT


# ------------------------------------------------------------- backfill

async def _add(**kw):
    """A row straight into the table, with a file on disk where the row says."""
    n = len([f for f in os.listdir(settings.UPLOAD_DIR)]) if os.path.isdir(settings.UPLOAD_DIR) else 0
    fields = dict(filename=f"cap{n}_{kw.pop('tag')}", original_filename="x", file_size=1,
                  mime_type="image/jpeg", uploader_id=1)
    fields.update(kw)
    fields.setdefault("content_hash", f"{abs(hash(fields['filename'])):064x}"[:64])
    data = fields.pop("data", b"x")
    async with test_session_factory() as s:
        meme = Meme(**fields)
        s.add(meme)
        await s.commit()
        mid = meme.id
    path = storage.stored_path(settings.UPLOAD_DIR, fields["filename"], fields["content_hash"])
    storage.ensure_parent(path)
    with open(path, "wb") as f:
        f.write(data)
    return mid


async def test_the_pass_runs_once_per_version_and_waits_for_ffprobe(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "memes")
    vid = await _add(tag="w.mp4", mime_type="video/mp4")

    # No ffprobe: the clip cannot be read, so the pass is NOT marked done.
    monkeypatch.setattr(media, "available", lambda: False)
    first = await capture.run_once()
    assert first["skipped_videos"] == 1
    async with test_session_factory() as s:
        assert (await s.execute(select(AppSetting).where(AppSetting.key == capture.KEY))).first() is None

    monkeypatch.setattr(media, "available", lambda: True)
    monkeypatch.setattr(media, "capture_meta", lambda p: (TAKEN_AT, None))
    second = await capture.run_once()
    assert second["dated"] == 1 and (await row(vid)).file_created_at == TAKEN_AT
    assert await capture.run_once() is None          # marked: nothing to do

    # A new backfill version runs again.
    monkeypatch.setattr(capture, "VERSION", str(int(capture.VERSION) + 1))
    assert await capture.run_once() is not None


# ------------------------------------------------- the file's own point (hmedia#276)

VIENNA_POINT = (48 + 12 / 60 + 29 / 3600, 16 + 22 / 60 + 25 / 3600)


async def _pin(client, token, mid):
    got = (await client.get("/api/hm/map", headers={"Authorization": f"Bearer {token}"})).json()
    return next((i["geo"] for i in got["items"] if i["id"] == str(mid)), None)


@needs_places
async def test_the_map_draws_a_photo_at_its_own_gps_point(
        client: AsyncClient, auth_token: str, monkeypatch):
    """The operator wants a shop, not the city centre: the EXIF point is kept
    beside the place it snapped to, and drawn while that place stands."""
    monkeypatch.setattr(settings, "PROFILE", "photos")
    up = await upload(client, auth_token, jpeg(gps=VIENNA), "own.jpg")
    m = await row(up["id"])
    assert m.gps_place and f'"{m.gps_place}"' in m.attrs
    at = await _pin(client, auth_token, up["id"])
    assert abs(at["lat"] - VIENNA_POINT[0]) < 1e-5 and abs(at["lon"] - VIENNA_POINT[1]) < 1e-5
    city = places.resolve(m.gps_place)
    assert (round(city["lat"], 4), round(city["lon"], 4)) != (round(at["lat"], 4), round(at["lon"], 4))
    item = (await client.get(f"/api/hm/items/{up['id']}",
                             headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert item["where_geo"] == at
    # A person's place is their answer: the place's point, not the file's.
    async with test_session_factory() as s:
        await s.execute(update(Meme).where(Meme.id == up["id"]).values(place_by_hand=True))
        await s.commit()
    assert await _pin(client, auth_token, up["id"]) == {"lat": city["lat"], "lon": city["lon"]}
