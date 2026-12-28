"""hmedia#229: a companion is never a place on the map.

An edit's original uploaded hours before its edit kept its own place after the
pair formed. `/api/map/points` listed it, the thumbnail asked for it alone,
`may_see` refused a part, and the Foto app said "Failed: Meme not found". The
fixtures are made up: one place, Mocktown.
"""
import io

from PIL import Image
from sqlalchemy import select

from app import attrs as attrs_mod, live
from app.models import Meme
from tests.test_home_on_map import HOME, _hold, mapped  # noqa: F401  (fixture)


async def _photo(client, token, colour):
    buf = io.BytesIO()
    Image.new("RGB", (48, 36), color=colour).save(buf, format="JPEG")
    r = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                          files={"file": (f"p{colour[0]}.jpg", io.BytesIO(buf.getvalue()), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def test_points_list_the_primary_and_never_its_companion(client, auth_token, mapped):  # noqa: F811
    from tests.conftest import test_session_factory
    primary = await _photo(client, auth_token, (30, 90, 60))
    part = await _photo(client, auth_token, (90, 30, 60))
    async with test_session_factory() as db:
        for m in (await db.execute(select(Meme).where(Meme.id.in_([primary, part])))).scalars():
            m.attrs = attrs_mod.dump({"where": "mock"})
            if m.id == part:
                m.companion_of, m.companion_role = primary, "original"
        await db.commit()
    got = (await client.get("/api/map/points", headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert [(p["count"], p["ids"]) for p in got["points"]] == [(1, [primary])]


def test_pairing_hands_a_part_s_fields_to_its_primary():
    """The original had the place; the edit that arrived later had none. Once
    paired only the edit is seen, so the place has to move to it. A value the
    primary already holds is its own and stays."""
    part = Meme(id=1, attrs=attrs_mod.dump({"where": "mock", "artist": "A"}))
    primary = Meme(id=2, attrs=attrs_mod.dump({"artist": "B"}))
    live._attach(part, primary, live.ORIGINAL)
    assert attrs_mod.load(primary.attrs) == {"where": "mock", "artist": "B"}
    assert part.companion_of == 2


async def test_the_detail_map_gets_home_without_the_points(client, admin_token, auth_token, mapped):  # noqa: F811
    h = {"Authorization": f"Bearer {auth_token}"}
    assert (await client.get("/api/map/home", headers=h)).json() == {"home": None}
    _hold(HOME)
    assert (await client.get("/api/map/home", headers=h)).json()["home"] == \
        {"lat": 50.0, "lon": 10.0, "radius_m": 8000, "precision": "city"}
    # The same reader rule as the points: whoever may see the map may see home on it.
    assert (await client.get("/api/map/home")).status_code == \
        (await client.get("/api/map/points")).status_code
