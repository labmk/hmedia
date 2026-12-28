"""Corrections for a device (contract 1.70 §17 Corrections, app/api/photo_corrections.py):
review by the hm token, the versions feed every route writes, and the file by uri and digest.
Invented scenes from the engine tests; two people, so every answer is checked against the other."""
import asyncio
import hashlib

import pytest

cv2 = pytest.importorskip("cv2")

from app import feed, jobs  # noqa: E402
from app.config import settings  # noqa: E402
from tests.test_correction import DUST, add_dust, scene  # noqa: E402
from tests.test_corrections_store import jpeg, row, upload  # noqa: E402

P = "/api/hm/photo-sync"


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


def h(token, **extra):
    return {"Authorization": f"Bearer {token}", **extra}


async def dusty(client, token, seed=1):
    mid = await upload(client, token, f"dusty{seed}.jpg", jpeg(add_dust(scene(seed), DUST)))
    r = await client.post("/api/corrections/runs", headers=h(token), json={"ids": [mid]})
    await asyncio.wait_for(jobs._run_correction(r.json()["job"]["id"]), timeout=60)
    return mid


async def versions(client, token):
    r = await client.get(f"{P}/versions", headers=h(token))
    assert r.status_code == 200, r.text
    return r.json()["versions"]


async def test_review_and_write_back(client, auth_token):
    mid = await dusty(client, auth_token)
    uri, meme = feed.uri(mid), await row(mid)
    r = await client.get(f"{P}/corrections", headers=h(auth_token))
    items = r.json()["items"]
    assert items and r.json()["next"] is None
    assert {i["uri"] for i in items} == {uri} and {i["sha256"] for i in items} == {meme.content_hash}
    assert all(i["auto"] and i["state"] == "proposed" and i["kind"] == "dust" for i in items)
    p = await client.get(f"{P}/corrections/{items[0]['id']}/preview?side=after", headers=h(auth_token))
    assert p.status_code == 200 and p.headers["content-type"] == "image/png"

    r = await client.post(f"{P}/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    meme = await row(mid)
    assert r.json() == {"accepted": len(items), "photos": 1,
                        "versions": [{"uri": uri, "corrected": meme.corrected_hash}]}
    feed_ = await versions(client, auth_token)
    assert [(v["uri"], v["sha256"], v["corrected"]) for v in feed_] == [(uri, meme.content_hash, meme.corrected_hash)]
    f = await client.get(f"{P}/versions/file", headers=h(auth_token), params={"uri": uri, "corrected": meme.corrected_hash})
    assert f.status_code == 200 and hashlib.sha256(f.content).hexdigest() == meme.corrected_hash
    assert f.headers["etag"] == f'"{meme.corrected_hash}"'
    accepted = (await client.get(f"{P}/corrections?state=accepted", headers=h(auth_token))).json()["items"]
    assert len(accepted) == len(items)

    # A revert on the web is a feed entry too, and the old digest is `changed`.
    await client.post(f"/api/corrections/memes/{mid}/revert", headers=h(auth_token))
    feed_ = await versions(client, auth_token)
    assert [v["corrected"] for v in feed_] == [meme.corrected_hash, None]
    f = await client.get(f"{P}/versions/file", headers=h(auth_token), params={"uri": uri, "corrected": meme.corrected_hash})
    assert f.status_code == 404 and f.json() == {"error": "changed"}


async def test_decide_reasons_replay_and_reject(client, auth_token):
    mid = await dusty(client, auth_token, seed=2)
    items = (await client.get(f"{P}/corrections", headers=h(auth_token))).json()["items"]
    first = items[0]["id"]
    body = {"decisions": [{"id": first, "decision": "accept"}, {"id": 999999, "decision": "accept"},
                          {"id": first, "decision": "maybe"}]}
    r = await client.post(f"{P}/corrections/decide", headers=h(auth_token, **{"Idempotency-Key": "d1"}), json=body)
    got = r.json()
    assert [(i["result"], i["reason"], i["state"]) for i in got["items"]] == [
        ("done", None, "accepted"), ("refused", "unknown", None), ("refused", "invalid", None)]
    assert len(got["versions"]) == 1 and got["versions"][0]["corrected"]
    again = await client.post(f"{P}/corrections/decide", headers=h(auth_token, **{"Idempotency-Key": "d1"}), json=body)
    assert again.json() == got
    assert len(await versions(client, auth_token)) == 1

    # Accepting it again changes nothing; rejecting it takes it out of the version.
    r = await client.post(f"{P}/corrections/decide", headers=h(auth_token),
                          json={"decisions": [{"id": first, "decision": "accept"}]})
    assert r.json()["versions"] == []
    r = await client.post(f"{P}/corrections/decide", headers=h(auth_token),
                          json={"decisions": [{"id": first, "decision": "reject"}]})
    assert r.json()["items"][0]["state"] == "rejected"
    assert r.json()["versions"] == [{"uri": feed.uri(mid), "corrected": None}]
    assert (await row(mid)).corrected_hash is None


async def test_another_person_sees_nothing(client, auth_token, admin_token):
    mid = await dusty(client, auth_token, seed=3)
    uri = feed.uri(mid)
    first = (await client.get(f"{P}/corrections", headers=h(auth_token))).json()["items"][0]["id"]
    await client.post(f"{P}/corrections/accept-above", headers=h(auth_token), json={"min_confidence": 0})
    corrected = (await row(mid)).corrected_hash
    # An admin's phone is a person's phone: their own items only (as albums, 1.67).
    assert (await client.get(f"{P}/corrections?state=accepted", headers=h(admin_token))).json()["items"] == []
    assert (await client.get(f"{P}/corrections/{first}/preview", headers=h(admin_token))).status_code == 404
    r = await client.post(f"{P}/corrections/decide", headers=h(admin_token),
                          json={"decisions": [{"id": first, "decision": "reject"}]})
    assert r.json()["items"][0]["reason"] == "unknown"
    assert await versions(client, admin_token) == []
    f = await client.get(f"{P}/versions/file", headers=h(admin_token), params={"uri": uri, "corrected": corrected})
    assert f.status_code == 404 and f.json() == {"error": "unknown"}
    assert (await row(mid)).corrected_hash == corrected


async def test_not_on_a_meme_archive(client, auth_token, monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert (await client.get(f"{P}/versions", headers=h(auth_token))).status_code == 404
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert "photo_sync" not in doc
