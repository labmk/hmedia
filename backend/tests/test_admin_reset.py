"""`admin.reset` (hmkit contract/spec.md §15, contract 1.20; hmedia#214).

One test per scope: what it removes goes, what it does not stays. And the
refusals that make it safe: no fresh snapshot, no reset; the governor's own
token never resets; a wrong confirm or scope is 400.
"""
from __future__ import annotations

import os
import time

import pytest

from app import mount, snapshots
from app.config import settings
from tests.test_admin_backup import _g, _h, managed, snapdir  # noqa: F401
from tests.test_portability import deployment_db  # noqa: F401
from tests.test_mount_s4 import _mint, hmc_identity  # noqa: F401
from tests.test_photos_profile import upload

URL = "/api/admin/hmc/reset"
BACKUP = "/api/admin/hmc/backup"


@pytest.fixture
def album(monkeypatch):
    monkeypatch.setattr(settings, "PROFILE", "photos")


async def _counts(client, token):
    r = await client.get(URL, headers=_h(token))
    assert r.status_code == 200, r.text
    return {s["key"]: s["counts"] for s in r.json()["scopes"]}


async def _archive(client, token):
    """Two photos, one person in the first."""
    a = (await upload(client, token, "a")).json()
    await upload(client, token, "b")
    p = (await client.post("/api/people/", headers=_h(token), json={"name": "Anna"})).json()
    r = await client.put(f"/api/people/appearances/{a['id']}", headers=_h(token),
                         json=[{"person_id": p["id"]}])
    assert r.status_code == 200, r.text
    return a


async def _snapshot(client, token):
    """The snapshot is HMC's to take (the governor's token, HMC#557); the reset stays the admin's
    own token, which is why `token` is not used here."""
    r = await client.post(BACKUP, headers=_g(), json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_declared_beside_backup(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["admin"]["reset"] == "api/admin/hmc/reset"


async def test_get_lists_all_and_people_with_current_counts(client, admin_token, album, snapdir):
    await _archive(client, admin_token)
    c = await _counts(client, admin_token)
    assert c == {"all": {"items": 2, "people": 1}, "people": {"people": 1}}


async def test_people_scope_leaves_the_items(client, admin_token, album, snapdir):
    a = await _archive(client, admin_token)
    sid = await _snapshot(client, admin_token)
    r = await client.post(URL, headers=_h(admin_token),
                          json={"scope": "people", "confirm": mount.APP_ID, "snapshot": sid})
    assert r.status_code == 200, r.text
    assert r.json() == {"scope": "people", "removed": {"people": 1}, "snapshot": sid}
    assert await _counts(client, admin_token) == {"all": {"items": 2, "people": 0},
                                                 "people": {"people": 0}}
    assert (await client.get(f"/api/memes/{a['id']}", headers=_h(admin_token))).status_code == 200


async def test_all_scope_removes_items_and_their_files_after_commit(client, admin_token, album, snapdir):
    a = await _archive(client, admin_token)
    from app import storage
    from app.models import Meme
    from tests.conftest import test_session_factory
    async with test_session_factory() as s:
        path = storage.meme_file(await s.get(Meme, a["id"]), settings.UPLOAD_DIR)
    assert os.path.exists(path)
    sid = await _snapshot(client, admin_token)
    r = await client.post(URL, headers=_h(admin_token),
                          json={"scope": "all", "confirm": mount.APP_ID, "snapshot": sid})
    assert r.status_code == 200, r.text
    assert r.json()["removed"] == {"items": 2, "people": 1}
    assert await _counts(client, admin_token) == {"all": {"items": 0, "people": 0},
                                                 "people": {"people": 0}}
    assert not os.path.exists(path)
    # Accounts stay: the admin still signs in and reads.
    assert (await client.get(URL, headers=_h(admin_token))).status_code == 200


async def test_refusals(client, admin_token, auth_token, album, snapdir, monkeypatch):
    await _archive(client, admin_token)
    sid = await _snapshot(client, admin_token)
    body = {"scope": "all", "confirm": mount.APP_ID, "snapshot": sid}
    no_json = await client.post(URL, headers={"Authorization": f"Bearer {admin_token}"}, content=b"{}")
    assert no_json.status_code == 415
    assert (await client.post(URL, headers=_h(admin_token), json={**body, "confirm": "not-the-app-id"})).status_code == 400
    assert (await client.post(URL, headers=_h(admin_token), json={**body, "scope": "faces"})).status_code == 400
    r = await client.post(URL, headers=_h(admin_token), json={**body, "snapshot": "nope"})
    assert r.status_code == 409 and r.json() == {"error": "fresh snapshot required"}
    old = time.time() - 901
    os.utime(snapshots.path_for(sid), (old, old))
    assert (await client.post(URL, headers=_h(admin_token), json=body)).status_code == 409
    assert (await client.get(URL, headers=_h(auth_token))).status_code == 403
    assert (await _counts(client, admin_token))["all"] == {"items": 2, "people": 1}


async def test_the_governor_never_resets(client, admin_user, album, snapdir, managed):  # noqa: F811
    gov = _h(_mint(managed, "hmc"))
    sid = (await client.post(BACKUP, headers=gov, json={})).json()["id"]
    assert (await client.get(URL, headers=gov)).status_code == 403
    r = await client.post(URL, headers=gov, json={"scope": "all", "confirm": mount.APP_ID, "snapshot": sid})
    assert r.status_code == 403
