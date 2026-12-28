"""Back up, export, redeploy, import, carry on.

Restic answers "the disk died". This answers "I want this somewhere else", "I
want to try an upgrade" and "I want to leave" — and the third is what makes the
other two trustworthy.

**The test that matters is the round trip**, not the pieces: export from a
deployment with something in it, import into an empty one, and count the rows on
both sides. A restore that has never been exercised is a claim.
"""
import io
import json
import os
import tarfile

import pytest
from httpx import AsyncClient
from PIL import Image

from app import portability
from tests import hmc
from app.config import settings

_n = iter(range(1, 10_000))


@pytest.fixture
def deployment_db(monkeypatch):
    """Point the deployment's database at the one the tests actually write to.

    `conftest` overrides `get_db` with its own engine while `app.database.engine`
    still holds the app default, so the two diverge in the suite and agree in
    production. `portability` asks the ENGINE which file it is serving - the
    export must never snapshot a different database from the one being read -
    so the test has to bind the deployment the way a real one is bound, rather
    than the module being made to guess.
    """
    import app.database as database
    from tests.conftest import TEST_DATABASE_URL, test_engine
    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(settings, "DATABASE_URL", TEST_DATABASE_URL)
    yield


def rebind(monkeypatch, db_url: str):
    """Move the deployment to a different database file, as a redeploy would."""
    import app.database as database
    from sqlalchemy.ext.asyncio import create_async_engine
    monkeypatch.setattr(database, "engine", create_async_engine(db_url))
    monkeypatch.setattr(settings, "DATABASE_URL", db_url)


def an_image(seed):
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color=(seed * 41 % 256, 80, seed * 7 % 256)).save(
        buf, format="JPEG")
    buf.seek(0)
    return buf


async def upload(client, token, name="x"):
    return await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (f"{name}.jpg", an_image(next(_n)), "image/jpeg")})


# --------------------------------------------------------------- the refusals

def test_a_newer_export_is_refused_and_says_why():
    """A file written by a later version can carry columns and shapes this
    build has never heard of, and the failure is SILENT: rows import, fields
    vanish. So it is refused before a byte is written."""
    man = {"app": "hmedia", "version": "9.9.9"}
    with pytest.raises(portability.Refused) as e:
        portability.check(man, "4.1.1", existing_rows=0)
    assert "9.9.9" in str(e.value) and "4.1.1" in str(e.value), \
        "the refusal has to name both versions or nobody knows what to do"


def test_an_older_export_is_accepted():
    """Accepting one is the entire point — the schema migrations that run at
    boot are what make it possible."""
    portability.check({"app": "hmedia", "version": "1.0.0"}, "4.1.1", existing_rows=0)


def test_an_export_from_another_app_is_refused():
    with pytest.raises(portability.Refused) as e:
        portability.check({"app": "hmtrip", "version": "1.0.0"}, "4.1.1", 0)
    assert "hmtrip" in str(e.value)


def test_the_three_modes_decide_what_happens_to_what_is_here():
    """`empty` refuses, `augment` adds, `replace` overwrites — and the default
    is the one that declines.

    4.2.0 had only `empty`, on the argument that merging is a different
    feature with different questions. It is, and the operator asked for it
    anyway (2026-09-08); the answer is to name the modes rather than to pretend
    one import can be all three. What `augment` does NOT do is stated in what
    the route returns, because "imported 400" with the tags silently gone is
    the failure this feature exists to avoid.
    """
    man = {"app": "hmedia", "version": "1.0.0"}
    # The default declines, which is the safest thing an import can do.
    with pytest.raises(portability.Refused) as e:
        portability.check(man, "4.4.0", existing_rows=1)
    assert "replace" in str(e.value).lower() or "add" in str(e.value).lower(), \
        "the refusal has to name the way forward, not just say no"

    # Both deliberate modes are allowed on a deployment that holds something.
    portability.check(man, "4.4.0", existing_rows=1, mode="augment")
    portability.check(man, "4.4.0", existing_rows=1, mode="replace")
    # And an empty one takes any of them.
    portability.check(man, "4.4.0", existing_rows=0, mode="empty")

    with pytest.raises(portability.Refused):
        portability.check(man, "4.4.0", existing_rows=1, mode="obliterate")


async def test_augment_adds_without_deleting_what_is_here(
    client: AsyncClient, auth_token: str, tmp_path, monkeypatch, deployment_db
):
    """`augment` only ever ADDS, which is why one warning is enough for it and
    `replace` needs two.

    Ids are deliberately not carried across: two deployments both start at 1,
    so the incoming row 7 and the local row 7 are different pictures. Every row
    takes a fresh id, and the links between tables are therefore NOT rebuilt -
    reported rather than half-attached.
    """
    import sqlite3
    for i in range(2):
        assert (await upload(client, auth_token, f"a{i}")).status_code == 200
    dest = str(tmp_path / "aug.tar.gz")
    man = portability.build(dest, media=True, version="4.4.0")
    incoming = man["counts"]["memes"]
    assert incoming >= 2

    # A deployment that already holds something of its own.
    fresh_store = tmp_path / "aug-store"
    fresh_store.mkdir()
    fresh_db = tmp_path / "aug.sqlite"
    con = sqlite3.connect(str(fresh_db))
    con.execute("CREATE TABLE memes (id INTEGER PRIMARY KEY, filename TEXT)")
    con.execute("INSERT INTO memes (filename) VALUES ('mine.jpg')")
    con.commit()
    con.close()
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(fresh_store))
    rebind(monkeypatch, f"sqlite+aiosqlite:///{fresh_db}")

    result = portability.restore(dest, "4.4.0", existing_rows=1, mode="augment")
    assert result["mode"] == "augment"
    assert result["merged"] is not None, "augment did not report what it merged"

    con = sqlite3.connect(str(fresh_db))
    names = [r[0] for r in con.execute("SELECT filename FROM memes")]
    con.close()
    assert "mine.jpg" in names, "augment deleted what was already here"
    assert len(names) > 1, "augment added nothing"


# ------------------------------------------------------------------ the file

async def test_the_export_carries_a_manifest_a_database_and_nothing_derived(
    client: AsyncClient, auth_token: str, tmp_path, deployment_db
):
    await upload(client, auth_token, "one")
    dest = str(tmp_path / "e.tar.gz")
    man = portability.build(dest, media=False, version="4.1.1")

    assert man["app"] == "hmedia"
    assert man["media"] is False
    assert "the media files themselves" in man["excludes"]
    assert man["counts"].get("memes", 0) >= 1, "the manifest has to say what is in it"

    with tarfile.open(dest) as tar:
        names = tar.getnames()
    assert portability.MANIFEST_NAME in names
    assert portability.DB_NAME in names
    assert not [n for n in names if n.startswith(portability.MEDIA_PREFIX)], \
        "media=False must not carry media"
    # NOTHING DERIVED, checked by name rather than trusted: thumbnails and
    # embeddings are rebuildable and multiply the file for no recoverable
    # information.
    assert not [n for n in names if "thumbnail" in n or "embedding" in n or "/ocr/" in n]


async def test_media_is_a_toggle_and_the_manifest_says_which(
    client: AsyncClient, auth_token: str, tmp_path, deployment_db
):
    """The two answers are different jobs and one file cannot be both: the
    small export is what somebody can download over a hotel connection, the
    whole thing is what you keep if you are leaving."""
    await upload(client, auth_token, "two")
    with_media = str(tmp_path / "w.tar.gz")
    man = portability.build(with_media, media=True, version="4.1.1")
    assert man["media"] is True
    assert "the media files themselves" not in man["excludes"]
    with tarfile.open(with_media) as tar:
        carried = [n for n in tar.getnames() if n.startswith(portability.MEDIA_PREFIX)]
    assert carried, "media=True carried no files"


async def test_the_database_copy_is_readable_and_holds_the_rows(
    client: AsyncClient, auth_token: str, tmp_path, deployment_db
):
    """`VACUUM INTO`, not `cp`. A copy omitting the `-wal` is a database
    missing its most recent writes and it OPENS PERFECTLY HAPPILY — so the
    damage is invisible until somebody looks for something recent."""
    import sqlite3
    r = await upload(client, auth_token, "recent")
    assert r.status_code == 200
    dest = str(tmp_path / "db.sqlite")
    portability.snapshot_db(dest)
    conn = sqlite3.connect(dest)
    n = conn.execute("SELECT COUNT(*) FROM memes").fetchone()[0]
    conn.close()
    assert n >= 1, "the newest write is missing from the copy"


# ------------------------------------------------------------- the round trip

async def test_export_then_import_restores_the_same_rows(
    client: AsyncClient, auth_token: str, admin_user, tmp_path, monkeypatch, deployment_db
):
    """The whole feature, end to end. A restore that has never been exercised
    is a claim rather than a backup."""
    import sqlite3
    for i in range(3):
        assert (await upload(client, auth_token, f"r{i}")).status_code == 200

    dest = str(tmp_path / "round.tar.gz")
    man = portability.build(dest, media=True, version="4.1.1")
    before = man["counts"]["memes"]
    assert before >= 3

    # Import into a deployment whose storage is somewhere else entirely, which
    # is what "somewhere else" means.
    fresh_store = tmp_path / "fresh-store"
    fresh_store.mkdir()
    fresh_db = tmp_path / "fresh.sqlite"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(fresh_store))
    rebind(monkeypatch, f"sqlite+aiosqlite:///{fresh_db}")

    result = portability.restore(dest, "4.1.1", existing_rows=0)
    assert result["manifest"]["app"] == "hmedia"
    assert result["media_files"] >= 3, "the pictures did not come across"

    conn = sqlite3.connect(str(fresh_db))
    after = conn.execute("SELECT COUNT(*) FROM memes").fetchone()[0]
    conn.close()
    assert after == before, f"{before} rows exported, {after} arrived"


async def test_an_archive_naming_a_path_outside_the_store_is_refused(tmp_path, monkeypatch):
    """This route takes a file FROM A PERSON, so a crafted archive naming
    `../../etc/something` would write outside the store. The traversal check is
    the difference between an import and an arbitrary file write."""
    store = tmp_path / "store"
    store.mkdir()
    db_src = tmp_path / "src.sqlite"
    import sqlite3
    # A database the whole-file check accepts (6.06.0), so the test still
    # reaches the media members it is about.
    c = sqlite3.connect(str(db_src))
    c.execute("CREATE TABLE users (id INTEGER, role TEXT, is_active BOOLEAN)")
    c.execute("CREATE TABLE memes (id INTEGER)")
    c.execute("INSERT INTO users VALUES (1, 'admin', 1)")
    c.commit()
    c.close()

    evil = str(tmp_path / "evil.tar.gz")
    with tarfile.open(evil, "w:gz") as tar:
        blob = json.dumps({"app": "hmedia", "version": "1.0.0", "media": True}).encode()
        info = tarfile.TarInfo(portability.MANIFEST_NAME)
        info.size = len(blob)
        tar.addfile(info, io.BytesIO(blob))
        tar.add(str(db_src), arcname=portability.DB_NAME)
        payload = b"owned"
        bad = tarfile.TarInfo(portability.MEDIA_PREFIX + "../../escaped.txt")
        bad.size = len(payload)
        tar.addfile(bad, io.BytesIO(payload))

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(store))
    rebind(monkeypatch, f"sqlite+aiosqlite:///{tmp_path}/out.sqlite")
    result = portability.restore(evil, "4.1.1", existing_rows=0)
    assert result["media_files"] == 0, "the traversing member was written"
    assert not (tmp_path / "escaped.txt").exists(), "a file escaped the store"


# ------------------------------------------------------------------ the routes

async def test_media_is_included_unless_it_is_turned_off(
    client: AsyncClient, admin_token: str, deployment_db
):
    """The default is the BACKUP, not the convenient file.

    This was the other way round for about an hour, on the argument that the
    small export is the one somebody can actually download. That optimises for
    the easy case and gets the important one wrong: an export without the
    pictures is not a copy of the archive, it is a copy of the INDEX to an
    archive that no longer exists - and the person who needs it will not find
    out until the day they need it.
    """
    import inspect
    from app.api import portability_api

    sig = inspect.signature(portability_api.export_archive)
    assert sig.parameters["media"].default is True, \
        "an export that quietly leaves the pictures out is not a backup"

    await upload(client, admin_token, "default")
    r = await client.get("/api/admin/backup/export", headers=hmc.menu_headers())
    assert r.status_code == 200
    assert "with-media" in r.headers.get("content-disposition", ""), \
        "the filename has to say which of the two files this is"


async def test_the_routes_are_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """An export is the whole archive in one file and an import replaces it.
    Neither is something an ordinary account does, and since HMC#557 neither is an
    admin's own token: HMC has checked the person is its admin and calls as itself."""
    for tok in (auth_token, admin_token):
        h = {"Authorization": f"Bearer {tok}"}
        assert (await client.get("/api/admin/backup/export", headers=h)).status_code == 403
        assert (await client.post("/api/admin/backup/import", headers=h,
                                  files={"file": ("x.tar.gz", b"x", "application/gzip")})
                ).status_code == 403
    assert (await client.get("/api/admin/backup/export")).status_code == 401


# -------------------------------------------------- the wiring, not the module

async def test_the_import_ROUTE_accepts_the_file_the_export_ROUTE_produces(
        client: AsyncClient, admin_token: str, deployment_db):
    """THE COLLISION THIS EXISTS FOR, and it shipped in 4.4.0.

    `admin.py` and `portability_api.py` both declared `POST /api/admin/import`.
    FastAPI resolves a duplicate path by registration order and says nothing -
    no warning, no startup error - so every backup import went to the ZIP
    ARCHIVE importer and came back "Upload a .zip archive". The panel was
    right, the module was right, and the wiring between them did not exist.

    Every test above this line exercises `app/portability.py` directly or hits
    `/export`, which did not collide. That is the lesson: a module test cannot
    see a route that belongs to somebody else. Found by the round-trip drill
    hm#69 asked for, and asserted here so it cannot come back quietly - the
    failure mode is a 400 mentioning zip.
    """
    h = hmc.menu_headers()
    await upload(client, admin_token, "default")
    blob = (await client.get("/api/admin/backup/export?media=false",
                             headers=h)).content

    r = await client.post("/api/admin/backup/import", headers=h,
                          files={"file": ("export.tar.gz", blob,
                                          "application/gzip")})
    # It must reach `portability.check`, which has an opinion about a
    # populated deployment. Anything mentioning a zip means the request landed
    # in the archive importer again.
    assert "zip" not in r.text.lower(), (
        f"the backup import is being answered by the archive importer: {r.text}")
    assert r.status_code in (200, 409), r.text


def test_no_two_routers_claim_the_same_path():
    """A namespace is a convention; this is the check.

    It walks the app as it is actually MOUNTED rather than reading main.py,
    because what decides a collision is the registration order at runtime.
    """
    from collections import Counter

    import main

    seen = Counter()
    for entry in main.app.routes:
        router = getattr(entry, "original_router", None)
        if router is not None:
            prefix = getattr(getattr(entry, "include_context", None),
                             "prefix", "") or ""
            for route in router.routes:
                for method in getattr(route, "methods", None) or []:
                    seen[(method, prefix + route.path)] += 1
            continue
        for method in getattr(entry, "methods", None) or []:
            seen[(method, getattr(entry, "path", ""))] += 1

    # A GUARD ON THE WALK ITSELF. The first version of this counted 14 routes
    # instead of 126, because an included router is not a plain route object
    # and the obvious traversal finds none of them - so it reported zero
    # duplicates while the duplicate was there. A check that asserts about
    # nothing passes for ever.
    assert sum(seen.values()) > 50, (
        "the walk found almost no routes, so it is asserting about nothing - "
        "the mounted-router shape changed and this needs rewriting")
    dups = {k: v for k, v in seen.items() if v > 1}
    assert not dups, f"two routers claim the same path: {dups}"
