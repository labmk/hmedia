"""What is left of account handling after 7.00.0 (hmedia#281): HMC creates, disables and removes
people, so the app has no user CRUD, no password and no delete-my-account. Two things stay:

  - the `deleted` system account that owns what a departed member uploaded
    (`memes.uploader_id` is NOT NULL, so it has to go somewhere), and
  - a person's own export, "download my data": the pictures are the data.
"""
import io
import json
import zipfile

from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.api.admin import SYSTEM_USERNAME
from app.models import User
from tests import conftest as _c


async def test_the_system_account_exists_and_nobody_can_be_it(client: AsyncClient):
    async with _c.test_session_factory() as s:
        system = (await s.execute(select(User).where(User.username == SYSTEM_USERNAME))).scalar_one()
    assert system.is_system is True and system.is_active is False
    # No HMC person maps to it: HMC's token names a handle, and a system row is not linked by one.
    assert system.hmc_sub is None


async def test_download_my_data_contains_the_originals(client: AsyncClient, test_user: dict, auth_token: str):
    """An inventory is not a copy. The pictures are the data."""
    h = {"Authorization": f"Bearer {auth_token}"}

    buf = io.BytesIO()
    Image.new("RGB", (48, 32), color=(9, 9, 9)).save(buf, format="JPEG")
    await client.post("/api/memes/", headers=h,
                      files={"file": ("mine.jpg", io.BytesIO(buf.getvalue()), "image/jpeg")})

    resp = await client.get("/api/auth/me/export", headers=h)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = zf.namelist()
        assert "account.json" in names and "memes.json" in names
        originals = [n for n in names if n.startswith("memes/")]
        assert originals, "the export must carry the files, not only their metadata"
        assert json.loads(zf.read("account.json"))["username"] == test_user["username"]
        assert len(json.loads(zf.read("memes.json"))) == len(originals)


async def test_the_people_are_counted_in_hmcs_menu_and_listed_nowhere(client: AsyncClient,
                                                                       test_user: dict,
                                                                       admin_token: str):
    """HMC adds, removes and re-roles the people; the app lists them nowhere (`/api/admin/users/`
    went with Administration, HMC#557). HMC's menu counts them and offers them as new owners."""
    from tests import hmc
    h = {"Authorization": f"Bearer {admin_token}"}
    assert (await client.get("/api/admin/users/", headers=h)).status_code == 404
    status = (await client.get("/api/menu/status", headers=hmc.menu_headers())).json()
    assert int(status["values"]["people"]) >= 2
    menu = (await client.get("/api/menu", headers=hmc.menu_headers())).json()
    items = next(n for n in menu["children"] if n["id"] == "items")
    owner = next(f for f in items["form"] if f["key"] == "owner")
    assert test_user["username"] in owner["choices_labels"].values()

