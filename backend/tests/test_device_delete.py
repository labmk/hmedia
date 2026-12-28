"""An explicit delete request is durable and scoped to the uploading account."""
import io
import pytest
from PIL import Image
from app import feed, mount
from app.config import settings
from app.models import DeviceDeleteRequest
from tests.conftest import test_session_factory


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def upload(client, token, color):
    b = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(b, "PNG")
    r = await client.post("/api/memes/", headers=auth(token),
                          files={"file": ("synthetic.png", b.getvalue(), "image/png")})
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


async def page(client, token, **params):
    r = await client.get("/api/memes/device-delete-requests", headers=auth(token), params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_archive_delete_and_receipt_undo_never_request_device_deletion(client, auth_token):
    a = await upload(client, auth_token, "orange")
    b = await upload(client, auth_token, "blue")
    assert (await client.delete(f"/api/memes/{a}", headers=auth(auth_token))).status_code == 200
    assert (await client.delete("/api/hm/resolve", params={"uri": feed.uri(b)},
                                headers=auth(auth_token))).status_code == 204
    assert (await page(client, auth_token))["requests"] == []


async def test_device_delete_survives_item_and_replays_per_account(client, auth_token, admin_token):
    a = await upload(client, auth_token, "orange")
    b = await upload(client, auth_token, "blue")
    for mid in (a, b):
        r = await client.delete(f"/api/memes/{mid}?device=true", headers=auth(auth_token))
        assert r.status_code == 200, r.text
    first = await page(client, auth_token, limit=1)
    assert len(first["requests"]) == 1 and first["requests"][0]["uri"] == feed.uri(a)
    # A new database session and a replaying device see the same durable intent.
    async with test_session_factory() as s:
        assert await s.get(DeviceDeleteRequest, first["next"]) is not None
    assert await page(client, auth_token, limit=1) == first
    second = await page(client, auth_token, after=first["next"], limit=1)
    assert second["requests"][0]["uri"] == feed.uri(b)
    assert second["next"] > first["next"]
    assert await page(client, auth_token, after=second["next"]) == {"requests": [], "next": second["next"]}
    assert (await page(client, admin_token))["requests"] == []
    assert (await client.get(f"/api/memes/{a}", headers=auth(auth_token))).status_code == 404
    c = await upload(client, auth_token, "orange")
    assert c != a
    assert (await page(client, auth_token))["requests"][0]["uri"] != feed.uri(c)


async def test_admin_cannot_request_other_accounts_device_delete(client, auth_token, admin_token):
    mid = await upload(client, auth_token, "orange")
    r = await client.delete(f"/api/memes/{mid}?device=true", headers=auth(admin_token))
    assert r.status_code == 403
    assert (await client.get(f"/api/memes/{mid}", headers=auth(auth_token))).status_code == 200
    assert (await page(client, auth_token))["requests"] == []


async def test_native_and_bulk_delete_record_intent(client, auth_token):
    a = await upload(client, auth_token, "orange")
    b = await upload(client, auth_token, "blue")
    r = await client.delete(f"/api/hm/items/{a}?device=true", headers=auth(auth_token))
    assert r.status_code == 204, r.text
    r = await client.post("/api/bulk/delete", headers=auth(auth_token),
                          json={"ids": [b], "confirm_count": 1, "device": True})
    assert r.status_code == 200 and r.json()["deleted"] == 1, r.text
    assert [x["uri"] for x in (await page(client, auth_token))["requests"]] == [feed.uri(a), feed.uri(b)]


async def test_feed_requires_person_and_bounds_cursor(client, auth_token):
    assert (await client.get("/api/memes/device-delete-requests")).status_code == 401
    for params in ({"after": -1}, {"limit": 0}, {"limit": 501}):
        r = await client.get("/api/memes/device-delete-requests", headers=auth(auth_token), params=params)
        assert r.status_code == 422


async def test_non_photo_profile_refuses_device_requests(client, auth_token, monkeypatch):
    mid = await upload(client, auth_token, "orange")
    monkeypatch.setattr(settings, "PROFILE", "memes")
    r = await client.delete(f"/api/memes/{mid}?device=true", headers=auth(auth_token))
    assert r.status_code == 403
    assert (await client.get("/api/memes/device-delete-requests", headers=auth(auth_token))).status_code == 404
