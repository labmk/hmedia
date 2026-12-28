"""Phase 5b: the map and the bulk edit, and the argument order that fails silently.

Both modules were withheld from the paintings profile until they existed,
because a module list is what the client reads to decide what to draw - naming
one that is not built is an advertised capability with nothing behind it. These
tests are the other half of that promise.
"""
import io
import json

import pytest
from httpx import AsyncClient
from PIL import Image

from app import attrs as attrs_mod, profiles
from app.config import settings


def an_image(colour=(30, 110, 90), size=(64, 48)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


async def _upload(client, token, name, colour=(30, 110, 90)):
    r = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                          files={"file": (name, an_image(colour), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# --------------------------------------------------------------------------
# The trap that produced both of these routes wrong on the first attempt.
# --------------------------------------------------------------------------

def test_has_module_refuses_a_module_nobody_declares():
    """`has_module(name, key)` takes two strings and swapping them is SILENT.

    `has_module(profile, module)` resolves an unknown profile to the default
    and then asks whether the profile's own name is in its module list, which
    is False every time - so the module is simply off, everywhere, with
    nothing said. Both phase 5 routes were written that way round first and
    neither failed; they just never answered.

    A closed set turns that into an exception at the call site.
    """
    assert profiles.has_module("map", "photos") is True
    with pytest.raises(ValueError) as e:
        profiles.has_module("photos", "map")     # the swap
    assert "map" in str(e.value), "the error has to name the known modules"


def test_every_declared_module_is_a_known_one():
    """A profile naming a module the set does not know is a nav item that can
    never be drawn - and nothing else would report it."""
    for key, profile in profiles.PROFILES.items():
        unknown = set(profile.modules) - profiles.MODULES
        assert not unknown, f"{key} declares unknown module(s): {sorted(unknown)}"


# --------------------------------------------------------------------------
# attrs coercion, now shared by PATCH and the bulk route
# --------------------------------------------------------------------------

@pytest.fixture
def typed(monkeypatch):
    """A profile with one field of every kind, registered for the test only.

    The coercion rules below are the machinery's, not one profile's. They were
    written against `paintings`, the only profile with a line, a flag and a
    place together; since it was retired (docs/architecture.md) no
    shipped profile has a flag, and the rules still have to hold for the next
    one that does."""
    monkeypatch.setitem(profiles.PROFILES, "typed", profiles.Profile(
        key="typed", label="Typed", kind="thing", app_name="Typed",
        fields=(profiles.Field("title", "photo.where"),
                profiles.Field("artist", "photo.where"),
                profiles.Field("own_work", "photo.where", kind="flag"),
                profiles.Field("where", "photo.where", kind="place")),
        analysers=("clip",), modules=("timeline", "bulk")))
    return "typed"


def test_absent_is_not_empty(typed):
    """They are different instructions, and a bulk edit that confuses them
    wipes fields it was never asked about across every selected row."""
    before = {"title": "Composition", "artist": "Kliun"}
    after, _ = attrs_mod.coerce(before, {"artist": "I. Kliun"}, typed)
    assert after["title"] == "Composition", "an absent key must be left alone"
    assert after["artist"] == "I. Kliun"

    cleared, _ = attrs_mod.coerce(before, {"title": ""}, typed)
    assert "title" not in cleared, "an empty value clears"


def test_a_flag_sent_as_text_is_not_permanently_true(typed):
    """`"false"` is a non-empty string and therefore truthy, which is how a
    checkbox sent as text becomes ticked and stays ticked."""
    on, _ = attrs_mod.coerce({}, {"own_work": "false"}, typed)
    assert on.get("own_work") is False
    for truthy in ("true", "1", "on", "yes", True):
        got, _ = attrs_mod.coerce({}, {"own_work": truthy}, typed)
        assert got.get("own_work") is True, truthy


def test_a_forged_place_key_stores_nothing(typed):
    """No pin rather than a pin somewhere invented - the whole reason the
    client sends a key instead of a label and a pair of coordinates."""
    got, _ = attrs_mod.coerce({}, {"where": "c:ZZ:nowhere"}, typed)
    assert "where" not in got


def test_a_key_the_profile_does_not_declare_is_reported_not_stored(typed):
    got, refused = attrs_mod.coerce({}, {"title": "x", "smell": "damp"}, typed)
    assert got == {"title": "x"}
    assert refused == ["smell"], "silently dropping an edit and answering 200 is indistinguishable from working"


def test_an_empty_map_is_null_not_braces():
    """The FTS index reads this column and a row of braces is a row of noise."""
    assert attrs_mod.dump({}) is None
    assert attrs_mod.dump({"a": 1}) == '{"a": 1}'


# --------------------------------------------------------------------------
# The routes, on a deployment whose profile does NOT have them
# --------------------------------------------------------------------------

async def test_map_is_absent_on_a_memes_deployment(
    client: AsyncClient, auth_token: str
):
    """404, not 403. An authentication-shaped refusal confirms there is
    something here worth coming back for.

    `bulk` USED TO BE THE SECOND HALF OF THIS TEST, alongside `map`, back when
    `memes` declared neither. hmedia#97 (2026-09-19) put `bulk` on every
    profile, so it is no longer an absent-module example on this deployment -
    `test_bulk_attrs_works_on_a_memes_deployment` below is its replacement.
    `map` still is: only `photos` has it.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    # A clean 404 from the route itself since 4.0.0. These used to be mounted
    # conditionally at import, so this POST fell through to the StaticFiles
    # mount and came back 405 - and, far worse, the routes could not be tested
    # AT ALL for a profile a fixture sets, because the app object is built
    # before any fixture runs. They are mounted always and gated per request
    # now; from outside the answer is the same 404.
    assert (await client.get("/api/map/points", headers=h)).status_code == 404


async def test_bulk_attrs_works_on_a_memes_deployment(
    client: AsyncClient, auth_token: str
):
    """hmedia#97: every profile has `bulk` now, memes included - even though
    `memes` declares NO fields at all. The route still does something real
    because `when` (the file-created date) is a universal column, not a
    profile field; sending neither is what actually gets refused."""
    h = {"Authorization": f"Bearer {auth_token}"}
    r = await client.post("/api/bulk/attrs", headers=h,
                          json={"ids": [1], "attrs": {}})
    assert r.status_code == 400, r.text  # "Nothing to change" - reached the handler


async def test_an_absent_module_is_404_TO_AN_ANONYMOUS_CALLER(client: AsyncClient):
    """The gate has to fire BEFORE authentication, and no test sending a
    credential can see whether it does.

    Every other test here sends a token, so the auth dependency succeeds, the
    handler runs, and an in-handler guard returns the 404 being asserted. With
    no credential the auth dependency fires FIRST and answers 401 - an
    authentication-shaped refusal, which confirms there is something here worth
    coming back for. That is exactly what "404, never 403" is about.

    It was measured on the live deployments rather than found here:
    `/api/people/` answered 401 on all four, including the three whose profile
    has no such module. The fix is a router-level dependency, which FastAPI
    solves before the endpoint's own parameter dependencies.

    Same family as `httpx.AsyncClient` keeping cookies, where a test for
    anonymous access was not anonymous and proved the opposite of what it said.
    """
    for path in ("/api/map/points", "/api/people/"):
        r = await client.get(path)
        assert r.status_code == 404, \
            f"{path} answered {r.status_code} with no credential; 401 confirms the route exists"
    # `bulk` is the CONTRAST case since hmedia#97: it is declared on every
    # profile now, including the default (memes) this test runs under, so the
    # router-level gate lets an anonymous caller through to the auth
    # dependency - which is exactly the 401 the module-absent paths above do
    # NOT get, because they never reach it.
    r = await client.post("/api/bulk/attrs", json={"ids": [1], "attrs": {}})
    assert r.status_code == 401, r.status_code
