"""The household's home on the map (hmkit contract 1.35, ref `hm/location`).

HMC holds a Location and the app pulls it (app/runtime.py); the map's points response carries
it as `home`, and `loadMapView` draws it. These tests cover the half that runs
on the server (the setting, its validation, what the map is told) and, from the
source, the half that is drawn. Fixtures are made up: Mocktown at 50.0, 10.0.
"""
import io
import re
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import attrs as attrs_mod, home as home_mod, mount, places, runtime
from app.config import settings
from app.contract import hc
from app.models import Meme

ROOT = Path(__file__).resolve().parents[2]

HOME = {"precision": "city", "lat": 50.0, "lon": 10.0, "radius_m": 8000,
        "country": "DE", "city": "Mocktown", "timezone": "Europe/Berlin"}


def _u(path):
    return path


def _hold(value):
    runtime.use({} if value is _UNSET else {"home": value})


_UNSET = object()


@pytest.fixture
def mapped(monkeypatch):
    """A deployment with the map module, one place at Mocktown and no places.sqlite
    (it is built into the image, not the checkout)."""
    monkeypatch.setattr(settings, "PROFILE", "photos")
    monkeypatch.setattr(places, "available", lambda: True)
    monkeypatch.setattr(places, "resolve", lambda key, lang="en": (
        {"key": key, "label": "Mocktown", "lat": 50.0, "lon": 10.0, "cc": "DE"} if key == "mock" else None))


async def _one_painting_at_mocktown(client, auth_token):
    from tests.conftest import test_session_factory
    buf = io.BytesIO()
    Image.new("RGB", (48, 36), color=(30, 90, 60)).save(buf, format="JPEG")
    r = await client.post("/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
                          files={"file": ("p.jpg", io.BytesIO(buf.getvalue()), "image/jpeg")})
    assert r.status_code == 200, r.text
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme).where(Meme.id == r.json()["id"]))).scalar_one()
        m.attrs = attrs_mod.dump({"where": "mock"})
        await db.commit()


# --- the setting -------------------------------------------------------------

async def test_the_document_declares_home_as_a_location(client):
    doc = (await client.get(_u("/.well-known/hm-app.json"))).json()
    entry = next(s for s in doc["settings"] if s["key"] == "home")
    assert entry["type"] == "location" and entry["ref"] == "hm/location"
    assert entry["layer"] == "instance" and "default" not in entry and entry["label"] == "Home"
    # The vendored validator: type location and ref hm/location go together, no default.
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []


def test_home_is_none_until_hmc_holds_it():
    _hold(_UNSET)
    assert home_mod.value() is None and home_mod.for_map() is None


@pytest.mark.parametrize("bad", [
    {**HOME, "address": "1 Mock Street"},      # address text never leaves HMC
    {**HOME, "postcode": "00000"},
    {**HOME, "lat": 91},
    {**HOME, "lon": -181},
    {**HOME, "radius_m": 0},
    {**HOME, "country": "de"},
    {"precision": "none", "lat": 50.0},
    {"precision": "street"},
    None,
    "Mocktown",
])
def test_a_copy_that_is_not_a_location_is_not_drawn(bad):
    """HMC validates what it stores; a stale or odd copy must still never put a pin somewhere the
    household did not choose."""
    _hold(bad)
    assert home_mod.value() is None and home_mod.for_map() is None


def test_a_location_is_read_back_as_held():
    _hold(HOME)
    assert home_mod.value() == HOME
    _hold({"precision": "none"})
    assert home_mod.value() == {"precision": "none"} and home_mod.for_map() is None


# --- what the map is told ----------------------------------------------------

async def test_the_map_points_carry_home_without_text_or_town(client, auth_token, mapped):
    await _one_painting_at_mocktown(client, auth_token)
    h = {"Authorization": f"Bearer {auth_token}"}
    assert (await client.get(_u("/api/map/points"), headers=h)).json()["home"] is None

    _hold(HOME)
    got = (await client.get(_u("/api/map/points"), headers=h)).json()
    assert got["home"] == {"lat": 50.0, "lon": 10.0, "radius_m": 8000, "precision": "city"}
    assert len(got["points"]) == 1, "home never adds or removes a place"

    _hold({"precision": "none"})
    assert (await client.get(_u("/api/map/points"), headers=h)).json()["home"] is None


async def test_a_held_value_that_is_no_longer_valid_is_not_drawn(client, auth_token, mapped):
    await _one_painting_at_mocktown(client, auth_token)
    _hold({"precision": "city", "lat": 95, "lon": 0})
    got = (await client.get(_u("/api/map/points"), headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert got["home"] is None


# --- what is drawn (source of the one map view) -------------------------------

APP_JS = (ROOT / "frontend" / "public" / "app.js").read_text(encoding="utf-8")


def _node_available():
    import shutil
    return shutil.which("node") is not None


@pytest.mark.skipif(not _node_available(), reason="node is not installed")
def test_the_home_marker_is_emitted_inside_the_view_and_not_outside(tmp_path):
    """Run the real `_homeMarkup` and `_fitHomeCircle` bodies from app.js in node."""
    import json
    import subprocess
    start = APP_JS.index("_homeMarkup(home, box, r) {")
    end = APP_JS.index("/* The outline file, fetched once")
    body = APP_JS[start:end]
    harness = tmp_path / "h.js"
    harness.write_text(
        "const api = { t: (k) => ({ 'map.home': 'Home' }[k] || k) };\n"
        "class A { escapeHtml(s) { return String(s); }\n" + body + "\n}\n"
        "const a = new A(); const out = {};\n"
        "const box = { x0: 180, x1: 200, y0: 34, y1: 46 };\n"
        "out.inside = a._homeMarkup(" + json.dumps({"lat": 50.0, "lon": 10.0, "radius_m": 8000,
                                                    "precision": "city"}) + ", box, 0.5);\n"
        "out.outside = a._homeMarkup(" + json.dumps({"lat": -33.0, "lon": 151.0, "radius_m": 8000,
                                                     "precision": "city"}) + ", box, 0.5);\n"
        "out.none = a._homeMarkup({ precision: 'none' }, box, 0.5);\n"
        "out.unset = a._homeMarkup(null, box, 0.5);\n"
        # circle kept at 10 px/unit (8000 m = 0.07 deg = 0.7 px: dropped), kept at 200 px/unit
        "function svgAt(scale) { let removed = false; return { getBoundingClientRect: () => ({ width: 20 * scale, height: 12 * scale }),\n"
        "  querySelector: () => ({ getAttribute: () => '0.0719', setAttribute: (k, v) => { removed = k === 'display' && v === 'none'; },\n"
        "    removeAttribute: () => { removed = false; } }), get removed() { return removed; } }; }\n"
        "const small = svgAt(10), big = svgAt(200); a._fitHomeCircle(small, 20, 12); a._fitHomeCircle(big, 20, 12);\n"
        "out.smallRemoved = small.removed; out.bigRemoved = big.removed;\n"
        "console.log(JSON.stringify(out));\n", encoding="utf-8")
    got = json.loads(subprocess.run(["node", str(harness)], capture_output=True, text=True,
                                    check=True, timeout=30).stdout)
    assert 'class="home"' in got["inside"] and 'aria-label="Home"' in got["inside"]
    assert "home-area" in got["inside"] and "home-mark" in got["inside"]
    assert got["outside"] == "" and got["none"] == "" and got["unset"] == ""
    assert got["smallRemoved"] is True and got["bigRemoved"] is False
