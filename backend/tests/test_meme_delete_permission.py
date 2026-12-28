"""Who may delete a meme.

It was admin-only, with a comment in the frontend explaining that offering the
button to the uploader "drew a button that always 403'd". That was the wrong
half to fix: in a household archive the person who uploaded the wrong picture
is the one who notices, and making them ask an admin to undo their own mistake
is how the archive fills up with things nobody meant to keep.

`may_delete` is the ONE definition, and the API returns its result as
`can_delete` on every meme - so the button that is drawn and the route that
refuses cannot disagree, which is what they did before.
"""
import io

from httpx import AsyncClient
from PIL import Image


def an_image(colour=(30, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (50, 40), color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


async def _upload(client, token, name, colour):
    resp = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (name, an_image(colour), "image/jpeg")})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def test_a_user_can_delete_their_own(client: AsyncClient, auth_token: str):
    h = {"Authorization": f"Bearer {auth_token}"}
    mid = await _upload(client, auth_token, "mine.jpg", (1, 20, 30))
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["can_delete"] is True
    assert (await client.delete(f"/api/memes/{mid}", headers=h)).status_code == 200


async def test_a_user_cannot_delete_somebody_elses(
    client: AsyncClient, auth_token: str, admin_token: str
):
    mid = await _upload(client, admin_token, "theirs.jpg", (2, 20, 30))
    h = {"Authorization": f"Bearer {auth_token}"}
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["can_delete"] is False
    resp = await client.delete(f"/api/memes/{mid}", headers=h)
    assert resp.status_code == 403
    assert "only delete memes you uploaded" in resp.json()["detail"]


async def test_an_admin_can_delete_anything(
    client: AsyncClient, auth_token: str, admin_token: str
):
    mid = await _upload(client, auth_token, "notmine.jpg", (3, 20, 30))
    h = {"Authorization": f"Bearer {admin_token}"}
    assert (await client.get(f"/api/memes/{mid}", headers=h)).json()["can_delete"] is True
    assert (await client.delete(f"/api/memes/{mid}", headers=h)).status_code == 200


async def test_the_listing_carries_the_same_answer_as_the_route(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """The button is drawn from `can_delete` in the LIST, not from a role, so
    the list's answer has to agree with what the delete route will do."""
    mine = await _upload(client, auth_token, "a.jpg", (4, 20, 30))
    theirs = await _upload(client, admin_token, "b.jpg", (5, 20, 30))
    h = {"Authorization": f"Bearer {auth_token}"}

    listing = (await client.get("/api/memes/?limit=100", headers=h)).json()["memes"]
    flags = {m["id"]: m["can_delete"] for m in listing}
    assert flags[mine] is True and flags[theirs] is False

    assert (await client.delete(f"/api/memes/{mine}", headers=h)).status_code == 200
    assert (await client.delete(f"/api/memes/{theirs}", headers=h)).status_code == 403
