"""Take the archive out, and put it back somewhere else.

**Restic already answers "the disk died."** This answers three different
questions - *I want this somewhere else*, *I want to try an upgrade*, and *I
want to leave* - and the third is what makes the other two trustworthy. A
restic snapshot is files on one host, restored by somebody with the repository
password and a shell; an export is one file a person downloads, keeps on a
laptop, and hands to a deployment that has nothing.

**ONE FILE, no tool needed to read it back.** A `.tar.gz` a stranger can open
with the thing their operating system already has, because the person holding
it may be restoring precisely because the machine that made it is gone.

**THE DATABASE IS COPIED WITH `VACUUM INTO`, NOT `cp`.** A copy that omits the
`-wal` is a database missing its most recent writes, and it opens perfectly
happily - so the damage is invisible until somebody looks for something recent.
`VACUUM INTO` asks SQLite for a consistent copy while the app keeps serving.

**NOTHING DERIVED.** No thumbnails, no embeddings, no OCR sidecars, no model
weights. All of it is rebuildable from the originals, and shipping it multiplies
the export for no recoverable information: the CLIP weights alone are
582 MB against a 207 MB archive.

**MEDIA IS IN BY DEFAULT, and leaving it out is the deliberate act** (operator,
2026-09-07). The two answers are different jobs and one file cannot be both:

  *with* - the whole thing, 8.7 GB for this household. This is what an export
  IS: the copy you keep in case you lose the machine, and the one you take if
  you are leaving.

  *without* - a few hundred kilobytes: the structure, the words, the people,
  the corrections. Right for moving a deployment to a box that still has its
  storage, for testing an upgrade, or for reading what the archive knew.

This was the other way round for about an hour, on the argument that the small
file is the one somebody can actually download. That optimises for the easy
case and gets the important one wrong: **an export without the pictures is not
a copy of the archive, it is a copy of the index to an archive that no longer
exists** - and the person who needs it will not find out until the day they
need it. A default that silently produces something less than a backup is the
wrong default however convenient.

An export without media is HONEST about it rather than quietly producing rows
whose files 404: the manifest says `media: false`, and the import reports how
many rows arrived without bytes behind them.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tarfile
import tempfile
import time
from typing import Iterator, Optional

from app import profiles
from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.portability")

MANIFEST_NAME = "manifest.json"
DB_NAME = "database.sqlite"
MEDIA_PREFIX = "media/"

# Everything that is NOT in the export, named rather than implied - a reader
# deciding whether this file is enough should not have to infer it.
DERIVED = ("thumbnails", "ocr sidecars", "CLIP embeddings", "model weights",
           "the search index")


def _db_path() -> str:
    """The SQLite file THE APP IS ACTUALLY SERVING FROM, or "" if not SQLite.

    Taken from the live engine rather than from `settings.DATABASE_URL`, and
    the difference is not academic: an export must never snapshot a different
    database from the one being read. They agree in production and diverge the
    moment anything rebinds the session - which is exactly what the test suite
    does, and it is how this was noticed.

    `settings` is still the fallback, for a caller that runs before the engine
    exists.
    """
    url = ""
    try:
        from app.database import engine
        url = str(engine.url)
    except Exception:                                   # pragma: no cover
        pass
    if "sqlite" not in url:
        url = settings.DATABASE_URL
    if "sqlite" not in url:
        return ""
    tail = url.split("///")[-1]
    return os.path.abspath(tail)


def snapshot_db(into: str) -> None:
    """A consistent copy, taken while the app is serving.

    `VACUUM INTO` rather than `cp`: see the module docstring. It also compacts,
    which matters here because the export is meant to be downloaded.
    """
    src = _db_path()
    if not src or not os.path.exists(src):
        raise FileNotFoundError(f"no SQLite database at {src!r}")
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        conn.execute("VACUUM INTO ?", (into,))
    finally:
        conn.close()


def counts(db_file: str) -> dict:
    """Row counts, for the manifest and for the import to check against.

    The point is not bookkeeping: an import that says "done" without saying
    what arrived is indistinguishable from one that silently dropped half.
    """
    out = {}
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'")]
        for table in tables:
            try:
                out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                continue
    finally:
        conn.close()
    return out


def manifest(db_file: str, media: bool, version: str,
             extra: Optional[dict] = None) -> dict:
    return {**(extra or {}),
        # WHICH APP. An export from another product must not be half-imported
        # before anybody notices.
        "app": "hmedia",
        "version": version,
        # The profile IN EFFECT, which since 5.9.0 may come from page two of
        # the first-run flow rather than the environment.
        "profile": profiles.get(settings.PROFILE).key,
        "taken_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "media": media,
        "counts": counts(db_file),
        # WHAT IS ABSENT, in words. An export is made to be forwarded, and the
        # person receiving it is entitled to know what it will not restore.
        "excludes": list(DERIVED) + ([] if media else ["the media files themselves"]),
    }


def media_files() -> Iterator[tuple]:
    """Every stored original, as (absolute path, name inside the archive).

    The store is sharded `<dir>/<ab>/<file>`, so this walks rather than lists -
    `os.listdir` on a sharded store returns 256 directories and no files, which
    once read as "the archive is empty".
    """
    root = os.path.abspath(settings.UPLOAD_DIR)
    if not os.path.isdir(root):
        return
    for dirpath, dirs, files in os.walk(root):
        # Not a dot-directory: `.ingest` holds uploads still arriving (HMC#259).
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            full = os.path.join(dirpath, name)
            yield full, MEDIA_PREFIX + os.path.relpath(full, root)


def build(dest: str, media: bool, version: str, extra: Optional[dict] = None) -> dict:
    """Write the export to `dest`. Returns the manifest that went in it.

    `extra` adds keys to the manifest (a snapshot's `trigger`, app/snapshots.py)."""
    with tempfile.TemporaryDirectory() as tmp:
        db_copy = os.path.join(tmp, DB_NAME)
        snapshot_db(db_copy)
        man = manifest(db_copy, media, version, extra)

        # `w|gz` - a STREAM, not a seekable archive. The whole point is that an
        # 8.7 GB export never has to exist twice, and a tarfile opened for
        # random access would want to seek.
        with tarfile.open(dest, "w|gz") as tar:
            info = tarfile.TarInfo(MANIFEST_NAME)
            blob = json.dumps(man, indent=2).encode()
            info.size = len(blob)
            import io
            tar.addfile(info, io.BytesIO(blob))
            tar.add(db_copy, arcname=DB_NAME)
            if media:
                n = 0
                for full, arcname in media_files():
                    try:
                        tar.add(full, arcname=arcname)
                        n += 1
                    except OSError as e:
                        # A file that vanished under us is reported, never
                        # fatal: an export that fails at 90% of 8.7 GB because
                        # of one deleted picture is an export nobody completes.
                        log.warning("export_file_skipped",
                                    extra={"path": full, "error": str(e)})
                log.info("export_media", extra={"files": n})
    return man


class Refused(Exception):
    """An import that must not proceed, with the reason in words."""


def _version_tuple(v: str) -> tuple:
    try:
        return tuple(int(p) for p in v.strip().split("."))
    except ValueError:
        return ()


def check(man: dict, our_version: str, existing_rows: int,
          mode: str = "empty") -> None:
    """Everything that must be true before a byte is written.

    Each refusal is a different mistake and each says which.
    """
    if man.get("app") != "hmedia":
        raise Refused(f"This is an export from {man.get('app') or 'something else'}, "
                      "not from hmedia.")

    theirs, ours = _version_tuple(man.get("version", "")), _version_tuple(our_version)
    if theirs and ours and theirs > ours:
        # NEWER REFUSES. A file written by a later version can contain columns
        # and shapes this build has never heard of, and the failure is silent:
        # rows import, fields vanish.
        raise Refused(
            f"That export is from version {man['version']} and this deployment "
            f"is {our_version}. Upgrade this one first — importing a newer "
            "export loses whatever it knows that this build does not.")

    # WHAT HAPPENS TO WHAT IS ALREADY HERE. Three answers, and the operator
    # asked for the second and third (2026-09-08):
    #
    #   `empty`   - refuse if anything is here. The original behaviour and
    #               still the default: the safest thing an import can do is
    #               decline.
    #   `augment` - keep what is here and add what the file has. Nothing is
    #               deleted, so the worst case is duplicates. Recoverable,
    #               which is why one warning is enough.
    #   `replace` - the database and the media are REPLACED. Everything in
    #               this deployment that is not in the file is gone and there
    #               is no undo. Two warnings, because a single confirmation is
    #               something people click through.
    if mode not in ("empty", "augment", "replace"):
        raise Refused(f"Unknown import mode {mode!r}.")
    if existing_rows and mode == "empty":
        raise Refused(
            "This deployment already holds something. Choose whether to add to "
            "it or to replace it - or start a fresh deployment and import "
            "there.")


def _merge_db(incoming: str, target: str) -> dict:
    """AUGMENT: copy the incoming rows in beside what is already here.

    **Ids are not carried across.** Two deployments both start at 1, so the
    incoming row 7 and the local row 7 are different pictures; keeping the id
    would either overwrite one or fail on the primary key. Every row is
    inserted without its id and takes a fresh one - which is why this is
    `augment` and not `merge`: the relationships between tables are NOT
    rebuilt, because doing that correctly needs a mapping for every foreign
    key and one wrong mapping silently attaches a caption to another picture.

    So what augment restores is **the items and their own fields**. The people
    named in an incoming photo are not re-linked; they are reported as
    not carried, rather than half-attached.

    That is a real limitation and it is stated in what the route returns,
    because "imported 400" with the names silently gone is the failure this
    whole feature exists to avoid.
    """
    added = {}
    skipped = []
    con = sqlite3.connect(target)
    try:
        con.execute("ATTACH DATABASE ? AS incoming", (incoming,))
        rows = [r[0] for r in con.execute(
            "SELECT name FROM incoming.sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'")]
        here = {r[0] for r in con.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table'")}
        for table in rows:
            if table not in here:
                skipped.append(table)
                continue
            cols_here = {r[1] for r in con.execute(f"PRAGMA main.table_info({table})")}
            cols_in = [r[1] for r in con.execute(f"PRAGMA incoming.table_info({table})")]
            # Only the columns BOTH sides have, so an older export missing a
            # column added since still imports - which is the point of
            # accepting older files at all.
            shared = [c for c in cols_in if c in cols_here and c != "id"]
            if not shared:
                skipped.append(table)
                continue
            names = ", ".join(f'"{c}"' for c in shared)
            try:
                before = con.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0]
                con.execute(
                    f"INSERT OR IGNORE INTO main.{table} ({names}) "
                    f"SELECT {names} FROM incoming.{table}")
                after = con.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0]
                if after != before:
                    added[table] = after - before
            except sqlite3.Error as e:
                # One table that will not merge must not lose the rest. A
                # unique constraint on a username is the ordinary case here.
                skipped.append(f"{table} ({e.__class__.__name__})")
        con.commit()
    finally:
        try:
            con.execute("DETACH DATABASE incoming")
        except sqlite3.Error:
            pass
        con.close()
    return {"added": added, "not_merged": skipped}


def _carry_profile(db_path: str, profile: Optional[str]) -> None:
    """Write the export's profile into the restored database, if it has none.

    A restore on page four of the first-run flow replaces the database page
    two wrote the profile into. An export from before 5.9.0 carries its profile
    only in the manifest - the deployment took it from the environment - so
    without this, an unpinned instance restored from a recipes archive would
    come back up as memes. INSERT OR IGNORE: a newer export that holds its own
    row keeps it.
    """
    if not profile or not profiles.is_known(profile):
        return
    try:
        con = sqlite3.connect(db_path)
        try:
            con.execute("INSERT OR IGNORE INTO app_settings (key, value) "
                        "VALUES ('profile', ?)", (profile,))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        log.warning("import_profile_not_carried", extra={"detail": str(e)})


def _check_whole(db_file: str, need_admin: bool) -> None:
    """THE FILE WHOLE, BEFORE THE FIRST WRITE (hmkit blocks/backup.md "Restore
    is part of the feature"): SQLite header, `integrity_check`, the app's own
    tables and, when it replaces this deployment, an admin who could sign in.
    Opened `immutable=1` so a read-only open leaves no `-wal`/`-shm` beside it.
    """
    with open(db_file, "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise Refused("The database in that file is not SQLite.")
    conn = sqlite3.connect(f"file:{db_file}?mode=ro&immutable=1", uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Refused("The database in that file is damaged (integrity check failed).")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"users", "memes"} <= tables:
            raise Refused("The database in that file has no hmedia tables.")
        if need_admin and conn.execute(
                "SELECT 1 FROM users WHERE role = 'admin' AND is_active = 1 LIMIT 1").fetchone() is None:
            raise Refused("That file has no admin who could sign in; restoring it "
                          "would lock everybody out.")
    except sqlite3.Error as e:
        raise Refused(f"The database in that file cannot be read ({e}).")
    finally:
        conn.close()


def restore(tar_path: str, our_version: str, existing_rows: int,
            mode: str = "empty") -> dict:
    """Unpack an export over this deployment. Returns what arrived.

    `mode` decides what happens to what is already here - see `check()`.
    `augment` keeps it and adds; `replace` and `empty` write the incoming
    database over the top.
    """
    with tarfile.open(tar_path, "r:*") as tar:
        member = tar.extractfile(MANIFEST_NAME)
        if member is None:
            raise Refused("That file has no manifest — it is not an hmedia export.")
        man = json.loads(member.read().decode())
        check(man, our_version, existing_rows, mode)

        db_member = tar.getmember(DB_NAME)
        target_db = _db_path()
        os.makedirs(os.path.dirname(target_db), exist_ok=True)

        # WRITE BESIDE, THEN RENAME. A half-written database at the live path
        # is an app that starts and answers wrongly; a rename is atomic on the
        # same filesystem, so the deployment is either the old one or the new
        # one and never a mixture.
        tmp_db = target_db + ".importing"
        with tar.extractfile(db_member) as src, open(tmp_db, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
        try:
            _check_whole(tmp_db, need_admin=mode != "augment")
        except Refused:
            os.unlink(tmp_db)
            raise

        merged = None
        if mode == "augment" and os.path.exists(target_db):
            # Nothing local is deleted. The incoming database is read beside
            # the live one and its rows are copied in.
            merged = _merge_db(tmp_db, target_db)
            os.unlink(tmp_db)
        else:
            # The `-wal` and `-shm` of the OLD database describe a file that is
            # about to be replaced. Left behind, SQLite would read them against
            # the new one.
            for suffix in ("-wal", "-shm"):
                stale = target_db + suffix
                if os.path.exists(stale):
                    os.unlink(stale)
            os.replace(tmp_db, target_db)
            _carry_profile(target_db, man.get("profile"))

        restored = 0
        root = os.path.abspath(settings.UPLOAD_DIR)
        for m in tar.getmembers():
            if not m.name.startswith(MEDIA_PREFIX) or not m.isfile():
                continue
            rel = m.name[len(MEDIA_PREFIX):]
            # PATH TRAVERSAL. A crafted archive naming `../../etc/something`
            # would otherwise write outside the store, and this route takes a
            # file from a person rather than from the app.
            dest = os.path.normpath(os.path.join(root, rel))
            if not dest.startswith(root + os.sep):
                # `member`, not `name`: `name` is a RESERVED LogRecord
                # attribute and `extra={"name": ...}` raises
                # `KeyError: Attempt to overwrite 'name' in LogRecord` - which
                # fails the request, and only once logging is configured, so it
                # passes in isolation and breaks in the app. Already paid for
                # once in a route that logged a tag name; paid for again here.
                log.warning("import_path_refused", extra={"member": m.name})
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with tar.extractfile(m) as src, open(dest, "wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
            restored += 1

    log.info("import_done", extra={"media_files": restored, "mode": mode,
                                   "had_media": bool(man.get("media"))})
    return {"manifest": man, "media_files": restored, "mode": mode,
            "merged": merged}
