"""The read-only API, and the two things that make it safe to leave on a wall.

A kitchen screen holds its credential forever and is readable by whoever walks
past it, so the token must not be an account: no writes, no hidden memes, and
an image URL that is not itself a key to the archive.
"""
import io
import time

import pytest
from httpx import AsyncClient
from PIL import Image

from app.api import v1
from app.config import settings


def an_image(colour=(30, 160, 90)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=colour).save(buf, format="JPEG")
    return buf.getvalue()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


TOKEN = "a-wall-dashboard-token"


@pytest.fixture
def api_on():
    """The API is off by default and this is what turns it on.

    Restored afterwards, or every test that follows in the same process runs
    against an instance with a read-only API somebody forgot about."""
    was = settings.API_TOKEN
    settings.API_TOKEN = TOKEN
    yield
    settings.API_TOKEN = was


async def upload(client, token, name="a.jpg", colour=(30, 160, 90)):
    resp = await client.post(
        "/api/memes/", headers=auth(token),
        files={"file": (name, an_image(colour), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def test_with_no_token_configured_the_api_does_not_exist(client: AsyncClient):
    """404, never 401. A 401 tells a scanner there is a read-only API here
    worth guessing at, and 'unset' must mean nobody rather than anybody."""
    assert settings.API_TOKEN == ""
    for path in ("/api/v1/random", "/api/v1/search"):
        assert (await client.get(path)).status_code == 404
        assert (await client.get(path, headers=auth("anything"))).status_code == 404


async def test_the_wrong_token_is_indistinguishable_from_no_api(
    client: AsyncClient, api_on
):
    assert (await client.get("/api/v1/random")).status_code == 404
    assert (await client.get("/api/v1/random",
                             headers=auth("not-it"))).status_code == 404


async def test_random_answers_with_a_playable_url(
    client: AsyncClient, auth_token: str, api_on
):
    meme_id = await upload(client, auth_token)
    resp = await client.get("/api/v1/random", headers=auth(TOKEN))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == meme_id
    assert body["is_video"] is False

    # And the URL it hands back really serves the picture, with NO token -
    # which is the whole point, because an <img> cannot send a header.
    img = await client.get(body["url"])
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/jpeg"


async def test_a_signed_url_is_not_a_key_to_anything_else(
    client: AsyncClient, auth_token: str, api_on
):
    first = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    second = await upload(client, auth_token, "b.jpg", (0, 0, 200))

    resp = await client.get("/api/v1/search", headers=auth(TOKEN))
    urls = {m["id"]: m["url"] for m in resp.json()["memes"]}

    # The signature is over ONE meme id. Moving it to another is a forgery.
    sig = urls[first].split("sig=")[1]
    exp = urls[first].split("exp=")[1].split("&")[0]
    forged = f"/api/v1/image/{second}?exp={exp}&sig={sig}"
    assert (await client.get(forged)).status_code == 404


async def test_an_expired_url_stops_working(client: AsyncClient, auth_token: str, api_on):
    meme_id = await upload(client, auth_token)
    past = int(time.time()) - 5
    url = f"/api/v1/image/{meme_id}?exp={past}&sig={v1._sign(meme_id, past)}"
    assert (await client.get(url)).status_code == 404


async def test_a_hidden_meme_is_never_served_by_the_api(
    client: AsyncClient, auth_token: str, admin_token: str, api_on
):
    """Including through a URL signed BEFORE it was hidden: a picture moderated
    out of the archive must stop being served, and the signature knows nothing
    about that."""
    meme_id = await upload(client, auth_token)
    url = v1.image_url(meme_id)

    from tests import hmc
    await client.post("/api/menu/items", headers=hmc.menu_headers(),
                      json={"ids": [str(meme_id)], "action": "hide"})

    assert (await client.get(url)).status_code == 404
    assert (await client.get("/api/v1/random", headers=auth(TOKEN))).status_code == 404
    assert (await client.get("/api/v1/search",
                             headers=auth(TOKEN))).json()["memes"] == []


async def test_the_api_is_read_only(client: AsyncClient, api_on):
    """There is no write verb to test for, which is the assertion: anything
    that would let a wall screen change the archive must not be routed here."""
    for method in ("post", "put", "patch", "delete"):
        resp = await getattr(client, method)("/api/v1/random", headers=auth(TOKEN))
        assert resp.status_code in (404, 405), f"{method} {resp.status_code}"
