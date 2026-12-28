"""Hidden means hidden, and bulk means the rows that were ticked.

The bulk verbs are HMC's menu nodes (HMC#557): `/api/menu/items`, the
governor's token only; the admin list they once sat beside is gone.

`hide` is not a soft delete: an admin still sees it, marked, and can put it
back. Everybody else gets a 404 from EVERY route that can reach it - and there
are six, which is exactly the shape where a rule is applied to four and quietly
contradicted by the other two. Hiding something from the grid while leaving it
readable at /api/memes/<id>/file is not hiding it.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from tests import hmc


def an_image(colour=(20, 90, 160), size=(80, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


async def _upload(client, token, name, colour):
    resp = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (name, an_image(colour), "image/jpeg")})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def _hide(client, ids, action="hide"):
    return await client.post("/api/menu/items", headers=hmc.menu_headers(),
                             json={"ids": [str(i) for i in ids], "action": action})


async def test_a_hidden_meme_is_gone_from_every_route_a_user_can_reach(
    client: AsyncClient, admin_token: str, auth_token: str
):
    mid = await _upload(client, admin_token, "secret.jpg", (1, 2, 3))
    r = await _hide(client, [mid])
    assert r.json() == {"ok": True, "message": "1 of 1 changed."}

    user = {"Authorization": f"Bearer {auth_token}"}
    for path in (f"/api/memes/{mid}", f"/api/memes/{mid}/file", f"/api/memes/{mid}/thumbnail"):
        resp = await client.get(path, headers=user)
        assert resp.status_code == 404, f"{path} answered {resp.status_code}"

    listing = (await client.get("/api/memes/?limit=100", headers=user)).json()["memes"]
    assert mid not in [m["id"] for m in listing]


async def test_an_admin_still_sees_it_and_can_put_it_back(
    client: AsyncClient, admin_token: str
):
    h = {"Authorization": f"Bearer {admin_token}"}
    mid = await _upload(client, admin_token, "keep.jpg", (4, 5, 6))
    await _hide(client, [mid])

    seen = await client.get(f"/api/memes/{mid}", headers=h)
    assert seen.status_code == 200
    assert seen.json()["is_hidden"] is True
    assert (await client.get(f"/api/memes/{mid}/file", headers=h)).status_code == 200

    assert (await _hide(client, [mid], "unhide")).json()["message"] == "1 of 1 changed."
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["is_hidden"] is False


async def test_hiding_something_already_hidden_affects_nothing(
    client: AsyncClient, admin_token: str
):
    """The count is what it DID, not what it was asked. Reporting the request
    back would be a number the operator has no way to check."""
    mid = await _upload(client, admin_token, "twice.jpg", (7, 8, 9))
    assert (await _hide(client, [mid])).json()["message"] == "1 of 1 changed."
    assert (await _hide(client, [mid])).json()["message"] == "0 of 1 changed."


async def test_bulk_delete_removes_the_rows_and_names_the_absent(
    client: AsyncClient, admin_token: str
):
    h = {"Authorization": f"Bearer {admin_token}"}
    a = await _upload(client, admin_token, "a.jpg", (11, 0, 0))
    b = await _upload(client, admin_token, "b.jpg", (0, 11, 0))
    resp = await client.post("/api/menu/items", headers=hmc.menu_headers(), json={
        "ids": [str(a), f"https://hmedia.test/#meme/{b}", "999999"], "action": "delete", "word": "delete"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "message": "2 of 3 changed; not found: 999999."}
    assert (await client.get(f"/api/memes/{a}", headers=h)).status_code == 404
    assert (await client.get(f"/api/memes/{b}", headers=h)).status_code == 404


async def test_assigning_an_owner_moves_it(client: AsyncClient, admin_token: str, test_user: dict):
    h = {"Authorization": f"Bearer {admin_token}"}
    mid = await _upload(client, admin_token, "owned.jpg", (14, 14, 14))
    resp = await client.post("/api/menu/items", headers=hmc.menu_headers(), json={
        "ids": [f"#meme/{mid}"], "action": "owner", "owner": str(test_user["id"])})
    assert resp.json() == {"ok": True, "message": "1 of 1 changed."}
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["uploader_id"] == test_user["id"]


async def test_delete_without_its_word_and_an_owner_not_chosen_are_refused(client: AsyncClient, admin_token: str):
    mid = await _upload(client, admin_token, "word.jpg", (16, 16, 16))
    for more in ({"action": "delete"}, {"action": "delete", "word": "yes"}, {"action": "owner", "owner": ""},
                 {"action": "drop"}, {}):
        r = await client.post("/api/menu/items", headers=hmc.menu_headers(), json={"ids": [str(mid)], **more})
        assert r.status_code == 400 and r.json()["error"], more
    h = {"Authorization": f"Bearer {admin_token}"}
    assert (await client.get(f"/api/memes/{mid}", headers=h)).status_code == 200


async def test_a_line_that_is_not_an_item_is_refused_and_nothing_changes(
    client: AsyncClient, admin_token: str
):
    mid = await _upload(client, admin_token, "kept.jpg", (18, 18, 18))
    r = await client.post("/api/menu/items", headers=hmc.menu_headers(),
                          json={"ids": [str(mid), "not an item"], "action": "delete", "word": "delete"})
    assert r.status_code == 400 and "not an item" in r.json()["error"]
    h = {"Authorization": f"Bearer {admin_token}"}
    assert (await client.get(f"/api/memes/{mid}", headers=h)).status_code == 200


async def test_the_bulk_routes_are_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """A person's or an admin's own token is not the governor's; the old admin routes are gone."""
    for tok in (auth_token, admin_token):
        h = {"Authorization": f"Bearer {tok}"}
        r = await client.post("/api/menu/items", headers=h, json={"ids": ["1"], "action": "hide"})
        assert r.status_code == 403, r.text
    gov = hmc.menu_headers()
    assert (await client.get("/api/admin/memes/", headers=gov)).status_code in (404, 405)
    assert (await client.post("/api/admin/memes/bulk", headers=gov,
                              json={"ids": [1], "action": "hide"})).status_code in (404, 405)
    assert (await client.post("/api/menu/items", json={"ids": ["1"]})).status_code == 401
