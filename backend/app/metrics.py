"""Prometheus metrics - four numbers, no dependency.

**Prometheus, not OpenTelemetry (decided 2026-08-29, PRQ-1.3).** This host
already runs Prometheus + Grafana and scrapes every other service on it. An
OTLP exporter would mean a second pipeline, a collector to run and an SDK
inside an internet-facing image, to deliver four numbers to the same
dashboards. `OTEL_ENABLED`/`OTEL_ENDPOINT` were read into settings and used
nowhere for the whole life of the project; they are gone.

**Hand-rolled rather than `prometheus_client`.** The text exposition format for
four metrics is the twenty lines below. A scrape endpoint is the one thing that
must keep working when the app is unwell, so it depends on nothing that can
fail to import, and the image carries no extra package for it.

**The names.** The requirement writes them `hm.meme.*`; a dot is not legal in a
Prometheus metric name, so the wire spelling is `hm_media_*`. Both are recorded
so neither reads as drift.

**Two are gauges although the original spec called them counters.** A
Prometheus counter may only increase. Memes and users are both deletable, and a
counter that goes down makes `rate()` read the drop as a process restart and
draw a spike. Logins genuinely only accumulate, so that one is a real counter.
"""
from __future__ import annotations

import threading

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Meme, User


class _Counters:
    """Process-lifetime counters.

    A lock because uvicorn serves from a thread pool and `+= 1` on a Python int
    is not atomic across threads in the way it looks. Cheap, and the alternative
    is a login count that is quietly low under load.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # WHAT HAPPENED TO THE ARCHIVE, as counters rather than as a gauge.
        #
        # `hm_media_item_count` is a level and cannot tell "nobody touched it"
        # from "forty added and forty deleted" - and with anonymous reading
        # available, the question worth alerting on is the RATE of change, not
        # the total. A counter is what `rate()` needs; the gauge stays because
        # it answers a different question.
        self.added = 0
        self.deleted = 0
        self.edited = 0

    def record(self, what: str, n: int = 1) -> None:
        """One place, so a new call site cannot invent a fourth verb."""
        if what not in ("added", "deleted", "edited"):
            return
        with self._lock:
            setattr(self, what, getattr(self, what) + n)

    def reset(self) -> None:
        with self._lock:
            self.added = self.deleted = self.edited = 0


counters = _Counters()


def _line(name: str, help_text: str, kind: str, value: float) -> str:
    return (
        f"# HELP {name} {help_text}\n"
        f"# TYPE {name} {kind}\n"
        f"{name} {value}\n"
    )


async def render(db: AsyncSession) -> str:
    """The exposition body.

    The counts are read from the database at scrape time rather than tracked
    incrementally. Deliberate: an incremental count drifts the first time a row
    is deleted by a path that forgot to decrement it, and drifts silently, which
    is the failure mode a metric exists to catch rather than to have. A scrape
    is every 15-60s and this is two indexed COUNTs.
    """
    memes = (await db.execute(select(func.count(Meme.id)))).scalar() or 0
    users = (await db.execute(select(func.count(User.id)))).scalar() or 0

    return (
        _line("hm_media_running",
              "1 while the application is serving requests.", "gauge", 1)
        + _line("hm_media_item_count",
                "Memes currently stored.", "gauge", memes)
        + _line("hm_media_users_count",
                "Registered user accounts.", "gauge", users)
        + _line("hm_media_added_total",
                "Memes stored since this process started.",
                "counter", counters.added)
        + _line("hm_media_deleted_total",
                "Memes removed since this process started.",
                "counter", counters.deleted)
        + _line("hm_media_edited_total",
                "Meme records altered since this process started - text, fields "
                "or the favourite flag.",
                "counter", counters.edited)
    )
