"""Contract 1.8 routing (hmkit contract/spec.md §11
Part E): ingest, resolve and its DELETE (HMC's undo), search, the events
feed, and portable classify scoring on every vector-capable profile.

Tokens are minted with the vendored `hmtoken` against a throwaway key
(test_mount_s4.py's identity), so there are two people and the governor.
"""
from __future__ import annotations

import hashlib

import io
import json

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from app import classify as scoring
from app import feed, mount, profiles
from app.config import settings
from app.models import Meme, User
from tests.conftest import test_session_factory
from tests.test_mount_s4 import _mint, hc, hmc_identity  # noqa: F401


def _png(color="red") -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color=color).save(b, format="PNG")
    return b.getvalue()


@pytest.fixture
async def rt(monkeypatch, hmc_identity):  # noqa: F811
    """Two people keyed to HMC handles: what HMC calls as."""
    async with test_session_factory() as s:
        for name, role in (("anna", "user"), ("ben", "user"), ("boss", "admin")):
            s.add(User(username=name, email=f"{name}@example.com",
                       is_active=True, role=role, hmc_sub=name))
        await s.commit()
    # The level is the token's (`apps`), not the row's: boss is HMC's admin, the others users.
    levels = {"boss": "admin"}
    yield lambda sub: {"Authorization": f"Bearer {_mint(hmc_identity, sub, levels.get(sub, 'user'))}"}


async def _ingest(client, auth, sub="anna", body=None, name="cat.png", ctype="image/png", **data):
    return await client.post("/api/hm/ingest", headers=auth(sub),
                             files={"file": (name, body or _png(), ctype)}, data=data)


async def test_document_declares_routing(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert hc.routing_doc_errors(doc) == []
    assert doc["ingest"]["accepts"][0] == "image/*" and doc["entities"] == [feed.kind()]
    assert ("classify" in doc) == ("clip" in profiles.get(settings.PROFILE).analysers)


@pytest.mark.parametrize("profile", sorted(profiles.PROFILES))
async def test_favorite_hint_is_opt_in_per_profile(client, rt, monkeypatch, profile):
    monkeypatch.setattr(settings, "PROFILE", profile)
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert hc.routing_doc_errors(doc) == []
    assert ("classify" in doc) == ("clip" in profiles.get(profile).analysers)
    assert doc["ingest"].get("hints", []) == (["favorite", "art", "food"] if profile == "photos" else [])
    if profile != "photos":
        assert (await _ingest(client, rt, hint="favorite")).status_code == 400
    # Ordinary ingestion still defaults to not favourite on every profile.
    r = await _ingest(client, rt)
    assert r.status_code == 201, r.text
    async with test_session_factory() as s:
        assert (await s.execute(select(Meme))).scalars().one().is_favorite is False


@pytest.mark.parametrize("hint,expected", [("favorite", True), ("", False)])
async def test_new_photo_ingest_initialises_favorite(client, rt, monkeypatch, hint, expected):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    r = await _ingest(client, rt, hint=hint)
    assert r.status_code == 201, r.text
    assert hc.ingest_errors(r.json(), mount.APP_ID) == []
    mid = r.json()["from"]["uri"].rsplit("/", 1)[1]
    item = await client.get(f"/api/hm/items/{mid}", headers=rt("anna"))
    assert item.status_code == 200 and item.json()["favorite"] is expected
    async with test_session_factory() as s:
        assert (await s.get(Meme, int(mid))).is_favorite is expected
    # Repeats keep a true flag as well as a false one.
    repeat = await _ingest(client, rt, hint=hint)
    assert repeat.status_code == 200 and repeat.json()["duplicate"] is True
    async with test_session_factory() as s:
        assert (await s.get(Meme, int(mid))).is_favorite is expected


@pytest.mark.parametrize("duplicate_kind", ["exact", "pixel"])
@pytest.mark.parametrize("initial_favorite", [False, True])
async def test_favorite_hint_leaves_duplicates_unchanged(
        client, rt, monkeypatch, duplicate_kind, initial_favorite):
    monkeypatch.setattr(settings, "PROFILE", "photos")
    body = _png()
    first = await _ingest(client, rt, body=body, hint="favorite" if initial_favorite else "")
    assert first.status_code == 201, first.text
    mid = first.json()["from"]["uri"].rsplit("/", 1)[1]
    if initial_favorite:
        # Exercise the person's real un-favourite action before the next pull.
        changed = await client.patch(f"/api/hm/items/{mid}", headers=rt("anna"),
                                     json={"favorite": False})
        assert changed.status_code == 200 and changed.json()["favorite"] is False
    if duplicate_kind == "pixel":
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text("Comment", "synthetic re-export, identical pixels")
        out = io.BytesIO()
        with Image.open(io.BytesIO(body)) as image:
            image.save(out, format="PNG", pnginfo=info)
        body = out.getvalue()
        assert hashlib.sha256(body).hexdigest() != hashlib.sha256(_png()).hexdigest()
    for _ in range(2):
        repeat = await _ingest(client, rt, body=body, hint="favorite")
        assert repeat.status_code == 200, repeat.text
        assert repeat.json() == {**first.json(), "duplicate": True}
        async with test_session_factory() as s:
            rows = (await s.execute(select(Meme))).scalars().all()
            assert len(rows) == 1 and rows[0].is_favorite is False
        item = await client.get(f"/api/hm/items/{mid}", headers=rt("anna"))
        assert item.status_code == 200 and item.json()["favorite"] is False


async def test_every_route_refuses_a_stranger(client, rt):
    u = feed.uri(1)
    for method, path in (("POST", "ingest"), ("GET", f"resolve?uri={u}"), ("DELETE", f"resolve?uri={u}"),
                         ("GET", "search?q=x"), ("GET", "events")):
        r = await client.request(method, f"/api/hm/{path}")
        assert r.status_code == 401, (method, path, r.status_code)


async def test_ingest_stores_once_and_answers_a_repeat_as_duplicate(client, rt):
    body = _png()
    r = await _ingest(client, rt, body=body, sha256=hashlib.sha256(body).hexdigest())
    assert r.status_code == 201, r.text
    assert hc.ingest_errors(r.json(), mount.APP_ID) == []
    again = await _ingest(client, rt, sub="ben", body=body)
    # One archive holds a picture once, whoever sends it (app/api/routing.py).
    assert again.status_code == 200 and again.json() == {**r.json(), "duplicate": True}
    async with test_session_factory() as s:
        m = (await s.execute(select(Meme))).scalars().one()
        anna = (await s.execute(select(User).where(User.username == "anna"))).scalar_one()
    assert m.source == "ingest" and m.uploader_id == anna.id


async def test_ingest_refusals(client, rt):
    r = await client.post("/api/hm/ingest", headers={**rt("anna"), "Content-Type": "application/json"},
                          content=b"{}")
    assert r.status_code == 415
    assert (await _ingest(client, rt, hint="booking")).status_code == 400
    assert (await _ingest(client, rt, sha256="0" * 64)).status_code == 400
    assert (await _ingest(client, rt, body=b"%PDF-1.4", name="a.pdf",
                          ctype="application/pdf")).status_code == 415
    assert (await _ingest(client, rt, body=b"not a picture", name="x.png")).status_code == 415
    r = await client.post("/api/hm/ingest", headers=rt("anna"), files={"other": ("x", b"x")})
    assert r.status_code == 400


async def test_ingest_dates_a_picture_without_exif_by_taken(client, rt):
    """Contract 1.55 (hmobile#193): the sender's date, wall-clock part, where
    the file has none; a duplicate fills a missing date and never changes one."""
    from datetime import datetime
    assert (await _ingest(client, rt, taken="23/03/2020")).status_code == 400
    assert (await _ingest(client, rt, taken="2020-02-30T10:00:00")).status_code == 400
    r = await _ingest(client, rt, body=_png("red"), name="a.png", taken="2020-03-23T15:40:36+01:00")
    assert r.status_code == 201, r.text
    plain = _png("blue")
    assert (await _ingest(client, rt, body=plain, name="b.png")).status_code == 201
    again = await _ingest(client, rt, body=plain, name="b.png", taken="2020-04-01T08:00:00Z")
    assert again.status_code == 200 and again.json()["duplicate"]
    late = await _ingest(client, rt, body=plain, name="b.png", taken="2021-01-01T00:00:00Z")
    assert late.status_code == 200
    async with test_session_factory() as s:
        got = {m.original_filename: m.file_created_at for m in (await s.execute(select(Meme))).scalars()}
    assert got == {"a.png": datetime(2020, 3, 23, 15, 40, 36), "b.png": datetime(2020, 4, 1, 8, 0, 0)}


async def test_ingest_place_and_overwrite_are_undoable(client, rt, monkeypatch):
    """Contract 1.56 (hmkit#484): `place` fills, `overwrite` replaces a machine's
    date and place, a person's only with `overwrite_manual`, and the undo
    (`restore=1`) puts the old values back and keeps the photo."""
    from datetime import datetime
    from app import metadata
    monkeypatch.setattr(settings, "PROFILE", "photos")
    key = metadata.place_field()
    for bad in ({"place": "91,10"}, {"place": "x"}, {"overwrite": "yes"}, {"overwrite_manual": "1"}):
        assert (await _ingest(client, rt, **bad)).status_code == 400, bad
    pic = _png("green")
    r = await _ingest(client, rt, body=pic, name="g.png", taken="2020-03-23T15:40:36", place="48.8566,2.3522")
    assert r.status_code == 201, r.text
    uri = r.json()["from"]["uri"]

    async def item():
        async with test_session_factory() as s:
            m = (await s.execute(select(Meme).where(Meme.original_filename == "g.png"))).scalar_one()
            return _naive(m.file_created_at), json.loads(m.attrs or "{}").get(key), m

    paris = (await item())[1]
    assert (await item())[0] == datetime(2020, 3, 23, 15, 40, 36) and paris
    plain = await _ingest(client, rt, body=pic, name="g.png", taken="2019-01-02T03:04:05", place="52.52,13.405")
    assert plain.status_code == 200 and "updated" not in plain.json()          # no overwrite: nothing moves
    fix = await _ingest(client, rt, body=pic, name="g.png", taken="2019-01-02T03:04:05",
                        place="52.52,13.405", overwrite="1")
    assert fix.status_code == 200 and fix.json()["updated"] is True
    when, where, _ = await item()
    assert when == datetime(2019, 1, 2, 3, 4, 5) and where not in (None, paris)
    r = await client.delete("/api/hm/resolve", params={"uri": uri, "restore": "1"}, headers=rt("anna"))
    assert r.status_code == 204
    assert (await item())[:2] == (datetime(2020, 3, 23, 15, 40, 36), paris)
    r = await client.delete("/api/hm/resolve", params={"uri": uri, "restore": "1"}, headers=rt("anna"))
    assert r.status_code == 204 and (await item())[:2] == (datetime(2020, 3, 23, 15, 40, 36), paris)

    # A person's date stays under `overwrite` and goes only with `overwrite_manual`.
    async with test_session_factory() as s:
        m = (await s.execute(select(Meme).where(Meme.original_filename == "g.png"))).scalar_one()
        m.date_by_hand = True
        await s.commit()
    same = await _ingest(client, rt, body=pic, name="g.png", taken="2019-01-02T03:04:05", overwrite="1")
    assert "updated" not in same.json() and (await item())[0] == datetime(2020, 3, 23, 15, 40, 36)
    hand = await _ingest(client, rt, body=pic, name="g.png", taken="2019-01-02T03:04:05",
                         overwrite="1", overwrite_manual="1")
    assert hand.json()["updated"] is True and (await item())[0] == datetime(2019, 1, 2, 3, 4, 5)
    await client.delete("/api/hm/resolve", params={"uri": uri, "restore": "1"}, headers=rt("anna"))
    when, _, m = await item()
    assert when == datetime(2020, 3, 23, 15, 40, 36) and m.date_by_hand


def _naive(d):
    return d.replace(tzinfo=None) if d else d


async def test_octet_stream_is_typed_by_its_bytes(client, rt):
    r = await _ingest(client, rt, body=_png("blue"), name="noname", ctype="application/octet-stream")
    assert r.status_code == 201, r.text
    r = await _ingest(client, rt, body=b"\x00\x01" * 20, name="blob", ctype="application/octet-stream")
    assert r.status_code == 415


async def test_resolve_and_undo(client, rt):
    uri = (await _ingest(client, rt, name="sunset.png")).json()["from"]["uri"]
    r = await client.get("/api/hm/resolve", params={"uri": uri}, headers=rt("ben"))
    assert r.status_code == 200 and hc.resolve_errors(r.json(), mount.APP_ID, [feed.kind()]) == []
    assert r.json()["label"] == "sunset.png" and r.json()["url"].startswith("#meme/")
    # 1.47: the picture HMC's Label page draws, fetched with the same sign-in.
    thumb = r.json()["thumb"]
    assert thumb == "api/memes/" + r.json()["url"].split("/")[1] + "/thumbnail"
    pic = await client.get("/" + thumb, headers=rt("ben"))
    assert pic.status_code == 200 and pic.headers["content-type"].startswith("image/")
    assert (await client.get("/api/hm/resolve", params={"uri": "hm://hmbi/document/1"},
                             headers=rt("anna"))).status_code == 400
    assert (await client.get("/api/hm/resolve", params={"uri": feed.uri(9999)},
                             headers=rt("anna"))).status_code == 404
    # Ben sees it but did not add it: shown, never forced.
    assert (await client.delete("/api/hm/resolve", params={"uri": uri}, headers=rt("ben"))).status_code == 403
    assert (await client.delete("/api/hm/resolve", params={"uri": uri}, headers=rt("anna"))).status_code == 204
    assert (await client.delete("/api/hm/resolve", params={"uri": uri}, headers=rt("anna"))).status_code == 404


async def test_a_hidden_item_is_not_found(client, rt):
    uri = (await _ingest(client, rt)).json()["from"]["uri"]
    async with test_session_factory() as s:
        m = (await s.execute(select(Meme))).scalars().one()
        m.is_hidden, m.ocr_text = True, "secret words"
        await s.commit()
    assert (await client.get("/api/hm/resolve", params={"uri": uri}, headers=rt("ben"))).status_code == 404
    assert (await client.get("/api/hm/resolve", params={"uri": uri}, headers=rt("boss"))).status_code == 200
    r = await client.get("/api/hm/search", params={"q": "secret"}, headers=rt("ben"))
    assert r.json()["rows"] == []


async def test_search_by_words(client, rt):
    await _ingest(client, rt)
    async with test_session_factory() as s:
        m = (await s.execute(select(Meme))).scalars().one()
        m.description = "grandmother's birthday cake"
        await s.commit()
    r = await client.get("/api/hm/search", params={"q": "birthday"}, headers=rt("ben"))
    assert r.status_code == 200 and hc.search_errors(r.json(), mount.APP_ID) == []
    assert [x["from"]["uri"] for x in r.json()["rows"]] == [feed.uri(m.id)]
    assert "birthday" in r.json()["rows"][0]["snippet"]
    assert (await client.get("/api/hm/search", params={"q": " "}, headers=rt("anna"))).status_code == 400


async def test_search_by_the_name_it_arrived_with(client, rt):
    uri = (await _ingest(client, rt, name="s5probe-painting.png")).json()["from"]["uri"]
    r = await client.get("/api/hm/search", params={"q": "s5probe"}, headers=rt("ben"))
    assert [x["from"]["uri"] for x in r.json()["rows"]] == [uri]


async def test_a_word_miss_is_no_rows_never_picture_guesses(client, rt, monkeypatch):
    """HMC asks every app; a likeness guess for every miss was noise from four deployments."""
    from app import recognition, similarity
    await _ingest(client, rt)
    monkeypatch.setattr(recognition, "available", lambda: True)

    async def guesses(*a, **k):
        raise AssertionError("routing search must not run the picture search")
    monkeypatch.setattr(similarity, "search", guesses)
    r = await client.get("/api/hm/search", params={"q": "s5verify-0a1b2c"}, headers=rt("ben"))
    assert r.status_code == 200 and r.json() == {"rows": [], "partial": False}


async def test_events_feed(client, rt, auth_token):
    gov = rt("hmc")
    assert (await client.get("/api/hm/events", headers=rt("anna"))).status_code == 403
    start = (await client.get("/api/hm/events", headers=gov)).json()["cursor"]
    body = _png("green")
    uri = (await _ingest(client, rt, body=body)).json()["from"]["uri"]
    # The person's own upload in the app is an event too, `via: ui`.
    up = await client.post("/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
                           files={"file": ("own.png", _png("purple"), "image/png")})
    assert up.status_code == 200, up.text
    await client.delete("/api/hm/resolve", params={"uri": uri}, headers=rt("anna"))
    r = await client.get("/api/hm/events", params={"after": start}, headers=gov)
    assert r.status_code == 200 and hc.events_errors(r.json(), mount.APP_ID) == []
    got = [(e["type"], e["via"], e["person"]) for e in r.json()["events"]]
    assert got == [("added", "ingest", "anna"), ("added", "ui", "testuser"), ("removed", "ingest", "anna")]
    assert r.json()["events"][0]["sha256"] == hashlib.sha256(body).hexdigest()
    again = await client.get("/api/hm/events", params={"after": r.json()["cursor"]}, headers=gov)
    assert again.json() == {"events": [], "cursor": r.json()["cursor"]}
    assert (await client.get("/api/hm/events", params={"after": "999999"}, headers=gov)).status_code == 400
    assert (await client.get("/api/hm/events", params={"after": "x"}, headers=gov)).status_code == 400


async def test_a_web_delete_is_a_ui_event(client, rt, auth_token):
    gov = rt("hmc")
    up = await client.post("/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
                           files={"file": ("own.png", _png("white"), "image/png")})
    start = (await client.get("/api/hm/events", headers=gov)).json()["cursor"]
    r = await client.delete(f"/api/memes/{up.json()['id']}", headers={"Authorization": f"Bearer {auth_token}"})
    assert r.status_code == 200
    ev = (await client.get("/api/hm/events", params={"after": start}, headers=gov)).json()["events"]
    assert [(e["type"], e["via"], e["person"]) for e in ev] == [("removed", "ui", "testuser")]


# ---------------------------------------------------------------- classify

def test_zero_shot_is_the_margin_over_other():
    x = np.array([1.0, 0.0, 0.0])
    prompts = np.array([[0.8, 0.6, 0.0]])
    other = np.array([[0.6, 0.8, 0.0], [0.0, 0.0, 1.0]])
    assert scoring.score(x, prompts, other, None, np.zeros((0, 3)), [], set()) == pytest.approx(0.2)


def test_examples_move_the_score_toward_them():
    rng = np.random.default_rng(0)
    matrix = rng.normal(size=(30, 8)).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    ids = list(range(1, 31))
    near, far = matrix[0], -matrix[0]
    prompts = matrix[1:2]
    other = matrix[2:4]
    ex = matrix[[0, 4, 5]]
    skip = {1, 5, 6}
    assert scoring.score(near, prompts, other, ex, matrix, ids, skip) > \
        scoring.score(far, prompts, other, ex, matrix, ids, skip)


@pytest.fixture
def photos(monkeypatch):
    """A photos deployment with a stand-in model: 4-d vectors, texts mapped by
    a fixed table, so a score is arithmetic rather than a download."""
    from app import purposes, recognition
    monkeypatch.setattr(settings, "PROFILE", "photos")
    table = {"a painting": [1, 0, 0, 0], "картина": [0.9, 0.1, 0, 0]}

    def embed_text(t):
        v = np.array(table.get(t.strip().lower(), [0, 0, 1, 0]), dtype=np.float32)
        return v / np.linalg.norm(v)

    def model():
        return "stand-in"
    monkeypatch.setattr(purposes, "embed_model", model)
    monkeypatch.setattr(recognition, "available", lambda: True)
    monkeypatch.setattr(recognition, "active_model", lambda: "stand-in")
    monkeypatch.setattr(recognition, "embed_text", embed_text)
    monkeypatch.setattr(recognition, "dim", lambda: 4)
    from app import similarity
    similarity.invalidate()
    yield
    similarity.invalidate()


async def _with_vector(vec) -> int:
    async with test_session_factory() as s:
        n = (await s.execute(select(Meme))).scalars().all()
        m = Meme(filename=f"p{len(n)}.png", original_filename="p.png", file_size=1, mime_type="image/png",
                 content_hash=hashlib.sha256(str(vec).encode() + bytes([len(n)])).hexdigest(),
                 uploader_id=1, embedding=np.array(vec, dtype=np.float32).tobytes(),
                 embedding_model="stand-in")
        s.add(m)
        await s.commit()
        return m.id


async def test_classify(client, rt, test_user, photos):
    painting = await _with_vector([0.95, 0.05, 0.3, 0])
    snapshot = await _with_vector([0, 0.1, 1, 0])
    gov = {**rt("hmc"), "Content-Type": "application/json"}
    req = {"uri": feed.uri(painting), "rulesets": [{"id": "art", "prompts": ["a painting", "картина"],
                                                     "examples": ["hm://hmart/picture/3"]}]}
    assert hc.classify_request_errors(req) == []
    r = await client.post("/api/hm/classify", headers=gov, json=req)
    assert r.status_code == 200, r.text
    assert hc.classify_errors(r.json(), ["art"]) == [] and r.json()["model"] == "stand-in"
    art = r.json()["scores"]["art"]
    r = await client.post("/api/hm/classify", headers=gov, json={**req, "uri": feed.uri(snapshot)})
    assert r.json()["scores"]["art"] < 0 < art
    # Who may call, and what it refuses.
    assert (await client.post("/api/hm/classify", json=req)).status_code == 401
    assert (await client.post("/api/hm/classify", headers={**rt("anna"), "Content-Type": "application/json"},
                              json=req)).status_code == 403
    assert (await client.post("/api/hm/classify", headers={**rt("hmc"), "Content-Type": "text/plain"},
                              content=b"x")).status_code == 415
    assert (await client.post("/api/hm/classify", headers=gov,
                              json={**req, "uri": feed.uri(9999)})).status_code == 404
    assert (await client.post("/api/hm/classify", headers=gov,
                              json={**req, "rulesets": [{"id": "x"}]})).status_code == 400


async def test_classify_answers_409_with_the_purpose_off(client, rt, monkeypatch):
    from app import purposes
    monkeypatch.setattr(settings, "PROFILE", "photos")

    def off():
        return None
    monkeypatch.setattr(purposes, "embed_model", off)
    r = await client.post("/api/hm/classify", headers={**rt("hmc"), "Content-Type": "application/json"},
                          json={"uri": feed.uri(1), "rulesets": [{"id": "art", "prompts": ["a painting"]}]})
    assert r.status_code == 409
    r = await client.post("/api/hm/classify", headers=rt("hmc"),
                          json={"all": True, "rulesets": [{"id": "art", "prompts": ["a painting"]}]})
    assert r.status_code == 409


# ---- classify all and portable basis (refs hmc#336) --------------------

CLASSIFY_RULES = [{"id": "art", "prompts": ["a painting"]}]


async def _all(client, rt, **patch):
    return await client.post("/api/hm/classify", headers=rt("hmc"),
                             json={"all": True, "rulesets": CLASSIFY_RULES, **patch})


def test_portable_basis_arithmetic_and_source_fallbacks():
    X = np.eye(2)
    prompts, other = X[:1], X[1:]
    basis = {"model": "stand-in", "method": "combined", "example_centroid": [1, 0],
             "other_centroid": [0, 1], "scales": {"zero_shot": 2, "few_shot": .5}}
    assert scoring.score_basis(X, prompts, other, basis).tolist() == pytest.approx([2.5, -2.5])
    few = scoring.issue_basis(None, None, X[:1], X, [1, 2], {1}, "stand-in")
    assert few["method"] == "few-shot" and few["example_centroid"] == [1, 0]
    assert few["other_centroid"] == [0, 1]
    assert scoring.score_basis(X, None, None, few).tolist() == pytest.approx([1, -1])
    combined = scoring.issue_basis(prompts, other, X[:1], X, [1, 2], {1}, "stand-in")
    assert combined["method"] == "combined"
    assert combined["scales"] == {"zero_shot": 1, "few_shot": 1}
    # A source without a usable example commits to zero-shot, with no centroids.
    assert scoring.issue_basis(prompts, other, None, X, [1, 2], set(), "stand-in") == {
        "model": "stand-in", "method": "zero-shot", "scales": {}}
    flat = scoring.issue_basis(prompts, other, X[:1], X[:1], [1], {1}, "stand-in")
    assert flat == {"model": "stand-in", "method": "zero-shot", "scales": {}}
    with pytest.raises(scoring.NoExamples):
        scoring.issue_basis(None, None, None, X, [1, 2], set(), "stand-in")


@pytest.mark.parametrize("profile", sorted(profiles.PROFILES))
async def test_all_and_single_share_scores_on_every_profile(client, rt, test_user, photos, monkeypatch, profile):
    monkeypatch.setattr(settings, "PROFILE", profile)
    first = await _with_vector([1, 0, 0, 0])
    await _with_vector([0, 0, 1, 0])
    rules = [{**CLASSIFY_RULES[0], "examples": [feed.uri(first)]}]
    response = await _all(client, rt, rulesets=rules)
    assert response.status_code == 200, response.text
    pool = response.json()
    assert hc.classify_all_errors(pool, ["art"], mount.APP_ID, 200) == []
    assert pool["basis"]["art"]["method"] == "combined"
    for row in pool["items"]:
        one = await client.post("/api/hm/classify", headers=rt("hmc"), json={
            "uri": row["from"]["uri"], "rulesets": rules, "basis": pool["basis"]})
        assert one.status_code == 200, one.text
        assert one.json() == {"model": "stand-in", "basis": pool["basis"], "scores": row["scores"]}


async def test_all_pages_numeric_order_gaps_and_additions(client, rt, test_user, photos):
    ids = [await _with_vector([1, .01 * i, .1, 0]) for i in range(12)]
    async with test_session_factory() as s:
        await s.delete(await s.get(Meme, ids[1]))
        await s.commit()
    first = await _all(client, rt, limit=2)
    assert first.status_code == 200, first.text
    page = first.json()
    basis = page["basis"]
    added = await _with_vector([0, 0, 1, 0])
    seen = []
    while True:
        assert hc.classify_all_errors(page, ["art"], mount.APP_ID, 2) == []
        assert page["basis"] == basis
        seen.extend(int(row["from"]["uri"].rsplit("/", 1)[1]) for row in page["items"])
        if page["next"] is None:
            break
        following = await _all(client, rt, limit=2, after=page["next"], basis=basis)
        assert following.status_code == 200, following.text
        page = following.json()
        assert len(seen) <= len(ids) + 1, "page failed to advance"
    assert seen == [iid for iid in ids if iid != ids[1]] + [added]
    final = await _all(client, rt, after=str(added), basis=basis)
    assert final.status_code == 200 and final.json()["items"] == [] and final.json()["next"] is None
    huge = await _all(client, rt, after="9" * 64, basis=basis)
    assert huge.status_code == 200 and huge.json()["items"] == []


async def test_supplied_basis_ignores_target_examples_and_background(client, rt, test_user, photos, monkeypatch):
    example = await _with_vector([1, 0, 0, 0])
    other = await _with_vector([0, 0, 1, 0])
    probe = await _with_vector([.8, .2, .1, 0])
    rules = [{"id": "art", "examples": [feed.uri(example)]}]
    source = (await _all(client, rt, rulesets=rules)).json()
    expected = next(row["scores"] for row in source["items"] if row["from"]["uri"] == feed.uri(probe))
    # Simulate a pool with none of the source examples or its background.
    async with test_session_factory() as s:
        for iid in (example, other):
            await s.delete(await s.get(Meme, iid))
        await s.commit()
    monkeypatch.setattr(mount, "APP_ID", "hmstress")
    await _with_vector([-1, 0, 0, 0])
    from app import recognition
    monkeypatch.setattr(recognition, "embed_text", lambda _: pytest.fail("few-shot basis must not encode prompts"))
    pool = await _all(client, rt, rulesets=rules, basis=source["basis"])
    assert pool.status_code == 200, pool.text
    assert pool.json()["basis"] == source["basis"]
    assert next(row["scores"] for row in pool.json()["items"] if row["from"]["uri"] == feed.uri(probe)) == expected
    live = await client.post("/api/hm/classify", headers=rt("hmc"), json={
        "uri": feed.uri(probe), "rulesets": rules, "basis": source["basis"]})
    assert live.status_code == 200 and live.json()["scores"] == expected
    unavailable = await _all(client, rt, rulesets=rules)
    assert unavailable.status_code == 409 and unavailable.json()["code"] == "no_examples"


async def test_one_item_against_a_supplied_basis_reads_only_its_own_row(client, rt, test_user, photos, monkeypatch):
    """hmedia#338: every upload is scored, so this must not grow with the library."""
    probe, *rest = [await _with_vector([1, i, 0, 0]) for i in range(5)]
    bare = await _with_vector([1, 0, 0, 1])
    async with test_session_factory() as s:
        (await s.get(Meme, bare)).embedding = None
        await s.commit()
    rules = [{"id": "art", "examples": [feed.uri(i) for i in rest[:2]]}]
    basis = (await _all(client, rt, rulesets=rules)).json()["basis"]
    from app import recognition
    read, real = [], recognition.to_vector
    monkeypatch.setattr(recognition, "to_vector", lambda blob: read.append(1) or real(blob))

    async def one(iid):
        return await client.post("/api/hm/classify", headers=rt("hmc"), json={
            "uri": feed.uri(iid), "rulesets": rules, "basis": basis})
    assert (await one(probe)).status_code == 200 and len(read) == 1
    missing = await one(bare)
    assert missing.status_code == 409 and missing.json()["code"] == "no_vectors"


async def test_source_zero_shot_stays_zero_shot_in_a_pool_with_examples(client, rt, test_user, photos):
    probe = await _with_vector([1, 0, 0, 0])
    rules = [{**CLASSIFY_RULES[0], "examples": [feed.uri(probe + 1)]}]
    source = (await _all(client, rt, rulesets=rules)).json()
    assert source["basis"]["art"] == {"model": "stand-in", "method": "zero-shot", "scales": {}}
    await _with_vector([0, 0, 1, 0])
    pool = (await _all(client, rt, rulesets=rules, basis=source["basis"])).json()
    assert pool["basis"] == source["basis"]
    assert pool["items"][0]["scores"] == source["items"][0]["scores"]


async def test_all_items_name_their_label(client, rt, test_user, photos):
    """Contract 1.49: a label rule's measurement takes labelled items as its positives."""
    food = await _with_vector([1, 0, 0, 0])
    plain = await _with_vector([0, 1, 0, 0])
    async with test_session_factory() as s:
        (await s.get(Meme, food)).label = "food"
        await s.commit()
    items = {i["from"]["uri"]: i for i in (await _all(client, rt)).json()["items"]}
    assert items[feed.uri(food)]["labels"] == ["food"]
    assert "labels" not in items[feed.uri(plain)]


async def test_all_coverage_excludes_unusable_vectors_and_companions(client, rt, test_user, photos):
    good = await _with_vector([1, 0, 0, 0])
    stale = await _with_vector([0, 0, 1, 0])
    missing = await _with_vector([0, 1, 0, 0])
    malformed = await _with_vector([1, 1, 0, 0])
    await _with_vector([1, 0])
    await _with_vector([float("nan"), 0, 0, 0])
    await _with_vector([0, 0, 0, 0])
    companion = await _with_vector([.7, 0, .3, 0])
    async with test_session_factory() as s:
        (await s.get(Meme, good)).is_hidden = True  # governor includes hidden primaries
        (await s.get(Meme, stale)).embedding_model = "old-model"
        (await s.get(Meme, missing)).embedding = None
        (await s.get(Meme, malformed)).embedding = b"bad"
        (await s.get(Meme, companion)).companion_of = good
        await s.commit()
    response = await _all(client, rt)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total"], body["scored"], body["missing"]) == (7, 1, 6)
    assert [row["from"]["uri"] for row in body["items"]] == [feed.uri(good)]
    assert hc.classify_all_errors(body, ["art"], mount.APP_ID) == []
    one = await client.post("/api/hm/classify", headers=rt("hmc"), json={
        "uri": feed.uri(missing), "rulesets": CLASSIFY_RULES})
    assert one.status_code == 409 and one.json()["code"] == "no_vectors"
    async with test_session_factory() as s:
        (await s.get(Meme, good)).embedding = None
        await s.commit()
    empty = await _all(client, rt)
    assert empty.status_code == 409 and hc.classify_no_vectors_errors(empty.json()) == []
    assert (empty.json()["total"], empty.json()["scored"], empty.json()["missing"]) == (7, 0, 7)


async def test_all_empty_library_reports_no_vectors(client, rt, photos):
    response = await _all(client, rt)
    assert response.status_code == 409
    assert hc.classify_no_vectors_errors(response.json()) == []
    assert response.json()["total"] == response.json()["scored"] == response.json()["missing"] == 0


async def test_all_auth_bounds_and_basis_refusals(client, rt, test_user, photos):
    await _with_vector([1, 0, 0, 0])
    body = {"all": True, "rulesets": CLASSIFY_RULES}
    assert (await client.post("/api/hm/classify", json=body)).status_code == 401
    person = rt("anna")
    assert (await client.get("/api/hm/search?q=painting", headers=person)).status_code == 200
    assert (await client.post("/api/hm/classify", headers=person, json=body)).status_code == 403
    assert (await client.post("/api/hm/classify", headers={**rt("hmc"), "Content-Type": "text/plain"}, content=b"{}")).status_code == 415
    assert (await client.post("/api/hm/classify", headers={**rt("hmc"), "Content-Type": "application/json"}, content=b" " * (hc.CLASSIFY_MAX_BYTES + 1))).status_code == 413
    for patch in ({"limit": 0}, {"limit": 501}, {"limit": True}, {"after": "bad/id"}, {"after": "abc"},
                  {"uri": feed.uri(1)}, {"rulesets": CLASSIFY_RULES * 2},
                  {"rulesets": [{"id": f"r{i}", "prompts": ["x"]} for i in range(17)]}):
        response = await _all(client, rt, **patch)
        assert response.status_code == 400, (patch, response.text)
    basis = (await _all(client, rt)).json()["basis"]
    wrong = {"art": {**basis["art"], "model": "other-model"}}
    mismatch = await _all(client, rt, basis=wrong)
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "basis_model_mismatch"
    for value in ({}, {"wrong": basis["art"]}, {"art": {**basis["art"], "method": "unknown"}},
                  {"art": {"model": "stand-in", "method": "few-shot", "scales": {}, "example_centroid": [1, 0], "other_centroid": [0, 1]}},
                  {"art": {**basis["art"], "scales": {"zero_shot": 0}}}):
        assert (await _all(client, rt, basis=value)).status_code == 400
    exact = [{"id": f"r{i}", "prompts": ["a painting"]} for i in range(16)]
    assert (await _all(client, rt, rulesets=exact, limit=500)).status_code == 200


async def test_model_change_while_scoring_cannot_return_a_stale_basis(client, rt, test_user, photos, monkeypatch):
    await _with_vector([1, 0, 0, 0])
    original = scoring.score_basis
    from app import recognition
    def changed(*args):
        result = original(*args)
        monkeypatch.setattr(recognition, "active_model", lambda: "changed-model")
        return result
    monkeypatch.setattr(scoring, "score_basis", changed)
    response = await _all(client, rt)
    assert response.status_code == 409 and response.json()["code"] == "basis_model_mismatch"


async def test_text_embedding_failure_is_unavailable_not_a_zero_score(client, rt, test_user, photos, monkeypatch):
    await _with_vector([1, 0, 0, 0])
    from app import recognition
    monkeypatch.setattr(recognition, "embed_text", lambda _: None)
    basis = {"art": {"model": "stand-in", "method": "zero-shot", "scales": {}}}
    for patch in ({}, {"basis": basis}):
        response = await _all(client, rt, **patch)
        assert response.status_code == 409 and "scores" not in response.json()


# ---- video through ingest (HMC#256: "no app takes video/quicktime") ------

@pytest.mark.parametrize("has_ffmpeg", [True, False])
async def test_video_is_declared_only_where_it_can_be_stored(client, monkeypatch, has_ffmpeg):
    from app import media
    monkeypatch.setattr(media, "available", lambda: has_ffmpeg)
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert hc.routing_doc_errors(doc) == []
    accepts = doc["ingest"]["accepts"]
    assert ("video/quicktime" in accepts) == has_ffmpeg and "video/*" not in accepts
    assert (doc["ingest"]["max_bytes"] >= settings.MAX_VIDEO_SIZE) == has_ffmpeg


def test_sniff_names_an_iphone_mov_and_an_mp4():
    from app.api.routing import sniff
    assert sniff(b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00") == "video/quicktime"
    assert sniff(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00") == "video/mp4"
    assert sniff(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00") == "image/heic"
    assert sniff(b"\x1a\x45\xdf\xa3\x01") == "video/webm"


async def test_ingest_refuses_video_where_ffmpeg_is_missing(client, rt, monkeypatch):
    from app import media
    monkeypatch.setattr(media, "available", lambda: False)
    r = await _ingest(client, rt, body=b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 64,
                      name="IMG_0001.MOV", ctype="video/quicktime")
    assert r.status_code == 415


async def test_ingest_stores_an_iphone_mov(client, rt):
    from app import media
    if not media.available():
        pytest.skip("ffmpeg/ffprobe are not installed in this environment")
    from tests.test_video import a_video
    body = a_video()
    r = await _ingest(client, rt, body=body, name="IMG_0001.MOV", ctype="video/quicktime")
    assert r.status_code == 201, r.text
    assert hc.ingest_errors(r.json(), mount.APP_ID) == []
    async with test_session_factory() as s:
        m = await s.get(Meme, int(r.json()["from"]["uri"].rsplit("/", 1)[1]))
    assert m.mime_type == "video/mp4" and m.source == "ingest"
    # Sent with no type at all, the bytes say what it is.
    r = await _ingest(client, rt, body=a_video(colour="blue"), name="clip", ctype="application/octet-stream")
    assert r.status_code == 201, r.text


async def test_ingest_takes_a_video_over_the_browser_ceiling_from_disk(client, rt, monkeypatch):
    """HMC#259: HMC delivers phone videos over the LAN, so the edge-bound 50 MB
    browser ceiling does not apply; the contract's max_bytes does, and the
    video goes to the store by rename, never whole in memory."""
    import os
    from app import media, storage
    from app.api import routing as r_mod
    if not media.available():
        pytest.skip("ffmpeg/ffprobe are not installed in this environment")
    from tests.test_video import a_video
    body = a_video(colour="green")
    monkeypatch.setattr(settings, "MAX_VIDEO_SIZE", 64)          # the browser path's ceiling
    assert r_mod.declaration()["ingest"]["max_bytes"] == settings.MAX_INGEST_VIDEO_SIZE
    r = await _ingest(client, rt, body=body, name="IMG_0002.MOV", ctype="video/quicktime")
    assert r.status_code == 201, r.text
    async with test_session_factory() as s:
        m = await s.get(Meme, int(r.json()["from"]["uri"].rsplit("/", 1)[1]))
    assert m.file_size == len(body) and m.content_hash == hashlib.sha256(body).hexdigest()
    with open(storage.resolve(settings.UPLOAD_DIR, m.filename, m.content_hash), "rb") as f:
        assert f.read() == body
    spool = os.path.join(settings.UPLOAD_DIR, ".ingest")
    assert os.listdir(spool) == [], "the spool is moved into the store, not left behind"

    monkeypatch.setattr(settings, "MAX_INGEST_VIDEO_SIZE", 64)
    r = await _ingest(client, rt, body=a_video(colour="red"), name="IMG_0003.MOV",
                      ctype="video/quicktime")
    assert r.status_code == 413
    assert os.listdir(spool) == [], "a refused upload leaves nothing on disk"
    assert not any(".ingest" in p for p in storage.iter_files(settings.UPLOAD_DIR))


async def test_uploads_are_decoded_a_few_at_a_time(client, rt, monkeypatch):
    """HMC#259: ten phone photos at once took hmfoto past 3 GiB, five kills in an
    evening. `_store_upload` admits UPLOAD_WORKERS at a time; the rest wait."""
    import asyncio
    from app.api import memes
    monkeypatch.setattr(settings, "UPLOAD_WORKERS", 2)
    monkeypatch.setattr(memes, "_HEAVY", None)
    live = peak = 0

    async def slow(*a, **k):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.02)
        live -= 1
        return {}

    monkeypatch.setattr(memes, "_store_upload_unbounded", slow)
    await asyncio.gather(*(memes._store_upload(None, 1, None) for _ in range(8)))
    assert peak == 2


def test_temporary_files_go_to_disk_not_tmpfs(tmp_path, monkeypatch):
    """Starlette spools an upload to tempfile's directory, which in the pod is a
    memory-backed /tmp: every file in flight counted against the limit."""
    import os
    import tempfile
    from app import storage
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    (tmp_path / ".ingest").mkdir()
    (tmp_path / ".ingest" / "left-by-a-kill").write_bytes(b"x")
    d = storage.use_disk_for_temp(str(tmp_path))
    assert tempfile.gettempdir() == d == os.path.join(str(tmp_path), ".tmp")
    assert not (tmp_path / ".ingest").exists()


@pytest.mark.skipif(not __import__('app.media', fromlist=['available']).available(), reason="ffmpeg required")
async def test_3gp_ingest_declared_retry_playback_and_undo(client, rt, tmp_path):
    import subprocess
    from app import media
    source = tmp_path / "synthetic.3gp"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=orange:s=176x144:d=1", "-c:v", "h263", str(source)],
                   check=True, capture_output=True, timeout=30)
    body = source.read_bytes()
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert "video/3gpp" in doc["ingest"]["accepts"]
    responses = [await _ingest(client, rt, body=body, name="synthetic.3gp", ctype=ctype)
                 for ctype in ("video/3gpp", "application/octet-stream")]
    assert [r.status_code for r in responses] == [201, 200], [r.text for r in responses]
    assert responses[0].json()["from"] == responses[1].json()["from"]
    assert responses[1].json()["duplicate"] is True
    uri = responses[0].json()["from"]["uri"]
    mid = uri.rsplit("/", 1)[1]
    playback = await client.get(f"/api/memes/{mid}/file", headers=rt("anna"))
    assert playback.status_code == 200 and playback.headers["content-type"] == "video/mp4"
    assert (await client.delete("/api/hm/resolve", params={"uri": uri}, headers=rt("anna"))).status_code == 204
    assert (await client.get("/api/hm/resolve", params={"uri": uri}, headers=rt("anna"))).status_code == 404
