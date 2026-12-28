"""`admin.backup` (hmkit contract/spec.md §8, contract 1.3; HMC#145 step 2).

The snapshot HMC asks for before zerobyte runs, and the restore that takes it
back. The round trip is the test that matters: a snapshot that has never been
imported is a claim, not a backup.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile

import pytest
from httpx import AsyncClient

from app import portability, snapshots
from app.config import settings
from tests import hmc
from tests.test_mount_s4 import _mint, hmc_identity  # noqa: F401
from tests.test_portability import deployment_db, upload  # noqa: F401

URL = "/api/admin/hmc/backup"
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def snapdir(tmp_path, monkeypatch, deployment_db):  # noqa: F811
    d = tmp_path / "backups"
    monkeypatch.setattr(settings, "SNAPSHOT_DIR", str(d))
    monkeypatch.setattr(settings, "BACKUP_KEEP", 3)
    return d


def _h(token):
    return {"Authorization": f"Bearer {token}", **JSON}


def _g():
    """The governor's token and JSON: the snapshot routes are HMC's alone (HMC#557), so an
    admin's own token is no longer a way to take or read a snapshot."""
    return {**hmc.menu_headers(), **JSON}


def _manifest(blob: bytes) -> dict:
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        return json.loads(tar.extractfile(portability.MANIFEST_NAME).read())


async def test_the_document_declares_backup_and_storage(client: AsyncClient):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["admin"]["backup"] == "api/admin/hmc/backup"
    assert doc["storage"] == {"data": "/app/data", "snapshots": "/app/data/backups"}


async def test_post_writes_lists_and_downloads(client, admin_token, snapdir):
    await upload(client, admin_token, "b1")
    no_json = await client.post(URL, headers=hmc.menu_headers(), content=b"{}")
    assert no_json.status_code == 415
    r = await client.post(URL, headers=_g(), json={})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["trigger"] == "hmc" and e["bytes"] > 0
    assert set(e) == {"id", "created", "bytes", "trigger"}
    assert not [n for n in os.listdir(snapdir) if n.endswith(".partial")]

    listing = (await client.get(URL, headers=_g())).json()
    assert listing["keep"] == 3 and [s["id"] for s in listing["snapshots"]] == [e["id"]]

    got = await client.get(f"{URL}/{e['id']}", headers=_g())
    assert got.status_code == 200
    assert got.headers["content-type"] == "application/octet-stream"
    assert "attachment" in got.headers["content-disposition"]
    man = _manifest(got.content)
    assert man["trigger"] == "hmc" and man["media"] is False and man["counts"]["memes"] >= 1

    assert (await client.get(f"{URL}/..%2Fhmeme.db", headers=_g())).status_code == 404
    assert (await client.get(f"{URL}/nope.tar.gz", headers=_g())).status_code == 404


async def test_governor_only(client, auth_token, admin_token, snapdir):
    """A person's token and an admin's own token are both 403: HMC has checked the person is its
    admin before it calls, and the app trusts only that."""
    for tok in (auth_token, admin_token):
        assert (await client.get(URL, headers=_h(tok))).status_code == 403
        assert (await client.post(URL, headers=_h(tok), json={})).status_code == 403
    client.cookies.clear()
    assert (await client.get(URL)).status_code == 401


@pytest.fixture
def managed(hmc_identity):  # noqa: F811
    """The governor's token needs nothing but HMC's key, which the suite installs."""
    return hmc_identity


async def test_the_governor_may_snapshot_while_managed(client, admin_user, snapdir, managed):
    gov = _h(_mint(managed, "hmc"))
    r = await client.post(URL, headers=gov, json={})
    assert r.status_code == 201, r.text
    assert r.json()["trigger"] == "hmc"
    assert (await client.get(URL, headers=gov)).status_code == 200
    # A snapshot is never deleted from outside: the route is gone, retention is the only remover.
    assert (await client.delete(f"{URL}/{r.json()['id']}", headers=gov)).status_code == 405


async def test_busy_is_409_and_cli_75(client, admin_token, snapdir):
    with snapshots._lock():
        r = await client.post(URL, headers=_g(), json={})
        assert r.status_code == 409
        assert snapshots.main(["x", "snapshot"]) == 75
    assert snapshots.main(["x", "snapshot"]) == 0
    assert [s["trigger"] for s in snapshots.listing()["snapshots"]] == ["cli"]


async def test_no_snapshot_before_the_first_admin(client, snapdir):
    with pytest.raises(snapshots.NotSetUp):
        snapshots.take("hmc")
    assert not [n for n in os.listdir(snapdir) if not n.startswith(".")]


async def test_retention_keeps_newest_and_spares_migration(client, admin_user, snapdir,
                                                           monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_KEEP", 2)
    mig = snapshots.take("migration")
    ids = [snapshots.take("admin")["id"] for _ in range(4)]
    left = [s["id"] for s in snapshots.listing()["snapshots"]]
    assert left == [ids[3], ids[2], mig["id"]]
    # Same second: unique, suffixed, never a freed suffix.
    assert len(set(ids)) == 4


async def test_a_suffix_freed_by_retention_is_not_reused(client, admin_user, snapdir,
                                                         monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_KEEP", 1)
    stamp = "20261009T120000Z"
    first = snapshots._name(stamp, "admin")
    (snapdir).mkdir(exist_ok=True)
    for n in (first, first.replace("Z-admin", "Z-1-admin"), first.replace("Z-admin", "Z-2-admin")):
        (snapdir / n).write_bytes(b"x")
    os.unlink(snapdir / first.replace("Z-admin", "Z-1-admin"))
    assert snapshots._name(stamp, "admin").endswith("Z-3-admin.tar.gz")


async def test_snapshot_round_trip_restores_the_same_rows(client, admin_token, snapdir,
                                                          tmp_path, monkeypatch):
    for i in range(3):
        assert (await upload(client, admin_token, f"rt{i}")).status_code == 200
    e = snapshots.take("admin")
    path = snapshots.path_for(e["id"])
    before = _manifest(open(path, "rb").read())["counts"]

    from tests.test_portability import rebind
    fresh_db = tmp_path / "fresh.sqlite"
    rebind(monkeypatch, f"sqlite+aiosqlite:///{fresh_db}")
    portability.restore(path, settings.VERSION, existing_rows=0)
    after = portability.counts(str(fresh_db))
    assert after["memes"] == before["memes"] >= 3
    assert after["users"] == before["users"]


async def test_restore_refuses_a_damaged_database(client, admin_user, snapdir, tmp_path):
    e = snapshots.take("admin")
    src = snapshots.path_for(e["id"])
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(src, "r:gz") as tin, tarfile.open(bad, "w:gz") as tout:
        for m in tin.getmembers():
            data = tin.extractfile(m).read()
            if m.name == portability.DB_NAME:
                data = data[:100] + b"\x00" * 4096 + data[4196:]
                m.size = len(data)
            tout.addfile(m, io.BytesIO(data))
    with pytest.raises(portability.Refused):
        portability.restore(str(bad), settings.VERSION, existing_rows=0)


async def test_restore_refuses_a_file_with_no_admin(client, admin_user, snapdir, tmp_path):
    e = snapshots.take("admin")
    src = snapshots.path_for(e["id"])
    noadm = tmp_path / "noadm.tar.gz"
    with tarfile.open(src, "r:gz") as tin, tarfile.open(noadm, "w:gz") as tout:
        for m in tin.getmembers():
            data = tin.extractfile(m).read()
            if m.name == portability.DB_NAME:
                db = tmp_path / "x.sqlite"
                db.write_bytes(data)
                c = sqlite3.connect(db)
                c.execute("UPDATE users SET role = 'user'")
                c.commit()
                c.close()
                data = db.read_bytes()
                m.size = len(data)
            tout.addfile(m, io.BytesIO(data))
    with pytest.raises(portability.Refused, match="admin"):
        portability.restore(str(noadm), settings.VERSION, existing_rows=0, mode="replace")
