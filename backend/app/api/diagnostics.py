"""What this process knows about itself, for HMC's menu (`diagnostics`, app/api/menu.py).

Since HMC#557 it is not a downloaded file any more: the facts with the recent log below
them are one menu node, and the browser half went with the Administration page. The history stays below.

A troubleshooting package the operator can download and forward.

Asked for after "Upload complete: 8 / 31 Error" - a report that was true,
urgent, and contained nothing anyone could act on. The failure was a CONNECTION
error, so the client saw "Network error" and the server log had no entry at
all, because the requests never arrived. Five numbers read off a phone into a
chat is one round per day and one place for a digit to go missing.

Two halves, and both matter:

  server  what this process knows about itself - version, config that is safe
          to state, counts, the recent structured log, and the restart evidence
          that turned out to BE the bug last time.
  client  what only the browser can see - viewport, install mode, service
          worker state, cache usage, and the per-file upload outcomes.

**NO USER DATA. Ever.** A diagnostics file is made to be forwarded, so the
export is an ALLOWLIST: a field added later is absent until somebody adds it
here deliberately, rather than quietly travelling. No meme filenames, no OCR
text, no usernames, no email addresses, no tokens.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from collections import Counter, deque
from datetime import datetime, timezone
from typing import Any, Dict, List

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import recognition
from app import profiles
from app.config import settings
from app import storage as file_store
from app.database import get_db
from app.models import Meme, User


PROCESS_STARTED = time.time()

# The recent structured log, in memory. Not the container's log: the person who
# needs this has a browser, not a shell on the box, and asking them for
# `podman logs` is asking them to have access they do not have.
#
# A ring buffer, so it cannot grow without bound. 500 lines is enough to cover
# a failing upload batch and small enough to forward.
RECENT_LOG: deque = deque(maxlen=500)


def record(entry: Dict[str, Any]) -> None:
    RECENT_LOG.append(entry)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


async def build(db: AsyncSession, client: Dict[str, Any] | None = None) -> Dict[str, Any]:
    memes = (await db.execute(select(func.count(Meme.id)))).scalar() or 0
    users = (await db.execute(select(func.count(User.id)))).scalar() or 0

    # Storage. The numbers that answer "did it run out of room", which is the
    # first thing anyone asks about a batch that half-worked.
    storage: Dict[str, Any] = {}
    for name, path in (("uploads", settings.UPLOAD_DIR),
                       ("thumbnails", settings.THUMBNAIL_DIR)):
        try:
            # Walked, not listed. After the store was sharded (app/storage.py)
            # a plain listdir sees 256 directories and zero files, and a count
            # of 0 here reads as "the archive is empty" - the worst possible
            # way for a housekeeping change to announce itself.
            files = sum(1 for _ in file_store.iter_files(path))
            storage[name] = {"path": path, "files": files}
        except Exception as e:
            storage[name] = {"path": path, "error": str(e)}
    try:
        st = os.statvfs(settings.UPLOAD_DIR)
        storage["disk_free_bytes"] = st.f_bavail * st.f_frsize
        storage["disk_total_bytes"] = st.f_blocks * st.f_frsize
    except Exception as e:
        storage["disk_error"] = str(e)

    # The cgroup limits, because "why did it stop" is usually "it was capped".
    # A container that was OOM-killed or CPU-throttled looks, from a browser,
    # exactly like a network fault.
    limits: Dict[str, Any] = {}
    for key, path in (
        ("memory_max", "/sys/fs/cgroup/memory.max"),
        ("memory_current", "/sys/fs/cgroup/memory.current"),
        ("cpu_max", "/sys/fs/cgroup/cpu.max"),
    ):
        try:
            limits[key] = open(path).read().strip()
        except Exception:
            pass
    try:
        # nr_throttled > 0 means the CPU limit is actually biting, which is the
        # difference between "slow code" and "not enough CPU".
        for line in open("/sys/fs/cgroup/cpu.stat"):
            k, _, v = line.partition(" ")
            if k in ("nr_throttled", "throttled_usec", "nr_periods"):
                limits[k] = v.strip()
    except Exception:
        pass
    try:
        limits["oom_events"] = [
            l.strip() for l in open("/sys/fs/cgroup/memory.events")
            if l.startswith("oom")
        ]
    except Exception:
        pass

    log_levels = Counter(e.get("level") for e in RECENT_LOG)
    statuses = Counter(
        e.get("status_code") for e in RECENT_LOG if e.get("status_code")
    )

    return {
        "schema": "hmedia-diagnostics/1",
        "generated_at": _iso(time.time()),
        "app": {
            "name": settings.APP_NAME,
            "version": settings.VERSION,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "uptime_seconds": round(time.time() - PROCESS_STARTED, 1),
            "started_at": _iso(PROCESS_STARTED),
        },
        # Settings that are safe to state. NOT the database URL, NOT the secret
        # key, NOT any API key - an allowlist, not a filter, so a new setting is
        # absent by default rather than exposed by default.
        "config": {
            "debug": settings.DEBUG,
            "max_file_size": profiles.max_file_size(settings.PROFILE),
            "allowed_extensions": settings.ALLOWED_EXTENSIONS,
            # NOT here since 5.6.0: it is an instance setting now, not a
            # deploy-time one, and this block is deliberately "settings that
            # are safe to state" about the PROCESS. Whether the AI section is
            # switched on is on the administration page, one control away from
            # whoever is reading this file.
            "metrics_enabled": settings.METRICS_ENABLED,
            # On or off, and if off, WHY - "picture search does nothing"
            # is otherwise a report nobody can act on.
            "recognition": recognition.status(probe=True),
            "database_dialect": settings.DATABASE_URL.split(":")[0],
        },
        "counts": {"memes": memes, "users": users},
        "storage": storage,
        "limits": limits,
        "capabilities": _capabilities(),
        "log": {
            "kept": len(RECENT_LOG),
            "capacity": RECENT_LOG.maxlen,
            "levels": dict(log_levels),
            "http_status_counts": {str(k): v for k, v in statuses.items()},
            "entries": list(RECENT_LOG),
        },
        # Whatever the page chose to tell us. Echoed, never trusted.
        "client": client or {"note": "not supplied - fetched without a client report"},
    }


def _capabilities() -> Dict[str, Any]:
    """What this build can actually do.

    HEIC is here because its absence WAS the first diagnosis of the reported
    upload failure, and being able to see it stated would have settled that in
    one round instead of several.
    """
    caps: Dict[str, Any] = {}
    try:
        from app.api.memes import HEIF_SUPPORTED

        caps["heif"] = HEIF_SUPPORTED
    except Exception as e:
        caps["heif"] = f"unknown: {e}"
    try:
        import pytesseract

        caps["tesseract_version"] = str(pytesseract.get_tesseract_version())
        caps["tesseract_languages"] = sorted(pytesseract.get_languages())
    except Exception as e:
        caps["tesseract"] = f"unavailable: {e}"
    try:
        from app.plugins import plugin_manager

        caps["plugins_loaded"] = [p["name"] for p in plugin_manager.list_plugins()]
    except Exception as e:
        caps["plugins"] = f"unknown: {e}"
    return caps
