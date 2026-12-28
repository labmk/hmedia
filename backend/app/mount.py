"""Base-path mounting and per-deployment identity (hmkit contract/spec.md §1
& §2).

One image, two deployments (hmfoto and the meme archive) that
will share ONE origin under HMC (its own hostname, never this app's - no
hostname belongs in application code, hmkit blocks/deployment.md "A
stranger's deployment"), so two things have to be told apart from an
environment variable each: which path a request arrives under
(`HMEDIA_BASE_PATH`) and which deployment this process IS (`HMEDIA_APP_ID`).
The second exists because namespacing by the PRODUCT name (`hmedia:`) would
make both read each other's locale, skin, cache limit and grid the
moment they share an origin — the contract's `app` field is this id, not
the product's.

Ported from hmbi's `hmbi/mount.py`, itself
ported from hmtrip's `app/mount.py` — same shape, so a person who has read
one reads the others for free.

`BASE` is `""` for `/` and `/<id>` otherwise, so `url(p) = BASE + p` is
exactly `p` when standalone — the reason "standalone behaviour must not
change" is automatic rather than a second code path to keep in step.
"""
from __future__ import annotations

import os
import re
import sys

_BASE_PATTERN = re.compile(r"^/[a-z][a-z0-9]{1,23}$")
# Same shape as the base path: a deployment id IS the mount name (contract
# §1, "app (lowercase, 2-24 chars, the mount name)"), so one pattern serves
# both and a name that could not be a path segment could not be an `app`
# either.
_APP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]{1,23}$")


def _base_path() -> str:
    raw = os.environ.get("HMEDIA_BASE_PATH", "/")
    if raw == "/":
        return ""
    if not _BASE_PATTERN.match(raw):
        sys.exit(
            "HMEDIA_BASE_PATH must be \"/\" or \"/<name>\" matching "
            f"^/[a-z][a-z0-9]{{1,23}}$ (hmkit contract/spec.md §2), got {raw!r}"
        )
    return raw


def _app_id() -> str:
    # Unset and mounted: the mount name IS the deployment (contract §1), so the
    # label does not ship an id. It used to ship "hmedia", and HMC's "image and
    # latest manifest" offered that as the shipped value over a deployment's
    # own: a deployment took it and came up as somebody else (HMC op 64, 2026-10-09).
    raw = os.environ.get("HMEDIA_APP_ID") or (_base_path()[1:] or "hmedia")
    if not _APP_ID_PATTERN.match(raw):
        sys.exit(
            "HMEDIA_APP_ID must match ^[a-z][a-z0-9]{1,23}$ (hmkit "
            f"contract/spec.md §1, the app is the mount name), got {raw!r}"
        )
    return raw


# Computed once at import, like every other environment-read constant here
# (app.config.settings) — tests that need a different value monkeypatch the
# environment and `importlib.reload(mount)`.
BASE = _base_path()
APP_ID = _app_id()


def base() -> str:
    """`BASE`, through a function rather than a bare import — a bare
    `from .mount import BASE` copies today's value and goes stale across a
    test's `importlib.reload(mount)`, where a function stays live because its
    own `__globals__` is this module's (reloaded) namespace."""
    return BASE


def app_id() -> str:
    """Same reasoning as `base()`, for `APP_ID`."""
    return APP_ID


def url(p: str) -> str:
    """`BASE + p` for a root-relative `p`.

    Every emitted root-relative URL goes through this: HTML href/src/action,
    every redirect, `Location` headers, the manifest's icon URLs, and
    anything else the server writes into a response body.
    """
    assert p.startswith("/"), f"url() takes a root-relative path, got {p!r}"
    return BASE + p


class MountMiddleware:
    """Outermost ASGI middleware; a no-op with BASE empty.

    With a non-empty BASE: `BASE` alone redirects 308 to `BASE/`, and `/`
    302 to `BASE/`; `BASE/...` is served with the prefix stripped from
    `scope["path"]` (and `scope["root_path"]` set to `BASE`), so every route
    underneath sees the same path it would standalone; anything else is 404
    — HMC is the only thing that may put another app's traffic on this
    origin, and it always addresses this deployment under `BASE`.
    """

    def __init__(self, app):
        self.app = app

    def __getattr__(self, name):
        """Transparent access to the wrapped app for everything this class
        does not define itself. `main.py` reassigns its module-level `app`
        to `MountMiddleware(app)` so uvicorn serves through it, and the test
        suite's fixtures still do `from main import app; app.dependency_
        overrides[get_db] = ...` (FastAPI's own mechanism) - a raw ASGI
        wrapper with no such attribute would break every one of them."""
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if not BASE or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path == BASE:
            await _redirect(send, BASE + "/")
            return
        if path == "/":
            # Only the deployment's own hostname ever sends "/" here: on
            # HMC's origin Traefik gives "/" to HMC. So the LAN break-glass
            # address keeps working while mounted. 302, not 308: unenroll
            # takes the base path away again.
            await _redirect(send, BASE + "/", 302)
            return
        if path.startswith(BASE + "/"):
            scope = dict(scope)
            scope["path"] = path[len(BASE):]
            scope["root_path"] = scope.get("root_path", "") + BASE
            await self.app(scope, receive, send)
            return
        await _not_found(send)


async def _redirect(send, location: str, status: int = 308) -> None:
    await send({"type": "http.response.start", "status": status,
               "headers": [(b"location", location.encode())]})
    await send({"type": "http.response.body", "body": b""})


async def _not_found(send) -> None:
    await send({"type": "http.response.start", "status": 404,
               "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"not found"})
