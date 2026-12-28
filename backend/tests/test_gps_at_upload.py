"""Where a photo was taken, from its own EXIF (hmedia#80).

Reported as: photos uploaded through the interface have no location, in
foto and in art. Measured on the live deployments the day it was reported -
103 photos and 401 paintings, and ZERO rows with any attrs at all. The
capture DATE had been read from EXIF since the beginning; the coordinates
never were.

Three things here would go wrong quietly:

  - a hemisphere letter dropped puts Cape Town in Egypt, which looks plausible
    on a map,
  - `0, 0` is what a camera with no fix writes and is in the Gulf of Guinea,
  - a coordinate in open country has no city, and the nearest name 200 km away
    is worse than nothing.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import places
from app.api import memes as memes_api
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory

_n = iter(range(1, 10_000))


def jpeg_with_gps(lat=None, lon=None, lat_ref="N", lon_ref="E"):
    """A real JPEG, with a real GPS IFD where one is asked for."""
    img = Image.new("RGB", (48, 48), (next(_n) % 256, 80, 160))
    buf = io.BytesIO()
    if lat is None:
        img.save(buf, "JPEG")
    else:
        exif = Image.Exif()
        exif[34853] = {1: lat_ref, 2: lat, 3: lon_ref, 4: lon}
        img.save(buf, "JPEG", exif=exif.tobytes())
    buf.seek(0)
    return buf


def write(tmp_path, name, buf):
    path = tmp_path / name
    path.write_bytes(buf.getvalue())
    return str(path)


# ------------------------------------------------------------ reading EXIF

def test_a_northern_eastern_coordinate_is_read(tmp_path):
    path = write(tmp_path, "yerevan.jpg",
                 jpeg_with_gps((40.0, 10.0, 45.0), (44.0, 29.0, 57.0)))
    lat, lon = memes_api.get_exif_gps(path)
    assert round(lat, 3) == 40.179 and round(lon, 3) == 44.499


def test_the_hemisphere_letters_negate(tmp_path):
    """A southern or western coordinate is stored as a POSITIVE number plus the
    letter that negates it. Drop the letter and a photo from Cape Town
    lands in Egypt - wrong, and plausible."""
    path = write(tmp_path, "capetown.jpg",
                 jpeg_with_gps((33.0, 55.0, 29.0), (18.0, 25.0, 26.0),
                               lat_ref="S", lon_ref="E"))
    lat, lon = memes_api.get_exif_gps(path)
    assert lat < 0 and lon > 0
    assert round(lat, 2) == -33.92

    path = write(tmp_path, "lima.jpg",
                 jpeg_with_gps((12.0, 2.0, 46.0), (77.0, 2.0, 27.0),
                               lat_ref="S", lon_ref="W"))
    lat, lon = memes_api.get_exif_gps(path)
    assert lat < 0 and lon < 0


def test_a_picture_with_no_gps_reads_as_none(tmp_path):
    assert memes_api.get_exif_gps(write(tmp_path, "plain.jpg",
                                        jpeg_with_gps())) is None


def test_zero_zero_is_not_a_place(tmp_path):
    """It is what a camera with no fix writes, and it is in the Gulf of
    Guinea - so every photo taken indoors would pin to one spot in the
    ocean."""
    path = write(tmp_path, "nofix.jpg",
                 jpeg_with_gps((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
    assert memes_api.get_exif_gps(path) is None


def test_half_a_coordinate_is_not_half_a_location(tmp_path):
    img = Image.new("RGB", (48, 48), (1, 2, 3))
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[34853] = {1: "N", 2: (40.0, 10.0, 45.0)}     # no longitude at all
    img.save(buf, "JPEG", exif=exif.tobytes())
    buf.seek(0)
    assert memes_api.get_exif_gps(write(tmp_path, "half.jpg", buf)) is None


# ------------------------------------------------------- the nearest place

def test_a_coordinate_in_a_city_lands_on_that_city():
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    got = places.nearest(40.1792, 44.4991)
    assert got and places.resolve(got["key"])["label"].startswith("Yerevan")
    assert got["km"] < 5


def test_open_country_lands_NOWHERE():
    """Nothing rather than a wrong pin - the same rule the key design has held
    since 3.0.0. The middle of the Atlantic and the middle of the Sahara are
    both hundreds of kilometres from any bundled city."""
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    assert places.nearest(30.0, -40.0) is None
    assert places.nearest(23.4162, 25.6628) is None


def test_a_barrio_loses_to_the_city_whose_barrio_it_is():
    """THE NEAREST SIGNPOST IS NOT THE PLACE.

    The bundled list carries Madrid's barrios as separate cities, so the first
    version of this resolved every photo taken in Retiro park to
    **"Retiro, Spain"** - 0.25 km away, population 126,058 - while Madrid
    itself (3,255,944) sat 1.54 km off. "Retiro" is not where anybody says a
    photo was taken, and hmtrip hit the same trap from the other end when
    a taxi from the Madrid flat reported departing "Salamanca District".

    Found by looking at what the live backfill actually produced: 98
    photos across 7 places, four of them Madrid barrios. A spot check of
    the code would not have shown it, because the code was doing exactly what
    it said.
    """
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    got = places.nearest(40.4152, -3.6844)                  # Retiro park
    assert got and places.resolve(got["key"])["label"].startswith("Madrid")


def test_a_real_town_beside_a_city_keeps_its_own_name():
    """The other half, and the reason the window has a floor rather than being
    "the biggest place within 30 km". Fürth is a city of 132,036 seven
    kilometres from Nuremberg's 515,543; a rule without the floor would rename
    every photo taken there."""
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    got = places.nearest(49.4771, 10.9887)                  # Fürth centre
    assert got and places.resolve(got["key"])["label"].startswith("Fürth")
    got = places.nearest(49.4521, 11.0767)                  # Nuremberg centre
    assert got and places.resolve(got["key"])["label"].startswith("Nuremberg")


def test_the_search_box_wraps_around_the_antimeridian():
    """A photo at 179.99E is a few kilometres from cities at 179.99W, and
    a plain BETWEEN finds none of them.

    NO BUNDLED CITY IS WITHIN 30 km OF THE LINE, so the default window cannot
    exercise this branch at all and a test written with it would pass whether
    the wrapping worked or not. Widened to 200 km, Labasa (179.36E) is inside
    the box from BOTH sides of the line, which is the assertion.
    """
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    east = places.nearest(-16.43, 179.99, max_km=200)
    west = places.nearest(-16.43, -179.99, max_km=200)
    assert east and west and east["key"] == west["key"]


# ------------------------------------------------------------ at upload

async def test_a_photo_uploaded_with_gps_gets_its_place(
        client: AsyncClient, auth_token: str, monkeypatch):
    """The report, end to end."""
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    monkeypatch.setattr(settings, "PROFILE", "photos")
    r = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("vienna.jpg",
                        jpeg_with_gps((48.0, 12.0, 29.0), (16.0, 22.0, 25.0)),
                        "image/jpeg")})
    assert r.status_code in (200, 201), r.text
    mid = r.json()["id"]
    got = await client.get(f"/api/memes/{mid}",
                           headers={"Authorization": f"Bearer {auth_token}"})
    body = got.json()
    assert body["attrs"].get("where"), body["attrs"]
    # A KEY, and one the reference can resolve - never a label and never a
    # pair of coordinates, so a stored place always agrees with its own pin.
    assert body["places"]["where"]["label"].startswith("Vienna")
    assert isinstance(body["places"]["where"]["lat"], float)


async def test_a_deployment_with_no_place_field_stores_nothing(
        client: AsyncClient, auth_token: str, monkeypatch):
    """The memes profile has nowhere to put it, and a photo's
    coordinates are not something to keep for its own sake."""
    monkeypatch.setattr(settings, "PROFILE", "memes")
    r = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("meme.jpg",
                        jpeg_with_gps((48.0, 12.0, 29.0), (16.0, 22.0, 25.0)),
                        "image/jpeg")})
    mid = r.json()["id"]
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert not meme.attrs


async def test_a_picture_with_no_gps_stores_nothing(
        client: AsyncClient, auth_token: str, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    r = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("plain.jpg", jpeg_with_gps(), "image/jpeg")})
    mid = r.json()["id"]
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert not meme.attrs


async def test_a_person_can_correct_the_derived_place(
        client: AsyncClient, auth_token: str, monkeypatch):
    """A machine wrote it, so a person overrules it - and nothing writes it
    back afterwards, because the only writer runs at creation."""
    if not places.available():
        pytest.skip("places.sqlite is not in this environment")
    monkeypatch.setattr(settings, "PROFILE", "photos")
    h = {"Authorization": f"Bearer {auth_token}"}
    r = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("vienna2.jpg",
                        jpeg_with_gps((48.0, 12.0, 29.0), (16.0, 22.0, 25.0)),
                        "image/jpeg")})
    mid = r.json()["id"]
    theirs = places.suggest("Yerevan", "en", 1)
    assert theirs, "the reference has to contain the city this test types"
    patched = await client.patch(f"/api/memes/{mid}", headers=h,
                                 json={"attrs": {"where": theirs[0]["key"]}})
    assert patched.status_code == 200, patched.text
    assert patched.json()["attrs"]["where"] == theirs[0]["key"]
