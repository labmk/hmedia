"""Faces: found, grouped, named and corrected (docs/architecture.md).

The model is replaced by a fake that reads which "people" a picture shows from
its colour, so these tests need no weights and pin the GROUPING and the
CORRECTIONS, which are this app's logic. The model itself is pinned by
`test_the_engine_finds_and_aligns_a_face` when the weights are present.
"""
import io
import os
import threading

import numpy as np
import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import update

from app import faces, facescan
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory as _session_factory

# Three people, each a direction in 128-d space; a face of one is that
# direction plus a little noise, as two photos of one face are.
_rng = np.random.default_rng(7)
PEOPLE = {k: v / np.linalg.norm(v) for k, v in
          (("anna", _rng.normal(size=128)), ("ben", _rng.normal(size=128)),
           ("cleo", _rng.normal(size=128)))}
# Which colour of test picture shows whom.
SHOWS = {}
_seq = iter(range(1, 10_000))


def _face(who, quality=0.9, x=1000):
    v = PEOPLE[who] + _rng.normal(scale=0.05, size=128)
    return faces.Face(box=(x, 1000, 2000, 2000), landmarks=[0] * 10, score=0.95,
                      quality=quality, embedding=(v / np.linalg.norm(v)).astype(np.float32))


@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    monkeypatch.setattr(faces, "available", lambda: True)
    monkeypatch.setattr(faces, "_load", lambda: ("det", "emb"))

    def analyse(path):
        with Image.open(path) as im:
            key = im.getpixel((0, 0))
        return [_face(w, x=1000 + 3000 * i) for i, w in enumerate(SHOWS.get(key[:1], []))]
    monkeypatch.setattr(faces, "analyse", analyse)


async def upload(client, token, *who):
    n = next(_seq)
    colour = (n * 7 % 256, 128, 128)
    SHOWS[colour[:1]] = who
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=colour).save(buf, format="PNG")
    buf.seek(0)
    r = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                          files={"file": (f"p{n}.png", buf, "image/png")})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


async def scan():
    return await facescan.run_once(session_factory=_session_factory, fetch=False)


async def test_faces_are_grouped_into_unnamed_people_and_tag_each_photo(
        client: AsyncClient, auth_token: str, fake_model, monkeypatch):
    h = {"Authorization": f"Bearer {auth_token}"}
    # The grouping arithmetic runs off the event loop: on it, a pass over sixteen thousand
    # faces stalled hmfoto past HMC's health probe on every upload (2026-12-04).
    threads = []
    real = facescan.review
    monkeypatch.setattr(facescan, "review", lambda *a: (
        threads.append(threading.current_thread() is threading.main_thread()) or real(*a)))
    ids = [await upload(client, auth_token, "anna") for _ in range(3)]
    both = await upload(client, auth_token, "anna", "ben")
    await upload(client, auth_token, "ben")          # one face of ben: waits
    st = await scan()
    assert st["faces"] == 6

    menu = (await client.get("/api/faces/people", headers=h)).json()
    assert len(menu["people"]) == 1, "ben's two faces are under MIN_CLUSTER"
    anna = menu["people"][0]
    assert anna["name"] == "" and anna["photo_count"] == 4
    assert menu["waiting"] == 2
    assert threads and not any(threads)

    tags = (await client.get(f"/api/faces/of/{both}", headers=h)).json()
    assert [p["id"] for p in tags["people"]] == [anna["id"]]
    assert {p["source"] for p in tags["people"]} == {"machine"}
    assert len(tags["faces"]) == 2
    # Every one of anna's photos is tagged.
    for mid in ids:
        assert (await client.get(f"/api/faces/of/{mid}", headers=h)).json()["people"]


async def test_a_new_photo_joins_the_person_it_resembles(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    for _ in range(3):
        await upload(client, auth_token, "cleo")
    await scan()
    cleo = (await client.get("/api/faces/people", headers=h)).json()["people"][0]["id"]
    await client.put(f"/api/faces/people/{cleo}/name", headers=h, json={"name": "Cleo"})
    late = await upload(client, auth_token, "cleo")
    await scan()
    tags = (await client.get(f"/api/faces/of/{late}", headers=h)).json()["people"]
    assert tags == [{"id": cleo, "name": "Cleo", "source": "machine"}]


async def test_a_photo_that_became_a_hidden_part_gives_its_faces_up(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    mids = [await upload(client, auth_token, "anna") for _ in range(5)]
    await scan()

    async def pair(primary):
        async with _session_factory() as db:
            await db.execute(update(Meme).where(Meme.id == mids[0]).values(
                companion_of=primary, companion_role=primary and "original"))
            await db.commit()
        await scan()
        return (await client.get("/api/faces/people", headers=h)).json()["people"][0]["photo_count"]
    assert await pair(mids[1]) == 4
    assert facescan.status["faces"] == 4
    assert await pair(None) == 5, "a freed part is read again"


async def test_a_new_embedder_keeps_faces_names_and_decisions(
        client: AsyncClient, auth_token: str, fake_model, monkeypatch):
    h = {"Authorization": f"Bearer {auth_token}"}
    mids = [await upload(client, auth_token, "anna") for _ in range(4)]
    await scan()
    pid = (await client.get("/api/faces/people", headers=h)).json()["people"][0]["id"]
    await client.put(f"/api/faces/people/{pid}/name", headers=h, json={"name": "Anna"})
    face = (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()["faces"][0]
    await client.post(f"/api/faces/{face['id']}/reject", headers=h)

    monkeypatch.setattr(faces, "MODEL_ID", faces.MODEL_ID.split("-")[0] + "-next")
    monkeypatch.setattr(faces, "analyse", lambda path: pytest.fail("looked for faces again"))
    monkeypatch.setattr(faces, "describe", lambda path, lms: [
        (_face("cleo").embedding, 0.8) for _ in lms])
    st = await scan()
    assert st["done"] == 4 and st["faces"] == 4
    menu = (await client.get("/api/faces/people", headers=h)).json()["people"]
    assert [(p["id"], p["name"], p["photo_count"]) for p in menu] == [(pid, "Anna", 3)]
    after = (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()["faces"][0]
    assert after["id"] == face["id"] and after["person_id"] is None


async def test_merging_two_looks_survives_the_next_review(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    for who in ("anna", "ben"):
        for _ in range(4):
            await upload(client, auth_token, who)
    await scan()
    a, b = [p["id"] for p in (await client.get("/api/faces/people", headers=h)).json()["people"]]
    await client.post(f"/api/faces/people/{b}/merge", headers=h, json={"into": a})
    await scan()
    menu = (await client.get("/api/faces/people", headers=h)).json()["people"]
    assert [(p["id"], p["photo_count"]) for p in menu] == [(a, 8)]


# --------------------------------------------------------- who a face is

def _review(faces_of, who, fixed=(), rejected=None, named=(1,), quality=None, photo=None, **kw):
    """`review` over faces given as the names of whom they show."""
    n = len(faces_of)
    facescan._looks_of.clear()
    vecs = np.stack([f if isinstance(f, np.ndarray) else _face(f).embedding for f in faces_of])
    return facescan.review(
        vecs.astype(np.float32), np.array(photo or range(n)), np.array(quality or [.9] * n),
        np.array(who), np.isin(np.arange(n), fixed), np.array(rejected or [0] * n),
        set(named), **kw).tolist()


def test_strangers_who_got_in_are_let_go():
    """HMfoto: every mistake was evidence for the next one, until a third of a person was others."""
    got = _review(["anna"] * 6 + ["ben"] * 4 + ["cleo"], [1] * 11)
    assert got == [1] * 6 + [-1] * 4 + [0]


def test_a_correction_by_hand_says_who_the_person_is():
    got = _review(["anna"] * 6 + ["ben"] * 4, [1] * 10, fixed=[7])
    assert got == [-1] * 6 + [1] * 4


def test_nobody_is_twice_in_one_photo():
    got = _review(["anna"] * 6, [1, 1, 1, 1, 0, 0], photo=[1, 2, 3, 4, 5, 5])
    assert sorted(got[4:]) == [0, 1]


def test_a_face_between_two_people_waits():
    # Without noise: it can tip the middle past MARGIN, one run in twenty-five.
    anna, ben = PEOPLE["anna"], PEOPLE["ben"]
    mid = anna + ben
    got = _review([anna] * 4 + [ben] * 4 + [mid / np.linalg.norm(mid)] * 4,
                  [1] * 4 + [2] * 4 + [0] * 4, named=(1, 2))
    assert got == [1] * 4 + [2] * 4 + [0] * 4


def test_unreadable_faces_never_make_a_person():
    assert _review(["ben"] * 5, [0] * 5, quality=[.3] * 5) == [0] * 5


def test_an_unnamed_double_joins_the_named_person():
    assert _review(["anna"] * 8, [1] * 4 + [2] * 4) == [1] * 8


def test_after_an_upload_only_waiting_faces_are_asked():
    got = _review(["anna"] * 4 + ["ben", "anna"], [1] * 5 + [0], full=False)
    assert got == [1] * 6


async def test_not_this_person_sticks_through_the_next_pass(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    mids = [await upload(client, auth_token, "anna") for _ in range(4)]
    await scan()
    pid = (await client.get("/api/faces/people", headers=h)).json()["people"][0]["id"]
    face = (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()["faces"][0]
    assert (await client.post(f"/api/faces/{face['id']}/reject", headers=h)).status_code == 200
    assert (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()["people"] == []
    await scan()
    after = (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()
    assert after["faces"][0]["person_id"] != pid
    assert all(p["id"] != pid for p in after["people"])


async def test_removing_a_tag_by_hand_rejects_the_face(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    mids = [await upload(client, auth_token, "anna") for _ in range(3)]
    await scan()
    await client.put(f"/api/people/appearances/{mids[0]}", headers=h, json=[])
    await scan()
    assert (await client.get(f"/api/faces/of/{mids[0]}", headers=h)).json()["people"] == []


async def test_assign_to_a_new_name_merge_and_hide(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    for _ in range(3):
        await upload(client, auth_token, "anna")
    lone = await upload(client, auth_token, "ben")
    await scan()
    anna = (await client.get("/api/faces/people", headers=h)).json()["people"][0]["id"]
    face = (await client.get(f"/api/faces/of/{lone}", headers=h)).json()["faces"][0]
    made = (await client.post(f"/api/faces/{face['id']}/assign", headers=h,
                              json={"name": "Ben"})).json()
    menu = (await client.get("/api/faces/people", headers=h)).json()["people"]
    assert [p["name"] for p in menu] == ["Ben", ""]

    # Same name twice is allowed, and reported so the screen can offer a merge.
    named = (await client.put(f"/api/faces/people/{anna}/name", headers=h,
                              json={"name": "ben"})).json()
    assert named["same_name"] == [made["person_id"]]
    merged = (await client.post(f"/api/faces/people/{anna}/merge", headers=h,
                                json={"into": made["person_id"]})).json()
    assert merged["name"] == "Ben"
    menu = (await client.get("/api/faces/people", headers=h)).json()["people"]
    assert len(menu) == 1 and menu[0]["photo_count"] == 4

    await client.put(f"/api/faces/people/{made['person_id']}/hidden", headers=h,
                     json={"hidden": True})
    assert (await client.get("/api/faces/people", headers=h)).json()["people"] == []
    assert (await client.get(f"/api/faces/of/{lone}", headers=h)).json()["people"] == []
    await scan()     # hidden people's faces are not rebuilt into someone new
    assert (await client.get("/api/faces/people", headers=h)).json()["people"] == []


async def test_a_face_crop_is_a_jpeg_for_an_account_only(
        client: AsyncClient, auth_token: str, fake_model):
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = await upload(client, auth_token, "anna")
    await scan()
    face = (await client.get(f"/api/faces/of/{mid}", headers=h)).json()["faces"][0]
    r = await client.get(f"/api/faces/{face['id']}/crop", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "private" in r.headers["cache-control"]
    client.cookies.clear()
    assert (await client.get(f"/api/faces/{face['id']}/crop")).status_code == 401


async def test_absent_where_the_profile_has_no_faces(client: AsyncClient, auth_token: str,
                                                     monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get("/api/faces/people")).status_code == 404


def test_no_weights_means_faces_off_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(faces, "model_dir", lambda: str(tmp_path))
    faces.reset()
    try:
        assert faces.ensure_weights(fetch=False) is False
        assert faces.analyse(str(tmp_path / "x.jpg")) is None
    finally:
        faces.reset()


async def test_a_pass_keeps_loaded_models_and_does_not_rehash_them(monkeypatch):
    """Every upload wakes a pass. Re-hashing 38 MB of weights and rebuilding
    both sessions each time was part of hmfoto's OOM night (2026-11-16)."""
    monkeypatch.setattr(settings, "PROFILE", "photos")
    calls = []
    monkeypatch.setattr(faces, "ensure_weights", lambda fetch=True: calls.append(fetch) or True)
    monkeypatch.setattr(faces, "_sessions", ("det", "emb"))
    await facescan.run_once(session_factory=_session_factory, fetch=True)
    assert calls == []
    assert faces.loaded()
    monkeypatch.setattr(faces, "_sessions", None)
    monkeypatch.setattr(faces, "_load", lambda: None)
    await facescan.run_once(session_factory=_session_factory, fetch=True)
    assert calls == [True]


def test_the_similarity_transform_recovers_a_known_one():
    src = faces._TEMPLATE
    a = np.array([[1.5 * np.cos(.3), -1.5 * np.sin(.3)], [1.5 * np.sin(.3), 1.5 * np.cos(.3)]])
    dst = src @ a.T + [40, 7]
    m = faces._similarity(src, dst)
    assert np.allclose(m[:, :2], a, atol=1e-6) and np.allclose(m[:, 2], [40, 7], atol=1e-6)


@pytest.mark.skipif(not os.environ.get("HMEDIA_FACE_MODELS"),
                    reason="set HMEDIA_FACE_MODELS to a directory with the weights")
def test_the_engine_finds_and_aligns_a_face(monkeypatch):
    """With the real weights: a blank picture has no face, and a pass runs."""
    monkeypatch.setattr(faces, "model_dir", lambda: os.environ["HMEDIA_FACE_MODELS"])
    faces.reset()
    try:
        assert faces.ensure_weights(fetch=False)
        p = os.path.join(os.environ["HMEDIA_FACE_MODELS"], "..", "blank.jpg")
        Image.new("RGB", (640, 480), "white").save(p)
        assert faces.analyse(p) == []
    finally:
        faces.reset()


# ------------------------------------------------- the contract's view (1.44)

async def test_views_declare_people_and_a_who_filter_that_opens_one_person(
        client: AsyncClient, auth_token: str, fake_model):
    from app.api import views
    from tests.test_views import _views_errors
    doc = views.document("photos")
    kinds = [e["kind"] for e in doc["entities"]]
    assert "person" in kinds and "person" not in [e["kind"] for e in views.document("memes")["entities"]]
    assert _views_errors(doc, {"app": "hmedia", "entities": kinds}) == []
    photo = doc["entities"][0]
    assert {"key": "who"} in photo["list"]["filters"]
    assert next(f for f in photo["fields"] if f["key"] == "who")["many"] is True

    h = {"Authorization": f"Bearer {auth_token}"}
    for _ in range(3):
        await upload(client, auth_token, "anna")
    other = await upload(client, auth_token, "ben")
    await scan()
    people = (await client.get("/api/hm/people", headers=h)).json()["items"]
    assert len(people) == 1 and people[0]["count"] == 3
    assert people[0]["face"].startswith("api/faces/")
    pid = people[0]["id"]
    got = (await client.get(f"/api/hm/items?who={pid}", headers=h)).json()["items"]
    assert len(got) == 3 and all(i["who"] for i in got)
    assert all(str(other) != i["id"] for i in got)
    assert (await client.get("/api/hm/items?who=999", headers=h)).status_code == 404

    renamed = (await client.patch(f"/api/hm/people/{pid}", headers=h, json={"name": "Anna"})).json()
    assert renamed["name"] == "Anna"
    item = (await client.get(f"/api/hm/items/{got[0]['id']}", headers=h)).json()
    assert item["people"] == ["Anna"]
    r = (await client.get(f"/api/hm/resolve?uri={item['who'][0]}", headers=h)).json()
    assert r["url"] == f"#person/{pid}" and r["label"] == "Anna"


async def test_views_merge_joins_two_people_as_the_web_does(
        client: AsyncClient, auth_token: str, fake_model):
    """hmedia#272: the app's merge question goes through the declared action."""
    from app.api import views
    person = next(e for e in views.document("photos")["entities"] if e["kind"] == "person")
    merge = next(a for a in person["actions"] if a["id"] == "merge")
    assert merge["method"] == "POST" and merge["path"] == "api/hm/people/{id}/merge"
    assert merge["form"] == [{"key": "into", "type": "item", "of": "person", "label": "Person",
                                           "labels": {"en": "Person", "ru": "Человек", "de": "Person"}}]

    h = {"Authorization": f"Bearer {auth_token}"}
    for _ in range(3):
        await upload(client, auth_token, "anna")
    lone = await upload(client, auth_token, "ben")
    await scan()
    anna = (await client.get("/api/hm/people", headers=h)).json()["items"][0]["id"]
    face = (await client.get(f"/api/faces/of/{lone}", headers=h)).json()["faces"][0]
    ben = str((await client.post(f"/api/faces/{face['id']}/assign", headers=h,
                                 json={"name": "Annamaria"})).json()["person_id"])
    path = f"/api/hm/people/{anna}/merge"
    assert (await client.post(path, headers=h, json={"into": anna})).status_code == 400
    assert (await client.post(path, headers=h, json={"into": "999"})).status_code == 400
    r = await client.post(path, headers=h, json={"into": ben})
    assert r.status_code == 200 and r.json()["id"] == ben
    assert r.json()["name"] == "Annamaria" and r.json()["count"] == 4
    assert (await client.get(f"/api/hm/people/{anna}", headers=h)).status_code == 404
    assert [p["id"] for p in (await client.get("/api/hm/people", headers=h)).json()["items"]] == [ben]
