"""Phase 6: photos, and people as a thing rather than a word.

The fourth profile, and the first whose central feature is not about the
picture at all. `people` is the module; automatic face detection is `faces`
(test_faces.py).
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from app import profiles
from app.config import settings

_n = iter(range(1, 10_000))


def image_bytes(seed):
    buf = io.BytesIO()
    Image.new("RGB", (48, 36), color=(seed * 31 % 256, 70, seed * 13 % 256)).save(
        buf, format="JPEG")
    buf.seek(0)
    return buf


@pytest.fixture
def album(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


async def upload(client, token, name="photo"):
    seed = next(_n)
    return await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (f"{name}.jpg", image_bytes(seed), "image/jpeg")})


# ----------------------------------------------------------------- registry

def test_the_photos_profile_declares_what_it_is():
    p = profiles.get("photos")
    assert p.kind == "photograph"
    assert p.app_name == "HMFoto"
    assert p.skin == "album"
    # ONE FIELD since 5.4.0 (hmedia#101). `occasion` and `note` went on the
    # measurement: 0 of 103 photos had either, and a field nobody fills
    # makes every screen longer for nothing.
    assert profiles.field_keys("photos") == ("where",)


def test_photos_runs_clip_and_deliberately_not_ocr():
    """The first profile to withhold an analyser rather than inherit both.

    OCR is 0.73s per picture, measured in this image. Over a family library of
    30,000 photos that is about six hours spent reading the occasional
    street sign, and nobody searches a photo for the words in it. CLIP
    stays, because "the one at the beach" is what somebody types.
    """
    assert profiles.runs("clip", "photos") is True
    assert profiles.runs("ocr", "photos") is False
    # Unchanged where the words ARE the point, which is the two profiles whose
    # pictures are documents: a meme and a photographed recipe card. A
    # painting and a photo are not (4.7.0).
    assert profiles.runs("ocr", "memes") is True


def test_people_and_faces_are_modules_of_the_photos_profile_only():
    """`faces` is finding people automatically (6.41.0, docs/architecture.md).

    It runs a model on every photo, so it is the photos profile's alone:
    a meme archive full of strangers' faces is not an archive of people.
    """
    assert profiles.has_module("people", "photos") is True
    assert profiles.has_module("people", "memes") is False
    assert profiles.has_module("faces", "photos") is True
    assert profiles.has_module("faces", "memes") is False


def test_every_photo_field_has_a_translation():
    from app.api.i18n import UI_KEYS
    p = profiles.get("photos")
    for f in p.fields:
        assert f.label_key in UI_KEYS, f.label_key
        if f.placeholder_key:
            assert f.placeholder_key in UI_KEYS, f.placeholder_key


def test_the_album_skin_covers_all_three_theme_states():
    """A colour whose only definition sits inside a media query is the classic
    unreadable-page bug: the default "system" setting stamps no attribute, so
    only `prefers-color-scheme` separates light from dark."""
    from pathlib import Path
    css = (Path(__file__).resolve().parents[2] / "frontend" / "public" / "styles"
           / "skins.css").read_text(encoding="utf-8")
    assert ':root[data-skin="album"] {' in css, "no light palette on the bare root"
    assert ':root[data-skin="album"]:not([data-theme="light"])' in css, \
        "an explicit light choice would lose to a dark OS"
    assert ':root[data-skin="album"][data-theme="dark"]' in css, \
        "the toggle would not win in the other direction"


# ------------------------------------------------------------------- people

async def test_the_routes_are_absent_where_the_profile_has_no_people(
    client: AsyncClient, auth_token: str
):
    h = {"Authorization": f"Bearer {auth_token}"}
    assert (await client.get("/api/people/", headers=h)).status_code == 404


async def test_a_person_is_created_named_and_counted(
    client: AsyncClient, auth_token: str, album
):
    h = {"Authorization": f"Bearer {auth_token}"}
    made = await client.post("/api/people/", headers=h, json={
        "name": "Наташа", "aliases": ["Natasha", "Nataly"], "note": "grandmother"})
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["aliases"] == ["Natasha", "Nataly"]
    assert body["photo_count"] == 0

    # Found by ANY spelling, or somebody who typed `Natasha` cannot find the
    # person this archive calls `Наташа`.
    for term in ("Ната", "Natasha", "Nataly"):
        got = await client.get(f"/api/people/?q={term}", headers=h)
        assert [p["name"] for p in got.json()["people"]] == ["Наташа"], term


async def test_two_people_may_share_a_name(client: AsyncClient, auth_token: str, album):
    """Refusing the second is worse than showing two rows - they are two
    different humans and the archive has no business insisting otherwise."""
    h = {"Authorization": f"Bearer {auth_token}"}
    a = await client.post("/api/people/", headers=h, json={"name": "Alex"})
    b = await client.post("/api/people/", headers=h, json={"name": "Alex"})
    assert a.status_code == 200 and b.status_code == 200
    assert a.json()["id"] != b.json()["id"]


async def test_a_federated_link_is_unique_and_must_be_http(
    client: AsyncClient, auth_token: str, album
):
    """Two rows claiming to be the same human elsewhere is a contradiction, not
    a coincidence. And the scheme allowlist is a security control: a `file:` or
    `javascript:` URI stored here would be rendered as a link on a page the
    family opens.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    uri = "https://hmtree.example/api/person/42"
    first = await client.post("/api/people/", headers=h,
                              json={"name": "Linus", "federated_uri": uri})
    assert first.status_code == 200
    clash = await client.post("/api/people/", headers=h,
                              json={"name": "Someone else", "federated_uri": uri})
    assert clash.status_code == 409

    for bad in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,x"):
        refused = await client.post("/api/people/", headers=h,
                                    json={"name": "X", "federated_uri": bad})
        assert refused.status_code == 422, bad


async def test_changing_the_link_drops_the_cached_name(
    client: AsyncClient, auth_token: str, album
):
    """Keeping it would show one person's name beside another person's link."""
    from sqlalchemy import select
    from app.models import Person
    from tests.conftest import test_session_factory

    h = {"Authorization": f"Bearer {auth_token}"}
    made = await client.post("/api/people/", headers=h, json={
        "name": "Sona", "federated_uri": "https://hmtree.example/api/person/7"})
    pid = made.json()["id"]

    async with test_session_factory() as db:
        person = (await db.execute(select(Person).where(Person.id == pid))).scalar_one()
        person.label = "Sona from the tree"
        await db.commit()

    moved = await client.patch(f"/api/people/{pid}", headers=h, json={
        "name": "Sona", "federated_uri": "https://hmtree.example/api/person/8"})
    assert moved.json()["label"] is None


async def test_forgetting_a_person_keeps_every_photo(
    client: AsyncClient, auth_token: str, album
):
    """They were in the room whether or not this archive still names them."""
    h = {"Authorization": f"Bearer {auth_token}"}
    pid = (await client.post("/api/people/", headers=h, json={"name": "Temp"})).json()["id"]
    mid = (await upload(client, auth_token, "kept")).json()["id"]
    await client.put(f"/api/people/appearances/{mid}", headers=h,
                     json=[{"person_id": pid}])

    gone = await client.delete(f"/api/people/{pid}", headers=h)
    assert gone.status_code == 200
    still = await client.get(f"/api/memes/{mid}", headers=h)
    assert still.status_code == 200, "deleting a person deleted a photo"


async def test_appearances_are_the_whole_answer_and_a_box_is_a_fraction(
    client: AsyncClient, auth_token: str, album
):
    """PUT rather than add/remove: the screen shows everybody on the picture at
    once, so what is saved is the whole list. Add-and-remove would make two
    people editing one photo silently undo each other.

    And a box is fractions of the picture, never pixels - a pixel box is wrong
    the moment anything is re-encoded or a thumbnail is drawn.
    """
    from sqlalchemy import select
    from app.models import meme_person
    from tests.conftest import test_session_factory

    h = {"Authorization": f"Bearer {auth_token}"}
    one = (await client.post("/api/people/", headers=h, json={"name": "One"})).json()["id"]
    two = (await client.post("/api/people/", headers=h, json={"name": "Two"})).json()["id"]
    mid = (await upload(client, auth_token, "group")).json()["id"]

    await client.put(f"/api/people/appearances/{mid}", headers=h, json=[
        {"person_id": one, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
        {"person_id": two}])
    got = await client.get(f"/api/people/{one}/photos", headers=h)
    assert [p["id"] for p in got.json()["photos"]] == [mid]

    async with test_session_factory() as db:
        rows = {r[0]: r[1:] for r in (await db.execute(
            select(meme_person.c.person_id, meme_person.c.x, meme_person.c.y,
                   meme_person.c.w, meme_person.c.h, meme_person.c.source)
            .where(meme_person.c.meme_id == mid))).all()}
    assert rows[one][:4] == (1000, 2000, 3000, 4000), "a box is stored as ten-thousandths"
    assert rows[two][:4] == (None, None, None, None), \
        "naming somebody must not require drawing a rectangle round them"
    assert rows[one][4] == "human", \
        "every row a person wrote must say so, or detection will overwrite it"

    # The PUT is the whole answer: sending only `two` removes `one`.
    await client.put(f"/api/people/appearances/{mid}", headers=h,
                     json=[{"person_id": two}])
    left = await client.get(f"/api/people/{one}/photos", headers=h)
    assert left.json()["photos"] == []


async def test_an_unknown_person_id_is_reported_not_dropped(
    client: AsyncClient, auth_token: str, album
):
    """Answering 200 to a client with a bug hides the bug."""
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = (await upload(client, auth_token, "solo")).json()["id"]
    bad = await client.put(f"/api/people/appearances/{mid}", headers=h,
                           json=[{"person_id": 999999}])
    assert bad.status_code == 400
    assert "999999" in bad.text


async def test_a_hidden_photo_is_absent_from_a_persons_photos(
    client: AsyncClient, auth_token: str, admin_token: str, album
):
    """Six routes could reach a meme when the hidden rule was written. Every
    new one has to be counted in, or hiding something hides it from one screen
    and not another.

    Hiding needs the ADMIN token. The first version of this test used the
    ordinary one, the bulk route refused it, and the assertion then failed
    against a photo that was never hidden - which reads exactly like the
    people route ignoring `is_hidden` and is nothing of the kind. A test whose
    setup silently does not happen is worse than no test.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    a = {"Authorization": f"Bearer {admin_token}"}
    pid = (await client.post("/api/people/", headers=h, json={"name": "Hidden"})).json()["id"]
    mid = (await upload(client, auth_token, "secret")).json()["id"]
    await client.put(f"/api/people/appearances/{mid}", headers=h,
                     json=[{"person_id": pid}])
    from tests import hmc
    hidden = await client.post("/api/menu/items", headers=hmc.menu_headers(),
                               json={"ids": [str(mid)], "action": "hide"})
    assert hidden.status_code == 200, hidden.text
    got = await client.get(f"/api/people/{pid}/photos", headers=h)
    assert got.json()["photos"] == []
