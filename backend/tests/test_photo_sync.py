"""The photo library a device follows (contract 1.66 §17, app/api/photo_sync.py): proof by the
receipt's uri, the 30-day bin gated on the board, and deletes with their origin. Synthetic
pictures only; two people, so every answer is checked against the other person's library."""
import hashlib
import io
from datetime import datetime, timedelta

import pytest
from PIL import Image

from app import feed, runtime
from app.api import photo_sync
from app.config import settings
from app.models import PhotoBin
from tests.conftest import test_session_factory

P = "/api/hm/photo-sync"
BEFORE = "2026-01-01T00:00:00Z"
ON = "2026-06-01T00:00:00Z"
SEEN = "2026-07-01T00:00:00Z"


def auth(token, **extra):
    return {"Authorization": f"Bearer {token}", **extra}


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


def boards(**people):
    """HMC's app state `sync_boards`: `testuser=(revision, deleted_items value)`."""
    runtime.STATE.sync_boards = {
        sub: {"revision": rev, "sync": True,
              "rows": {"new_items": {"value": "to_hmfoto", "since": ON},
                       "deleted_items": {"value": value, "since": None if value == "off" else ON}},
              "cleanup": {"after_days": None, "keep_favourites": True, "since": None}}
        for sub, (rev, value) in people.items()}


async def upload(client, token, color):
    b = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(b, "PNG")
    data = b.getvalue()
    r = await client.post("/api/memes/", headers=auth(token),
                          files={"file": ("synthetic.png", data, "image/png")})
    assert r.status_code == 200, r.text
    return feed.uri(r.json()["id"]), hashlib.sha256(data).hexdigest()


async def proof(client, token, *pairs):
    r = await client.post(f"{P}/proof", headers=auth(token),
                          json={"items": [{"uri": u, "sha256": s} for u, s in pairs]})
    assert r.status_code == 200, r.text
    return [i["state"] for i in r.json()["items"]], r.json()["items"]


async def bin_(client, token, rev, *items, key=None, confirmed=False, device="phone-1"):
    h = auth(token, **{"X-HM-Board": str(rev)}, **({"Idempotency-Key": key} if key else {}))
    return await client.post(f"{P}/bin", headers=h, json={
        "device": device, "confirmed": confirmed,
        "items": [{"uri": u, "sha256": s, "deleted": d} for u, s, d in items]})


async def test_document_declares_photo_sync(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.29"
    assert doc["photo_sync"] == {"path": "api/hm/photo-sync", "rows": photo_sync.ROWS, "corrections": True}


async def test_proof_by_receipt_uri_never_by_bytes_elsewhere(client, auth_token, admin_token):
    a, sa = await upload(client, auth_token, "orange")
    b, sb = await upload(client, admin_token, "blue")
    states, items = await proof(client, auth_token, (a, sa), (a, sb), (b, sb), ("hm://x/y/1", sa))
    assert states == ["live", "mismatch", "unknown", "unknown"]
    assert items[0]["part"] == "original" and items[0]["delivered"].endswith("Z")
    assert items[1]["part"] is None and items[1]["delivered"] is None
    assert (await client.delete(f"/api/memes/{a.rsplit('/', 1)[1]}", headers=auth(auth_token))).status_code == 200
    assert (await client.delete(f"/api/memes/{b.rsplit('/', 1)[1]}", headers=auth(admin_token))).status_code == 200
    # Deleted is `gone` to its owner and still `unknown` to anybody else.
    assert (await proof(client, auth_token, (a, sa), (b, sb)))[0] == ["gone", "unknown"]


async def test_bin_refuses_a_stale_or_closed_board(client, auth_token):
    a, sa = await upload(client, auth_token, "orange")
    r = await bin_(client, auth_token, 0, (a, sa, SEEN))
    assert r.status_code == 409 and r.json()["revision"] == 0      # no board saved
    boards(testuser=(3, "to_device"))
    r = await bin_(client, auth_token, 3, (a, sa, SEEN))
    assert r.status_code == 409 and r.json()["revision"] == 3      # the row stops at the device
    boards(testuser=(4, "both"))
    r = await bin_(client, auth_token, 3, (a, sa, SEEN))
    assert r.status_code == 409 and r.json()["revision"] == 4      # an older policy
    assert (await proof(client, auth_token, (a, sa)))[0] == ["live"]
    assert (await client.post(f"{P}/bin", headers=auth(auth_token),
                              json={"device": "p", "items": [{"uri": a, "sha256": sa, "deleted": SEEN}]})
            ).status_code == 400


async def test_bin_per_item_results_and_isolation(client, auth_token, admin_token):
    boards(testuser=(1, "to_hmfoto"), admin=(1, "both"))
    a, sa = await upload(client, auth_token, "orange")
    b, sb = await upload(client, auth_token, "green")
    c, sc = await upload(client, auth_token, "purple")
    o, so = await upload(client, admin_token, "blue")
    r = await bin_(client, auth_token, 1, (a, sa, SEEN), (b, sa, SEEN), (c, sc, BEFORE), (o, so, SEEN))
    assert r.status_code == 200, r.text
    got = [(i["result"], i["reason"]) for i in r.json()["items"]]
    assert got == [("binned", None), ("refused", "mismatch"), ("refused", "before_since"),
                   ("refused", "unknown")]
    first = r.json()["items"][0]["expires"]
    again = (await bin_(client, auth_token, 1, (a, sa, SEEN))).json()["items"][0]
    assert again["result"] == "already_binned" and again["expires"] == first
    # Binned is hidden from everyone, its owner's proof says so, the other person's is untouched.
    aid = a.rsplit("/", 1)[1]
    assert (await client.get(f"/api/memes/{aid}", headers=auth(auth_token))).status_code == 404
    assert (await client.get(f"/api/memes/{aid}", headers=auth(admin_token))).status_code == 404
    assert (await proof(client, auth_token, (a, sa)))[0] == ["binned"]
    assert (await proof(client, admin_token, (a, sa), (o, so)))[0] == ["unknown", "live"]
    page = (await client.get(f"{P}/bin", headers=auth(auth_token))).json()
    assert [(i["uri"], i["device"]) for i in page["items"]] == [(a, "phone-1")] and page["next"] is None
    assert (await client.get(f"{P}/bin", headers=auth(admin_token))).json()["items"] == []
    # A bin move records nothing for the devices.
    assert (await client.get(f"{P}/deletes", headers=auth(auth_token))).json()["deletes"] == []


async def test_burst_needs_confirmation(client, auth_token):
    boards(testuser=(1, "to_hmfoto"))
    a, sa = await upload(client, auth_token, "orange")
    many = [(a, sa, SEEN)] * (photo_sync.BURST + 1)
    r = await bin_(client, auth_token, 1, *many)
    assert r.status_code == 409 and r.json() == {"error": "burst", "count": photo_sync.BURST + 1}
    assert (await proof(client, auth_token, (a, sa)))[0] == ["live"]
    r = await bin_(client, auth_token, 1, *many, confirmed=True)
    assert [i["result"] for i in r.json()["items"]][:2] == ["binned", "already_binned"]


async def test_replay_answers_the_stored_answer_and_a_refusal_runs_again(client, auth_token):
    a, sa = await upload(client, auth_token, "orange")
    boards(testuser=(2, "both"))
    stale = await bin_(client, auth_token, 1, (a, sa, SEEN), key="k-1")
    assert stale.status_code == 409
    first = await bin_(client, auth_token, 2, (a, sa, SEEN), key="k-1")
    assert first.status_code == 200 and first.json()["items"][0]["result"] == "binned"
    replay = await bin_(client, auth_token, 2, (a, sa, SEEN), key="k-1")
    assert replay.json() == first.json()            # not `already_binned`: the action ran once


async def test_restore_and_expiry(client, auth_token, admin_token):
    boards(testuser=(1, "to_hmfoto"))
    a, sa = await upload(client, auth_token, "orange")
    b, sb = await upload(client, auth_token, "green")
    assert (await bin_(client, auth_token, 1, (a, sa, SEEN), (b, sb, SEEN))).status_code == 200
    r = await client.post(f"{P}/bin/restore", headers=auth(admin_token), json={"uris": [a]})
    assert r.json()["items"] == [{"uri": a, "result": "not_binned"}]          # not theirs
    r = await client.post(f"{P}/bin/restore", headers=auth(auth_token, **{"Idempotency-Key": "r-1"}),
                          json={"uris": [a]})
    assert r.json()["items"] == [{"uri": a, "result": "restored"}]
    assert (await proof(client, auth_token, (a, sa)))[0] == ["live"]
    assert (await client.get(f"/api/memes/{a.rsplit('/', 1)[1]}", headers=auth(auth_token))).status_code == 200
    # Past 30 days: a restore says expired, the purge removes it for good and records nothing.
    async with test_session_factory() as db:
        row = (await db.execute(PhotoBin.__table__.select().where(PhotoBin.purged_at.is_(None)))).first()
        await db.execute(PhotoBin.__table__.update().where(PhotoBin.id == row.id)
                         .values(expires=datetime.utcnow() - timedelta(seconds=1)))
        await db.commit()
    r = await client.post(f"{P}/bin/restore", headers=auth(auth_token), json={"uris": [b]})
    assert r.json()["items"] == [{"uri": b, "result": "expired"}]
    async with test_session_factory() as db:
        assert await photo_sync.purge(db) == 1
    assert (await proof(client, auth_token, (b, sb)))[0] == ["gone"]
    r = await client.post(f"{P}/bin/restore", headers=auth(auth_token), json={"uris": [b]})
    assert r.json()["items"] == [{"uri": b, "result": "expired"}]
    assert (await client.get(f"{P}/bin", headers=auth(auth_token))).json()["items"] == []
    assert (await client.get(f"{P}/deletes", headers=auth(auth_token))).json()["deletes"] == []


async def test_deletes_carry_origin_and_never_replay(client, auth_token, admin_token):
    a, _ = await upload(client, auth_token, "orange")
    b, _ = await upload(client, auth_token, "green")
    c, _ = await upload(client, auth_token, "purple")
    d, _ = await upload(client, auth_token, "blue")
    idof = lambda u: u.rsplit("/", 1)[1]
    # Board off: an app delete reaches no device; turning the row on later does not replay it.
    assert (await client.delete(f"/api/memes/{idof(a)}", headers=auth(auth_token))).status_code == 200
    boards(testuser=(1, "to_device"))
    assert (await client.delete(f"/api/memes/{idof(b)}?device=true", headers=auth(auth_token))).status_code == 200
    # An admin's delete of the person's item follows the owner's board, under the owner.
    assert (await client.delete(f"/api/memes/{idof(c)}", headers=auth(admin_token))).status_code == 200
    boards(testuser=(2, "to_hmfoto"))
    assert (await client.delete(f"/api/memes/{idof(d)}", headers=auth(auth_token))).status_code == 200
    page = (await client.get(f"{P}/deletes", headers=auth(auth_token), params={"limit": 1})).json()
    assert [(x["uri"], x["origin"], x["kind"]) for x in page["deletes"]] == [(b, "explicit", "item")]
    rest = (await client.get(f"{P}/deletes", headers=auth(auth_token), params={"after": page["next"]})).json()
    assert [(x["uri"], x["origin"]) for x in rest["deletes"]] == [(c, "board")] and rest["next"] is None
    assert (await client.get(f"{P}/deletes", headers=auth(admin_token))).json()["deletes"] == []


async def test_other_profiles_have_no_photo_library(client, auth_token, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get(f"{P}/deletes", headers=auth(auth_token))).status_code == 404
    assert "photo_sync" not in (await client.get("/.well-known/hm-app.json")).json()
