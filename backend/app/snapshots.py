"""`admin.backup`: the snapshot HMC asks for before zerobyte runs (hmkit
contract/spec.md §8, contract 1.3; blocks/backup.md; HMC#145 step 2).

**THE SNAPSHOT IS THE INDEX-ONLY EXPORT** (`portability.build(media=False)`):
the database through `VACUUM INTO`, a manifest with counts and the trigger,
nothing derived and no media. The media are already files in `data`, which
zerobyte reads directly; copying 8.7 GB into `snapshots` every night would back
the same bytes up twice. So the one thing that cannot be copied live is the
one thing in it, and Admin -> Backup's import ("replace") takes it back: the
restore path is the one the household already has, not a second one.

**WRITTEN BESIDE, FSYNCED, RENAMED.** HMC starts zerobyte on the 201, so a 201
for a half-written file is a corrupt backup with a success recorded against
it. The temporary name starts with a dot and does not match `_NAME`, so a
listing never shows it.

**NAMES ARE UNIQUE AND NEVER REUSED** (blocks/backup.md, hmtree 2.12.0's two
faults): `<app>-<UTC stamp>[-N]-<trigger>.tar.gz`, `N` one past the highest
present in that second, and the list sorts by mtime, not by name.

**ONE AT A TIME, ACROSS PROCESSES.** The lock is an `flock` on a file in
`snapshots`, so the server and the CLI share it; a second caller gets `Busy`
(409 on the route, exit 75 from the CLI).

**NOT BEFORE THE FIRST ADMIN** (blocks/backup.md): a fresh instance's first
snapshot is of an empty database, and on a host being rebuilt it sorts above
the snapshot that was put back to restore from.

hmedia has no pending destructive migration (`drop_legacy` is 5.3.0's and has
run everywhere), so nothing takes a `migration` snapshot yet; the trigger is
listed and kept outside the count for the day one does.
"""
from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from typing import Optional

from app import mount, portability
from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.snapshots")

TRIGGERS = ("hmc", "admin", "cli", "migration")
_SUFFIX = ".tar.gz"
# The id is the file name; anything outside the contract's id alphabet is
# refused before it is joined to a path.
_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NAME = re.compile(r"^[a-z][a-z0-9]{1,23}-(\d{8}T\d{6}Z)(?:-(\d+))?-(" + "|".join(TRIGGERS)
                   + r")" + re.escape(_SUFFIX) + r"$")
_LOCK = ".snapshot.lock"


class Busy(Exception):
    """Another snapshot is running."""


class NotSetUp(Exception):
    """No admin yet: nothing worth keeping, and a snapshot would mislead."""


def directory() -> str:
    return os.path.abspath(settings.SNAPSHOT_DIR)


def keep() -> int:
    return max(1, int(settings.BACKUP_KEEP or 3))


@contextmanager
def _lock():
    d = directory()
    os.makedirs(d, exist_ok=True)
    fd = os.open(os.path.join(d, _LOCK), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy()
        yield
    finally:
        os.close(fd)


def _entry(name: str) -> Optional[dict]:
    m = _NAME.match(name)
    if not m:
        return None
    try:
        st = os.stat(os.path.join(directory(), name))
    except FileNotFoundError:
        return None
    return {"id": name, "created": int(st.st_mtime), "bytes": st.st_size,
            "trigger": m.group(3), "_mtime_ns": st.st_mtime_ns}


def _all() -> list[dict]:
    d = directory()
    if not os.path.isdir(d):
        return []
    rows = [e for e in (_entry(n) for n in os.listdir(d)) if e]
    rows.sort(key=lambda e: e["_mtime_ns"], reverse=True)
    return rows


def listing() -> dict:
    """The `GET <backup>` body, newest first."""
    return {"keep": keep(),
            "snapshots": [{k: v for k, v in e.items() if not k.startswith("_")} for e in _all()]}


def path_for(snapshot_id: str) -> Optional[str]:
    """The file behind an id, or None. Never a path outside `snapshots`."""
    if not _ID.match(snapshot_id or "") or not _NAME.match(snapshot_id):
        return None
    p = os.path.join(directory(), snapshot_id)
    return p if os.path.isfile(p) else None


def _has_admin() -> bool:
    src = portability._db_path()
    if not src or not os.path.exists(src):
        return False
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _name(stamp: str, trigger: str) -> str:
    """One past the highest suffix present for this second, never a freed one."""
    prefix = f"{mount.APP_ID}-{stamp}"
    top = -1
    for e in _all():
        m = _NAME.match(e["id"])
        if e["id"].startswith(prefix + "-") and m.group(1) == stamp:
            top = max(top, int(m.group(2) or 0))
    n = top + 1
    return f"{prefix}{'-' + str(n) if n else ''}-{trigger}{_SUFFIX}"


def _fsync_dir(d: str) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _prune(just_written: str) -> list[str]:
    """Keep the newest `keep()` routine snapshots; a `migration` one is outside
    the count (it is one upgrade's rollback). Runs only after a success."""
    gone = []
    routine = [e for e in _all() if e["trigger"] != "migration"]
    for e in routine[keep():]:
        if e["id"] == just_written:
            continue
        try:
            os.unlink(os.path.join(directory(), e["id"]))
            gone.append(e["id"])
        except FileNotFoundError:
            pass
    return gone


def take(trigger: str) -> dict:
    """Write one snapshot and return its listing entry. Raises Busy or NotSetUp."""
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger {trigger!r}")
    with _lock():
        if not _has_admin():
            raise NotSetUp()
        d = directory()
        name = _name(time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), trigger)
        tmp = os.path.join(d, f".{name}.partial")
        try:
            portability.build(tmp, media=False, version=settings.VERSION,
                              extra={"trigger": trigger})
            with open(tmp, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp, os.path.join(d, name))
            _fsync_dir(d)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        pruned = _prune(name)
        log.info("snapshot_taken", extra={"id": name, "trigger": trigger, "pruned": pruned})
        entry = _entry(name)
        return {k: v for k, v in entry.items() if not k.startswith("_")}


def delete(snapshot_id: str) -> bool:
    p = path_for(snapshot_id)
    if p is None:
        return False
    os.unlink(p)
    return True


def main(argv: list[str]) -> int:
    """`python -m app.snapshots snapshot`: what POST does, `trigger: "cli"`,
    for a standalone install's timer. Exit 75 (EX_TEMPFAIL) while another
    runs, 1 on any other failure."""
    if argv[1:] != ["snapshot"]:
        print("usage: python -m app.snapshots snapshot", file=sys.stderr)
        return 2
    try:
        e = take("cli")
    except Busy:
        print("another snapshot is running", file=sys.stderr)
        return 75
    except NotSetUp:
        print("no admin yet: nothing to snapshot", file=sys.stderr)
        return 1
    except Exception as ex:                              # pragma: no cover
        print(f"snapshot failed: {ex}", file=sys.stderr)
        return 1
    print(e["id"])
    return 0


if __name__ == "__main__":                               # pragma: no cover
    sys.exit(main(sys.argv))
