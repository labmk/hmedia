"""Album sync from a device (contract 1.67 §17 Albums, app/api/photo_sync.py `albums`): the
person's own albums only, each op gated by its board row, create found again by `source`,
deltas that let two devices both land, album delete that keeps the photos. Synthetic pictures,
two people."""
import pytest

from app import runtime
from app.config import settings
from tests.test_photo_sync import ON, auth, upload

P = "/api/hm/photo-sync/albums"


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


def boards(rev=3, sync=True, **rows):
    """Both people's boards; every album row `both` unless named."""
    values = {"new_items": "to_hmfoto", "new_albums": "both", "album_contents": "both",
              "deleted_items": "off", "deleted_albums": "both", **rows}
    runtime.STATE.sync_boards = {
        sub: {"revision": rev, "sync": sync,
              "rows": {r: {"value": v, "since": None if v == "off" else ON} for r, v in values.items()},
              "cleanup": {"after_days": None, "keep_favourites": True, "since": None}}
        for sub in ("testuser", "admin")}


async def send(client, token, *ops, rev=3, key=None, device="phone-1"):
    h = auth(token, **{"X-HM-Board": str(rev)}, **({"Idempotency-Key": key} if key else {}))
    return await client.post(P, headers=h, json={"device": device, "ops": list(ops)})


async def ok(client, token, *ops, **kw):
    r = await send(client, token, *ops, **kw)
    assert r.status_code == 200, r.text
    return r.json()["ops"]


async def album(client, token, u):
    r = await client.get(f"/api/hm/collections/{u.rsplit('/', 1)[1]}", headers=auth(token))
    assert r.status_code == 200, r.text
    return r.json()


async def test_create_by_source_answers_existing_after_a_reinstall(client, auth_token):
    boards()
    a, _ = await upload(client, auth_token, "orange")
    made = await ok(client, auth_token, {"op": "create", "source": "L1/album", "title": "Trip", "items": [a]})
    assert made[0]["result"] == "done"
    again = await ok(client, auth_token, {"op": "create", "source": "L1/album", "title": "Other", "items": []})
    assert again == [{"result": "existing", "reason": None, "uri": made[0]["uri"]}]
    item = await album(client, auth_token, made[0]["uri"])
    assert item["title"] == "Trip" and item["items"] == [a] and item["mine"] is True


async def test_concurrent_adds_and_removes_both_land(client, auth_token):
    boards()
    a, _ = await upload(client, auth_token, "red")
    b, _ = await upload(client, auth_token, "green")
    c, _ = await upload(client, auth_token, "blue")
    u = (await ok(client, auth_token, {"op": "create", "source": "s1", "title": "T", "items": [a]}))[0]["uri"]
    await ok(client, auth_token, {"op": "add", "album": u, "items": [b]}, device="phone-1")
    await ok(client, auth_token, {"op": "add", "album": u, "items": [c, b]}, device="ipad")
    assert (await album(client, auth_token, u))["items"] == [a, b, c]
    await ok(client, auth_token, {"op": "remove", "album": u, "items": [a]}, device="ipad")
    await ok(client, auth_token, {"op": "remove", "album": u, "items": [a, b]}, device="phone-1")
    assert (await album(client, auth_token, u))["items"] == [c]
    await ok(client, auth_token, {"op": "remove", "album": u, "items": [c]})
    emptied = await album(client, auth_token, u)
    assert emptied["items"] == [] and emptied["count"] == 0


async def test_rename_later_wins_and_delete_keeps_photos(client, auth_token):
    boards()
    a, sa = await upload(client, auth_token, "purple")
    u = (await ok(client, auth_token, {"op": "create", "source": "s2", "title": "One", "items": [a]}))[0]["uri"]
    await ok(client, auth_token, {"op": "rename", "album": u, "title": "Two"},
             {"op": "rename", "album": u, "title": "Three"})
    assert (await album(client, auth_token, u))["title"] == "Three"
    out = await ok(client, auth_token, {"op": "delete", "album": u}, {"op": "add", "album": u, "items": [a]})
    assert [o["result"] for o in out] == ["done", "refused"] and out[1]["reason"] == "gone"
    r = await client.post("/api/hm/photo-sync/proof", headers=auth(auth_token), json={"items": [{"uri": a, "sha256": sa}]})
    assert r.json()["items"][0]["state"] == "live"
    walk = (await client.get("/api/hm/sync?since=0", headers=auth(auth_token))).json()["changes"]
    assert {"uri": u, "rev": walk[-1]["rev"], "deleted": True} in walk


async def test_another_persons_album_is_unknown_and_not_mine(client, auth_token, admin_token):
    boards()
    a, _ = await upload(client, admin_token, "black")
    theirs = (await ok(client, admin_token, {"op": "create", "source": "s3", "title": "Admin's", "items": [a]}))[0]["uri"]
    assert (await album(client, auth_token, theirs))["mine"] is False
    out = await ok(client, auth_token, {"op": "rename", "album": theirs, "title": "Mine now"},
                   {"op": "delete", "album": theirs}, {"op": "add", "album": "hm://x/collection/9", "items": []})
    assert [(o["result"], o["reason"]) for o in out] == [("refused", "unknown")] * 3
    # The same source under another person is another album.
    mine = await ok(client, auth_token, {"op": "create", "source": "s3", "title": "Mine", "items": [a]})
    assert mine[0]["result"] == "done" and mine[0]["uri"] != theirs
    assert (await album(client, admin_token, theirs))["title"] == "Admin's"


async def test_each_op_gated_by_its_row_and_the_board_gates_the_batch(client, auth_token):
    boards(album_contents="to_device", deleted_albums="off")
    a, _ = await upload(client, auth_token, "white")
    out = await ok(client, auth_token, {"op": "create", "source": "s4", "title": "G", "items": [a]},
                   {"op": "add", "album": "hm://x/collection/1", "items": [a]},
                   {"op": "delete", "album": "hm://x/collection/1"}, {"op": "frobnicate"},
                   {"op": "rename", "album": "hm://x/collection/1"})
    assert [(o["result"], o["reason"]) for o in out] == [
        ("done", None), ("refused", "row_off"), ("refused", "row_off"), ("refused", "invalid"), ("refused", "row_off")]
    boards()
    bad = await ok(client, auth_token, {"op": "rename", "album": out[0]["uri"], "title": " "})
    assert bad[0]["reason"] == "invalid"
    stale = await send(client, auth_token, {"op": "rename", "album": out[0]["uri"], "title": "X"}, rev=2)
    assert stale.status_code == 409 and stale.json()["revision"] == 3
    boards(sync=False)
    off = await send(client, auth_token, {"op": "rename", "album": out[0]["uri"], "title": "X"})
    assert off.status_code == 409
    boards()
    assert (await album(client, auth_token, out[0]["uri"]))["title"] == "G"


async def test_a_replayed_batch_writes_once(client, auth_token):
    boards()
    a, _ = await upload(client, auth_token, "cyan")
    first = await send(client, auth_token, {"op": "create", "source": "s5", "title": "R", "items": [a]}, key="k-albums-1")
    again = await send(client, auth_token, {"op": "create", "source": "s5", "title": "R", "items": [a]}, key="k-albums-1")
    assert first.json() == again.json() and first.json()["ops"][0]["result"] == "done"
    rev = (await client.get(f"/api/hm/collections/{first.json()['ops'][0]['uri'].rsplit('/', 1)[1]}",
                            headers=auth(auth_token))).headers["ETag"]
    await send(client, auth_token, {"op": "add", "album": first.json()["ops"][0]["uri"], "items": [a]})
    same = (await client.get(f"/api/hm/collections/{first.json()['ops'][0]['uri'].rsplit('/', 1)[1]}",
                             headers=auth(auth_token))).headers["ETag"]
    assert rev == same   # an add of a member already in writes nothing
