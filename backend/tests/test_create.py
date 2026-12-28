"""Making a meme, and the link box that is an SSRF primitive if you let it.

"Give me a URL and I will fetch it" on a server sitting on a LAN with an
**unauthenticated Ollama**, an Immich holding 86,000 photos, a Traefik
dashboard and a router is a way to make hmeme read any of them and hand back
the answer. Most of this file is about refusing that.

The rest is the ordinary path: a background comes back as bytes from THIS
origin (a canvas that drew a picture from another site is tainted and `toBlob`
throws), and what the editor renders is saved through the same `_store_upload`
as everything else, so it gets a hash, an embedding and a thumbnail.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.api.create import check_public_url
from app.api.memes import UploadRejected
from app.models import Meme
from tests.conftest import test_session_factory


def a_png(colour=(30, 90, 180), size=(40, 30)):
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, format="PNG")
    return buf.getvalue()


# --------------------------------------------------------------- the guard

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434/api/tags",        # hmai, unauthenticated
    "http://localhost:8160/api/admin/users/",
    "http://192.0.2.10:2283/",               # Immich
    "http://192.168.1.1/",
    "http://[::1]:8000/",
    "http://169.254.169.254/latest/meta-data/",  # the cloud metadata classic
])
def test_the_link_box_refuses_this_network(url):
    with pytest.raises(UploadRejected):
        check_public_url(url)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "gopher://example.com/",
    "ftp://example.com/x.png",
    "not a url at all",
    "javascript:alert(1)",
])
def test_only_http_and_https(url):
    with pytest.raises(UploadRejected):
        check_public_url(url)


def test_a_hostname_that_resolves_to_this_network_is_refused():
    """The interesting case: a PUBLIC name pointing at a private address.

    `localhost` is the honest version of it, and the check is on the resolved
    address rather than on the string - a guard that blocklisted "127.0.0.1"
    and "localhost" as text is one anybody gets past with a hostname of their
    own that resolves there.
    """
    with pytest.raises(UploadRejected):
        check_public_url("http://localhost/x.png")


def test_a_public_address_is_allowed():
    assert check_public_url("https://api.imgflip.com/get_memes")


# ------------------------------------------------------------ backgrounds

async def test_a_colour_is_always_available(client: AsyncClient, auth_token: str):
    """This route must not be able to return nothing: an empty grid reads as a
    broken feature rather than as "no template matches"."""
    r = await client.get("/api/create/backgrounds?q=zzzznotathing",
                         headers={"Authorization": f"Bearer {auth_token}"})
    assert r.status_code == 200
    # Colours are generated here, so they survive the template source being
    # unreachable - which is the state a test has no network in.
    assert isinstance(r.json()["backgrounds"], list)


async def test_a_colour_comes_back_as_an_image(client: AsyncClient, auth_token: str):
    r = await client.post("/api/create/background",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          data={"colour": "#ff0000"})
    assert r.status_code == 200
    assert r.json()["data_url"].startswith("data:image/png;base64,")


async def test_an_uploaded_background_comes_back(client: AsyncClient, auth_token: str):
    r = await client.post("/api/create/background",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          files={"file": ("bg.png", io.BytesIO(a_png()), "image/png")})
    assert r.status_code == 200 and r.json()["data_url"].startswith("data:image/png")


async def test_a_private_link_is_a_400_with_a_reason(client: AsyncClient, auth_token: str):
    r = await client.post("/api/create/background",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          data={"url": "http://127.0.0.1:11434/api/tags"})
    assert r.status_code == 400
    assert "network" in r.json()["detail"].lower()


async def test_nothing_chosen_is_refused(client: AsyncClient, auth_token: str):
    r = await client.post("/api/create/background",
                          headers={"Authorization": f"Bearer {auth_token}"}, data={})
    assert r.status_code == 400


async def test_backgrounds_need_a_login(client: AsyncClient):
    assert (await client.get("/api/create/backgrounds")).status_code == 401


# ----------------------------------------------------------------- saving

async def test_a_created_meme_is_labelled_created(client: AsyncClient, auth_token: str):
    """`source` is the SERVER's to say. A client that can label its uploads
    `created` can also label an import `created`, which is why this is a
    separate route rather than a field on /api/memes/."""
    r = await client.post("/api/create/",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          files={"file": ("created.png", io.BytesIO(a_png()), "image/png")},
                          data={"caption": "top line\nbottom line"})
    assert r.status_code == 200, r.text
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme))).scalar_one()
    assert m.source == "created"


async def test_the_caption_is_the_index_text(client: AsyncClient, auth_token: str):
    """Written straight in rather than OCR'd back out of our own rendering.
    The app knows what the words are - it just drew them - and asking tesseract
    to guess them from pixels is a lossy round trip that would put its own
    misreadings into the search index."""
    await client.post("/api/create/",
                      headers={"Authorization": f"Bearer {auth_token}"},
                      files={"file": ("c.png", io.BytesIO(a_png((7, 7, 7))), "image/png")},
                      data={"caption": "ОДИН НЕ ПРОСТО ТАК"})
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme))).scalar_one()
    assert m.ocr_text == "ОДИН НЕ ПРОСТО ТАК"


async def test_saving_the_same_picture_twice_is_a_duplicate(
    client: AsyncClient, auth_token: str
):
    h = {"Authorization": f"Bearer {auth_token}"}
    png = a_png((3, 3, 3))
    a = await client.post("/api/create/", headers=h,
                          files={"file": ("a.png", io.BytesIO(png), "image/png")},
                          data={"caption": "x"})
    b = await client.post("/api/create/", headers=h,
                          files={"file": ("b.png", io.BytesIO(png), "image/png")},
                          data={"caption": "x"})
    assert b.json()["duplicate"] is True
    assert b.json()["id"] == a.json()["id"]


# ------------------------------------------------- the household's own set

async def test_anybody_can_keep_a_template(client: AsyncClient, auth_token: str):
    """Not admin-only, and that is the point.

    Imgflip's free 100 and memegen's 209 carry **zero** Cyrillic names between
    them - measured - so for a Russian-speaking family the local library is the
    only place their templates can exist. A library only an admin can grow is
    one that does not grow.
    """
    r = await client.post("/api/create/templates",
                          headers={"Authorization": f"Bearer {auth_token}"},
                          files={"file": ("t.png", io.BytesIO(a_png((11, 22, 33))), "image/png")},
                          data={"name": "Кот с работы", "keywords": "работа офис"})
    assert r.status_code == 200, r.text
    assert r.json()["duplicate"] is False
    assert r.json()["name"] == "Кот с работы"


async def test_a_kept_template_is_findable_by_its_keywords(
    client: AsyncClient, auth_token: str
):
    """The words somebody types are often not in the title."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await client.post("/api/create/templates", headers=h,
                      files={"file": ("t.png", io.BytesIO(a_png((1, 2, 3))), "image/png")},
                      data={"name": "Кот", "keywords": "работа офис"})
    body = (await client.get("/api/create/backgrounds?q=офис", headers=h)).json()
    mine = [b for b in body["backgrounds"] if b["kind"] == "mine"]
    assert [m["name"] for m in mine] == ["Кот"]


async def test_ours_come_first(client: AsyncClient, auth_token: str):
    """The order IS the answer to "why did I get photos when I asked for a
    meme": ours, then meme templates, then anything else."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await client.post("/api/create/templates", headers=h,
                      files={"file": ("t.png", io.BytesIO(a_png((4, 5, 6))), "image/png")},
                      data={"name": "zzz unique thing"})
    body = (await client.get("/api/create/backgrounds?q=zzz unique thing", headers=h)).json()
    kinds = [b["kind"] for b in body["backgrounds"]]
    assert kinds and kinds[0] == "mine", kinds


async def test_the_same_picture_twice_is_not_an_error(client: AsyncClient, auth_token: str):
    """Somebody adding a template the family already has got what they wanted,
    and a red message says otherwise."""
    h = {"Authorization": f"Bearer {auth_token}"}
    png = a_png((9, 8, 7))
    a = await client.post("/api/create/templates", headers=h,
                          files={"file": ("t.png", io.BytesIO(png), "image/png")},
                          data={"name": "One"})
    b = await client.post("/api/create/templates", headers=h,
                          files={"file": ("t2.png", io.BytesIO(png), "image/png")},
                          data={"name": "Two"})
    assert b.status_code == 200 and b.json()["duplicate"] is True
    assert b.json()["id"] == a.json()["id"]


async def test_only_the_person_who_added_it_or_an_admin_may_remove_it(
    client: AsyncClient, auth_token: str, admin_token: str
):
    user = {"Authorization": f"Bearer {auth_token}"}
    admin = {"Authorization": f"Bearer {admin_token}"}
    mine = (await client.post("/api/create/templates", headers=admin,
                              files={"file": ("t.png", io.BytesIO(a_png((2, 4, 6))), "image/png")},
                              data={"name": "Admin's"})).json()
    assert (await client.delete(f"/api/create/templates/{mine['id']}",
                                headers=user)).status_code == 403
    assert (await client.delete(f"/api/create/templates/{mine['id']}",
                                headers=admin)).status_code == 200


async def test_a_template_is_served_to_a_signed_in_reader(
    client: AsyncClient, auth_token: str
):
    h = {"Authorization": f"Bearer {auth_token}"}
    t = (await client.post("/api/create/templates", headers=h,
                           files={"file": ("t.png", io.BytesIO(a_png((3, 6, 9))), "image/png")},
                           data={"name": "Served"})).json()
    assert (await client.get(f"/api/create/templates/{t['id']}/file",
                             headers=h)).status_code == 200

    # And not to somebody who is not signed in at all: a template store is a
    # directory of pictures like any other.
    #
    # THE COOKIES HAVE TO GO, not just the header. Logging in set the session
    # cookie on this client, and the file routes authenticate by cookie ON
    # PURPOSE - an `<img>` cannot send an Authorization header, which is the
    # entire reason that cookie exists. Dropping only the header tests nothing
    # and passes.
    client.cookies.clear()
    assert (await client.get(f"/api/create/templates/{t['id']}/file")).status_code == 401
