from app import cpu_quota
cpu_quota.cap()   # before numpy loads anywhere (app/cpu_quota.py)

import asyncio
import json
import os
import time
import uuid
from functools import lru_cache
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from contextlib import asynccontextmanager
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.database import (engine, Base, async_session_factory, create_fts_table,
                          create_sync_log, drop_legacy, ensure_columns)
from app import favorites, mount, pluginvalues, profiles, runtime, sso, warm
from app.idempotency import IdempotencyMiddleware
from app.api import (auth, memes, search, ai, health, create,
                     places as places_api,
                     map as map_api, bulk, people as people_api,
                     portability_api, faces as faces_api, corrections as corrections_api)
from app.api.admin import ensure_system_user
from app.api.menu import router as menu_router
from app.api.hmc_backup import router as hmc_backup_router
from app.api.i18n import router as i18n_router
from app.api.v1 import router as v1_router
from app.api import routing
from app.api import photo_sync
from app.api import photo_corrections
from app.api.routing import router as routing_router
from app.api.views import router as views_router
from app.api.collections import router as collections_router
from app.api.carried import router as carried_router
from app.api.widgets import router as widgets_router
from app import benchmark, jobs, ocr_settings, purposes, reembed
from app.settings_schema import settings_list
from app.plugins import plugin_manager
from app.api.plugins import router as plugins_router
from app.api.settings import router as settings_router
from app.logging import setup_logging, get_logger, request_id_var
from app.rate_limiter import limiter

def _frontend_dir() -> str | None:
    """Where the static frontend lives, or None if it is not shipped.

    Two layouts, because there are two: `/frontend/public` in the image (the
    Dockerfile copies it there, beside /app) and `../frontend/public` in a
    checkout.
    """
    for candidate in ("/frontend/public",
                      os.path.join(os.path.dirname(__file__), "..", "frontend", "public")):
        if os.path.isdir(candidate):
            return candidate
    return None


FRONTEND_DIR = _frontend_dir()

logger = get_logger("hmedia.main")


class StaticCacheHeaders(BaseHTTPMiddleware):
    """Cache-Control for the static frontend.

    These rules used to live in nginx.conf, which is not in the path any more:
    `podman kube play` puts each Deployment in its own pod, so the nginx
    container could not resolve `hmedia-backend` and crash-looped 33 times
    before anyone looked. The app serves its own frontend - the house default -
    so the headers have to come from here or they do not exist.

    Each one is load-bearing:
      - `sw.js`  a cached service worker is a cached APP, permanently.
      - `manifest.json`  a cached manifest is a cached ICON URL, and iOS holds
        a home-screen icon by URL forever - the same bug one level up.
      - `app.js`/`main.css`  NOT content-hashed; the filenames never change
        between releases, so serving them long-lived means a returning visitor
        keeps running the previous build with no way to invalidate it.
      - `/icons/*.<hash>.png`  the hash IS the version, so these are immutable.
    """

    NO_CACHE = {"/sw.js", "/manifest.json", "/offline.html"}

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        path = request.url.path

        if path in self.NO_CACHE:
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        elif path.startswith("/icons/") and path.count(".") >= 2:
            # /icons/icon-192x192.<hash>.png - the hash moves, the bytes do not.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path.endswith((".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        return response


# Strict CSP, on every response (hkmit contract/spec.md §2 rule 1, blocks/
# governance.md "Strict CSP"):
# `script-src 'self'`, no `unsafe-inline`, no `unsafe-eval`, no wildcard,
# `object-src 'none'`. Set here, at the origin, not only at Traefik - a
# Cloudflare tunnel reaches the app without passing Traefik, so a header
# only the proxy adds is one the internet never gets (hmbi's main.py review,
# 2026-09-23, carried over verbatim: the same gap applies to every tunnelled
# app here).
#
# style-src carries 'unsafe-inline': the frontend sets `style.xxx =` from JS
# in a few places (progress bars, drag previews) and none of it takes
# unsanitised user input - CSP has no per-property allowlist for inline
# style the way it does for scripts, so this is the same trade-off hmbi's
# CSP already makes for Vue's bound `style` attributes.
#
# img-src carries `https:` and connect-src `data: blob:` for the meme editor
# (found by driving it in Chromium + WebKit, 2026-09-27; mount-check cannot
# see it): background search returns template and picture URLs from
# imgflip, memegen and a web search, shown as <img>, and a chosen
# background is turned back into a Blob with `fetch(data_url)`. A data: or
# blob: fetch never leaves the browser, and an image cannot run code; the
# viewer loaded those hosts' images before this CSP existed (6.00 sent none).
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https:; font-src 'self'; connect-src 'self' data: blob:; "
        "manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'")


class SecurityHeaders(BaseHTTPMiddleware):
    """CSP and the usual companions, on every response. NOT a replacement
    for `StaticCacheHeaders` above - this never touches `Cache-Control`."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", _CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("X-Request-ID", uuid.uuid4().hex[:12])
        request_id_var.set(req_id)
        
        start = time.monotonic()
        client_ip = request.client.host if request.client else "unknown"
        method = request.method
        path = request.url.path
        
        # Log request
        logger.info(
            "request_started",
            extra={"client_ip": client_ip, "method": method, "path": path,
                   "request_id": req_id},
        )
        
        response = None
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        except Exception as exc:
            status_code = 500
            logger.error(
                "request_error",
                extra={"client_ip": client_ip, "method": method, "path": path,
                       "status_code": status_code, "error": str(exc),
                       "request_id": req_id},
            )
            raise
        finally:
            duration_ms = round((time.monotonic() - start) * 1000, 1)
            # Don't log static file hits at INFO to reduce noise
            is_static = (
                path.startswith("/styles/")
                or path.startswith("/utils/")
                or path.endswith(".js")
                or path.endswith(".css")
                or path.endswith(".png")
                or path.endswith(".ico")
            )
            log_fn = logger.debug if is_static else logger.info
            log_fn(
                "request_completed",
                extra={"client_ip": client_ip, "method": method, "path": path,
                       "status_code": status_code, "duration_ms": duration_ms,
                       "request_id": req_id},
            )


async def _apply_telegram() -> None:
    """The bot follows the token stored under Plugins: `getMe` validates it, `apply_config` registers the
    webhook."""
    plugin = plugin_manager.get_plugin("telegram")
    if plugin is not None and hasattr(plugin, "follow_token"):
        await plugin.follow_token()


async def _first_copy() -> None:
    """The first copy from HMC is held: the people, the AI purposes and the bot. Each step on its own, so one failing leaves the rest running."""
    steps = (
        ("people", _sync_people),
        ("purposes", _apply_purposes),
        ("telegram", _apply_telegram),
    )
    for name, step in steps:
        try:
            await step()
        except Exception:
            logger.exception("first_copy_step_failed", extra={"step": name})


async def _changed(before: dict, after: dict) -> None:
    """HMC changed a value: what a save on the old admin page did at once."""
    try:
        await _sync_people()
        if any(before.get(k) != after.get(k) for k in purposes.KEYS):
            await _apply_purposes()
        switch = before.get(ocr_settings.KEY) != after.get(ocr_settings.KEY)
        reader = before.get("ai_ocr") != after.get("ai_ocr")
        if switch or reader:
            async with async_session_factory() as session:
                if switch:
                    await ocr_settings.switched(session, before.get(ocr_settings.KEY),
                                                after.get(ocr_settings.KEY))
                if reader and ocr_settings.model():
                    # Selecting a reader after backend none should make a waiting archive
                    # catch up as well.
                    await ocr_settings.queue_backfill(session)
                    await session.commit()
            jobs.wake()
    except Exception:
        logger.exception("settings_change_failed")


async def _sync_people() -> None:
    async with async_session_factory() as session:
        await auth.sync_people(session, runtime.people())


async def _apply_purposes() -> None:
    purposes.apply_embed()


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    logger.info("startup", extra={"version": settings.VERSION})

    # Uploads spool to disk, not to the memory-backed /tmp (HMC#259).
    from app import storage as _storage
    _storage.use_disk_for_temp(settings.UPLOAD_DIR)
    
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    
    # Columns added after the tables existed. BEFORE anything queries them -
    # create_all does not alter an existing table, so without this the first
    # request touching a new column raises "no such column" at run time rather
    # than here.
    async with async_session_factory() as session:
        await ensure_columns(session)

    # The RU/EN filter's tag for rows written before it existed (hmedia#132).
    from app import text_lang
    async with async_session_factory() as session:
        tagged = await text_lang.backfill(session)
        if tagged:
            logger.info("text_lang_backfilled", extra={"rows": tagged})

    # What 5.3.0 removed: categories, tags and the curated collection. BEFORE
    # the index is rebuilt - the triggers it deletes read tables it deletes.
    async with async_session_factory() as session:
        await drop_legacy(session)

    # Create FTS5 table for full-text search
    async with async_session_factory() as session:
        await create_fts_table(session)

    # The photos' revision log (contract §16, app/api/carried.py), its triggers and first rows.
    async with async_session_factory() as session:
        seeded = await create_sync_log(session)
        await session.commit()
        if seeded:
            logger.info("sync_log_seeded", extra={"rows": seeded})

    # The profile an hmeme-style deployment (no PROFILE in its environment) stored on the first-run
    # flow's page two (app/profiles.py `adopt_stored`), BEFORE anything reads the profile.
    async with async_session_factory() as session:
        await profiles.adopt_stored(session)

    # The account that owns what departed members uploaded.
    async with async_session_factory() as session:
        await ensure_system_user(session)

    # The AI purposes HMC holds (contract 1.6) are in memory only and arrive with the first copy
    # (`_first_copy` below), which brings the recognition registry in line with them and wakes the
    # re-embed: the model may have changed while the app was down.
    await reembed.start()
    # Faces (docs/architecture.md): a pass now, after each upload, and nightly.
    from app import facescan
    await facescan.start()

    # The words on new uploads, read after the upload answered (app/readlater.py).
    from app import readlater
    await readlater.start()

    # Live Photos stored as two items before they could pair (app/live.py).
    from app import live
    async with async_session_factory() as session:
        paired = await live.backfill(session)
        if paired:
            logger.info("live_backfilled", extra={"pairs": paired})

    # The background worker: one job at a time, and it repairs any row the
    # last process abandoned mid-flight (app/jobs.py).
    await jobs.start()

    # Once a day: what the Telegram channel reacted to becomes a favourite
    # here. Separate from the job worker on purpose - that runs one queued job
    # at a time and a periodic pass would sit in front of an import for hours
    # (app/favorites.py explains why it is a reconciliation and not a hook).
    await favorites.start()

    # The sync board's bin: what sat there 30 days is removed for good (app/api/photo_sync.py).
    await photo_sync.start()

    # Thumbnails made before somebody scrolls rather than while they do. The
    # on-the-fly path in `/thumbnail` stays exactly as it is: this is
    # housekeeping, so if the task never ran the app would be slower and not
    # broken (app/warm.py).
    await warm.start()

    # When and where each item was captured, for what was stored without it,
    # once per backfill version (app/capture.py). After a delay and off the
    # startup path: it must never hold up the health check.
    from app import capture
    await capture.start()

    # The nightly duplicate check (app/dedupe.py): counts, and merges only when chosen.
    from app import dedupe
    await dedupe.start()

    # The plugin values (the bot's token, the Imgflip login) BEFORE the plugins load: the bot starts from
    # the stored token without waiting for HMC.
    async with async_session_factory() as session:
        await pluginvalues.load(session)

    plugin_manager.load_plugins()
    # Routes must be registered AFTER load_plugins() - registering at import time
    # (as this used to) always ran against an empty plugin dict.
    plugin_manager.register_routes(app)
    plugin_manager.start_all()

    # Settings and people come from HMC (app/runtime.py): the hooks first, then the pull, which
    # returns at once and keeps a long poll open. The hooks run on its thread, so each hands its
    # work to this loop. Last, so the plugins the first copy configures (the Telegram bot) exist.
    loop = asyncio.get_running_loop()
    runtime.on_first(lambda: asyncio.run_coroutine_threadsafe(_first_copy(), loop))
    runtime.on_change(lambda before, after: asyncio.run_coroutine_threadsafe(_changed(before, after), loop))
    runtime.start()

    logger.info("ready", extra={"port": settings.PORT})
    yield
    
    logger.info("shutdown")
    await favorites.stop()
    await photo_sync.stop()
    await warm.stop()
    from app import capture
    await capture.stop()
    from app import dedupe
    await dedupe.stop()
    await reembed.stop()
    from app import readlater
    await readlater.stop()
    from app import facescan
    await facescan.stop()
    await jobs.stop()
    plugin_manager.unload_all()


app = FastAPI(
    title="HMedia",
    description="A private media archive: store it, read the words in it, find it again",
    version=settings.VERSION,
    lifespan=lifespan,
)

# Rate limiter
app.state.limiter = limiter


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    """Every refusal carries `error` beside `detail`.

    Contract §5 says a non-2xx body is `{"error": "<text>"}` and the native
    SDKs read `error` only, so FastAPI's bare `{"detail": ...}` reached the
    phone as "HTTP 409" instead of Describe's sentence (hmedia#197, from
    hmobile 0.46.0). `detail` stays: the web front end reads it.
    """
    resp = await http_exception_handler(request, exc)
    if resp.status_code in (204, 304):  # no body to carry it
        return resp
    text = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail, "error": text},
                        headers=getattr(exc, "headers", None))


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    """A 429 in the app's own shape, and in words.

    slowapi's stock handler answers `{"error": "Rate limit exceeded: 5 per 1
    minute"}` - a different key from every other error this API returns, so a
    client that reads `detail` (which is what ours does, and what FastAPI's own
    errors use) falls through to rendering the bare status. Somebody who
    changed their passphrase twice in a minute was told **"HTTP 429"**, which is
    the same non-answer as the `[object Object]` this app already fixed once.

    `Retry-After` as well as the sentence: it costs nothing and it is the only
    part a client can act on automatically.
    """
    logger.info("rate_limited", extra={
        "path": request.url.path, "limit": str(exc.detail),
    })
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many attempts. Wait a minute and try again.",
                 "error": "Too many attempts. Wait a minute and try again.",
                 "limit": str(exc.detail)},
        headers={"Retry-After": "60"},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """A 422 that names the field and does NOT echo what was submitted.

    FastAPI's default body puts the rejected value in `input` and the raw
    exception in `ctx`. For `POST /api/admin/users/` and `/api/auth/register`
    that value is the PLAINTEXT PASSWORD - so the passphrase the operator just
    chose came back over the wire, into the browser, and into whatever the
    front end decided to render. Nothing here needs the submitted value to
    explain what is wrong with it.

    The message is also flattened into a sentence per field. `detail` as a
    LIST of objects is the other half of the reported "cannot create a new
    user": every client that does `new Error(body.detail)` renders
    `[object Object]`, so the passphrase rule - 12 characters, three words -
    was never once shown to the person it was refusing.
    """
    problems = []
    for err in exc.errors():
        # loc is ("body", "password"); the field is the last named part.
        parts = [p for p in err.get("loc", ()) if isinstance(p, str) and p != "body"]
        field = parts[-1] if parts else ""
        # pydantic prefixes a custom validator's message with "Value error, ".
        msg = str(err.get("msg", "Invalid value")).removeprefix("Value error, ")
        problems.append({"field": field, "message": msg})

    detail = "; ".join(
        f"{p['field']}: {p['message']}" if p["field"] else p["message"]
        for p in problems
    )
    logger.info("request_validation_failed", extra={
        "path": request.url.path,
        # The FIELD names, never the values.
        "fields": [p["field"] for p in problems],
    })
    return JSONResponse(status_code=422, content={"detail": detail, "error": detail,
                                                      "problems": problems})

# Request logging middleware (must be first)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(StaticCacheHeaders)
app.add_middleware(SecurityHeaders)
# A retried action answers its first answer (contract §16, app/idempotency.py).
app.add_middleware(IdempotencyMiddleware)

# CORS. The app serves its own frontend from the same origin, and the nginx
# frontend proxies /api/ under its own origin too, so cross-origin requests are
# not part of normal operation.
#
# This was allow_origins=["*"] together with allow_credentials=True, which the
# CORS spec forbids and browsers refuse - the wildcard is not sent back when
# credentials are allowed, so the permissive policy did not actually work. And
# it now matters more: authentication can travel in a cookie.
_cors_credentials = settings.CORS_ORIGINS != ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=_cors_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(auth.router, prefix="/api/auth", tags=["authentication"])
# PLACES. Answered from a file in the image, so nothing leaves the machine
# about where somebody lives or where they saw a painting. 404 where the
# profile has no place field.
app.include_router(places_api.router, prefix="/api/places", tags=["places"])
app.include_router(memes.router, prefix="/api/memes", tags=["memes"])
app.include_router(search.router, prefix="/api/search", tags=["search"])
app.include_router(ai.router, prefix="/api/ai", tags=["ai"])
app.include_router(plugins_router, prefix="/api/plugins", tags=["plugins"])
app.include_router(create.router, prefix="/api/create", tags=["create"])
# MOUNTED ALWAYS, GATED PER REQUEST - and the reason is testability, not
# taste.
#
# A router can be chosen per profile at IMPORT time, and `collections` was
# until 5.3.0 - which works only where every profile declares the module.
# These three do not: `map` and `bulk` belong to paintings, `people` to
# photos. A router chosen at IMPORT time cannot be
# exercised by a suite that sets the profile with a fixture, because the app
# object is already built - so phase 5 shipped `map` and `bulk` with no
# route-level test at all, only tests of their absence and their helpers. That
# was found the moment phase 6 tried to write one and got 405 from the static
# mount.
#
# Each route calls its own `_guard()` and answers **404** where the profile
# lacks the module, so from outside nothing changed: absent, never
# present-and-refusing, and never a 403 - an authentication-shaped refusal
# confirms there is something here worth coming back for.
#
# `map` enforces a second condition of its own: a profile with the module but
# no `place` field is a screen that can never have a pin on it.
app.include_router(map_api.router, prefix="/api/map", tags=["map"])
app.include_router(bulk.router, prefix="/api/bulk", tags=["bulk"])
# Phase 6. `people` is naming who is in a photo; `faces` is finding them
# automatically and the People menu that corrects it (docs/architecture.md).
app.include_router(people_api.router, prefix="/api/people", tags=["people"])
app.include_router(faces_api.router, prefix="/api/faces", tags=["faces"])
app.include_router(corrections_api.router, prefix="/api/corrections", tags=["corrections"])
app.include_router(settings_router, prefix="/api/settings", tags=["settings"])
# The app's menu (contract 2.0, app/api/menu.py): what the Administration page was, drawn by HMC
# (HMC#557). There is no `/api/admin/memes|import|jobs|reports|users|profile` any more.
app.include_router(menu_router, prefix="/api/menu", tags=["hmc"])
# Export and import: back up -> export -> redeploy -> import -> carry on, the
# Home Assistant shape. HMC's token only (HMC#557), and one of them replaces the
# whole deployment.
#
# UNDER `/api/admin/backup`, AND IT HAD TO MOVE. At `/api/admin` its
# `POST /import` collided with the ZIP ARCHIVE importer in admin.py, which is
# registered above and therefore won every request - so from 4.4.0 until this
# was found the backup-import panel posted a `.tar.gz` to a route belonging to
# another feature and got back "Upload a .zip archive". FastAPI resolves a
# duplicate path by registration order and says nothing at all, in the logs or
# at startup.
#
# The whole of it was invisible to the suite, because the portability tests
# exercise `app/portability.py` rather than the route: the module was correct,
# the panel was correct, and the wiring between them did not exist. It took the
# round-trip drill the issue asked for (#69) to find it. There is now a test
# that walks every mounted route and fails on a duplicate path, because a
# namespace is a convention and a check is not.
app.include_router(portability_api.router, prefix="/api/admin/backup",
                   tags=["admin"])
# admin.backup (app/api/hmc_backup.py), admin.reset and admin.benchmark. HMC reads the settings
# from the document (`settings`) and the app pulls their values (contract 2.0).
app.include_router(hmc_backup_router, prefix="/api/admin", tags=["hmc"])
app.include_router(i18n_router, prefix="/api/i18n", tags=["i18n"])
app.include_router(health.router, prefix="/api", tags=["health"])
# The read-only API. Registered LAST and under its own prefix so it cannot
# shadow a route above it, and every route in it is 404 unless API_TOKEN
# is set - see app/api/v1.py.
app.include_router(v1_router, prefix="/api/v1", tags=["read-only api"])
# Contract 1.8 routing (hmkit contract/spec.md §11): HMC's ingest, resolve,
# search, events and, on a photos deployment, classify. app/api/routing.py.
app.include_router(routing_router, prefix="/api/hm", tags=["hmc"])
# Contract 1.13 views (spec §13): how a native client draws this deployment's
# items, built from the profile. app/api/views.py.
app.include_router(views_router, prefix="/api/hm", tags=["hmc"])
app.include_router(collections_router, prefix="/api/hm", tags=["hmc"])
app.include_router(carried_router, prefix="/api/hm", tags=["hmc"])
app.include_router(widgets_router, prefix="/api/hm", tags=["hmc"])
app.include_router(photo_sync.router, prefix="/api/hm", tags=["hmc"])
app.include_router(photo_corrections.router, prefix="/api/hm", tags=["hmc"])


@app.get("/.well-known/hm-app.json", include_in_schema=False)
async def hm_app_contract():
    """hm-app contract 1.8 (hmkit contract/spec.md §1 & §7).
    Unauthenticated - HMC (and
    `contract-check`) must read this before anyone can sign in. Every URL
    relative to `base_path`, per §1: the same image answers at `/` standalone
    and at `/<id>/` mounted, so an absolute path would be wrong in one of the
    two by construction.

    `icon` is this profile's 192px icon, read from `icons/sets.json` on each
    request, so the content hash in its name is always the current one. It
    was omitted until 6.01.2 on the reasoning that a hashed file has "no
    fixed path to name"; the contract is served live, so it needs none, and
    without the field HMC's app list showed hmfoto with no icon at all.
    Relative to `base_path` like every URL here, so the leading "/" goes.
    """
    icon = _icon_rel("__ICON_192__")
    plugin = plugin_manager.get_plugin("telegram")
    # Declared whenever the plugin is loaded, not when it holds a token: "configured" is a fact
    # the document must not depend on (the bot would vanish from HMC's list until a token is stored).
    bots = [{"id": "telegram", "settings": []}] if plugin is not None else []
    return JSONResponse({
        # 1.10: `observability` (spec.md §12), what HMC's dashboard draws (HMC#62).
        # 1.13: `views` (spec.md §13, app/api/views.py), for a native client.
        # 1.14: views' random order and month histogram (hmkit#229).
        # 1.15: the web's layouts only, and how the gallery tiles (hmkit#241).
        # 1.32: all-item classify pages and portable scoring basis (refs hmc#336).
        # 1.35: the `location` setting `home` (ref hm/location), drawn on the map (app/home.py).
        # 1.41: `list.near`, which asked items are the same shot (api/views.py `_near`).
        # 1.43: `list.preview`, the picture at 1280 px.
        # 1.44: `who`, a many ref to `person` that filters (faces, docs/architecture.md).
        # 1.46: `list.order`, newest first by `taken`, order=oldest (api/views.py).
        # 1.65: `settings` (spec.md §4 App state, app/settings_schema.py), pulled by the app from
        # HMC; `managed_by` is "hmc".
        # 1.66: `photo_sync` (spec.md §17, app/api/photo_sync.py) on the photos profile.
        # 1.70: `photo_sync.corrections` (§17 Corrections, app/api/photo_corrections.py).
        # 1.71: `menu` (§4 Menu, app/api/menu.py): the Administration page as nodes HMC draws.
        # 2.0: HMC speaks one contract major; `admin.schema|config|users` and `app/import` are gone.
        # 2.2: menu nodes carry `place` (status, observability, plugins; none = App specifics).
        # 2.20: `ai.gateway` (spec.md §10): text and picture-description calls go through HMC's
        # POST /_hmc/ai/run (app/aiassist.py); the app holds no provider key.
        # 2.22: `widgets` and `wallpaper` (spec.md §11, app/api/widgets.py) for HMC's widget feed.
        # 2.25: `sync.offline`, the photos' thumbnails and originals as storage classes
        # (spec.md §16, app/api/carried.py).
        "contract": "2.29",
        "app": mount.APP_ID,
        "name": _app_name(),
        "version": settings.VERSION,
        "base_path": mount.BASE or "/",
        **({"icon": icon} if icon else {}),
        "health": "api/health",
        "managed_by": sso.MANAGED_BY,
        "anonymous": False,
        "sso": {"accepts": "hm-access/1"},
        "settings": settings_list(),
        "admin": {
            "backup": "api/admin/hmc/backup",
            "reset": "api/admin/hmc/reset",
            "benchmark": "api/admin/hmc/benchmark",
        },
        # Container paths (contract 1.3, spec.md §8). The working directory is
        # /app, so ./data is /app/data. plugin-config is a further hm.deploy
        # volume, durable without a key here.
        "storage": {"data": "/app/data", "snapshots": "/app/data/backups"},
        "bots": bots,
        # The jobs this app uses a model for (contract 1.6, spec.md §10). HMC's
        # Models section reads it without an admin token; each has a `purpose`
        # setting in `settings`, one to one (contract-check verifies it).
        # `vision.describe` is the picture description button (7.12.0): see app/purposes.py.
        # ai.benchmark (contract 1.50): the in-process purposes HMC asks this app to time.
        "ai": {"purposes": [v["purpose"] for v in purposes.PURPOSES.values()],
               "gateway": True,
               "benchmark": list(benchmark.TIMED)},
        **routing.declaration(),
        **photo_sync.declaration(),
        "observability": {"metrics": "api/metrics", "series": OBS_SERIES},
        "views": "api/hm/views",
        "menu": "api/menu",
        "widgets": "api/hm/widgets",
        "wallpaper": "api/hm/wallpaper",
    })


# Contract 1.10 §12: the families worth a panel; the meaning is the panel's
# title, in the product's words, since one list serves every deployment.
OBS_SERIES = [{"name": n, "meaning": m} for n, m in (
    ("hm_media_item_count", "Items stored"),
    ("hm_media_users_count", "Accounts"),
    ("hm_media_added_total", "Items added"),
    ("hm_media_edited_total", "Items edited"),
    ("hm_media_deleted_total", "Items removed"),
)]


# Serve frontend static files (must be last).
#
# Guarded, because StaticFiles raises at CONSTRUCTION when the directory is
# missing - so a missing frontend did not degrade the API, it took the whole
# process down before it could bind a port. The image shipped in that state and
# could never start; nothing noticed, because every test drives the ASGI app
# in-process where the checkout's frontend/ is present.
#
# A warning, not silence: an API-only deployment is a legitimate thing to run
# deliberately and an unpleasant surprise to discover by accident.
# THE DEPLOYMENT'S NAME, SUBSTITUTED AT SERVE TIME.
#
# The product is hmedia; what a person sees is this deployment's own name -
# HMeme here, HMfood on a recipes one. Most of it could be set by script after
# load, but not all: iOS reads `apple-mobile-web-app-title` and the manifest
# WHEN THE APP IS ADDED TO THE HOME SCREEN and never updates them, so a name
# applied by JavaScript arrives too late for the one place it is permanent.
#
# Three files, and they are small: read on each request rather than cached,
# because the alternative is a stale name that survives a restart and there is
# nothing here worth optimising.
#
# `app.js` and `sw.js` are in here for the ICONS, not the name. One image is
# deployed four times and each deployment has its own face - hmart is not
# hmeme with a different title, and a person has both on one home screen and
# tells them apart by the picture. The URLs are per profile and content
# hashed, so they cannot be a constant in the file.
# `base.js` and `utils/api.js` carry the `__HMEDIA_BASE__`/`__HMEDIA_APP__`
# placeholders too (): every
# root-relative URL the frontend emits, and every browser-storage key, goes
# through them, so they need the same per-request substitution as the five
# files above rather than being served byte-for-byte off disk.
_NAMED_FILES = {"/": "index.html", "/index.html": "index.html",
                "/offline.html": "offline.html", "/manifest.json": "manifest.json",
                "/app.js": "app.js", "/sw.js": "sw.js", "/base.js": "base.js",
                "/utils/api.js": os.path.join("utils", "api.js")}

_MEDIA = {".json": "application/manifest+json", ".js": "application/javascript",
          ".html": "text/html"}


def _app_name() -> str:
    return profiles.app_name()


def _icon_rel(key: str) -> str | None:
    """One icon from `icons/sets.json`, relative to `base_path` (contract §1)."""
    got = _icon_sets()
    return got[key].lstrip("/") if key in got else None


def _icon_sets() -> dict:
    """This profile's raw icon set, un-prefixed; memes as the fallback."""
    path = os.path.join(FRONTEND_DIR or "", "icons", "sets.json")
    try:
        with open(path, encoding="utf-8") as fh:
            sets = json.load(fh)
    except (OSError, ValueError):
        return {}
    profile = profiles.get(settings.PROFILE).key
    return sets.get(profile) or sets.get("memes") or {}


@lru_cache(maxsize=1)
def _icon_urls() -> dict:
    """This deployment's icon URLs, from `icons/sets.json`.

    FALLS BACK TO THE MEMES SET rather than leaving a placeholder in the
    output. An unsubstituted `__ICON_192__` in `sw.js` is not a cosmetic fault:
    it goes into the precache list, `cache.addAll` rejects on the 404, and the
    whole offline shell fails to install - the app stops working with no
    signal, from a missing icon.
    """
    path = os.path.join(FRONTEND_DIR or "", "icons", "sets.json")
    try:
        with open(path, encoding="utf-8") as fh:
            sets = json.load(fh)
    except (OSError, ValueError):
        logger.warning("icon_sets_missing", extra={"detail": path})
        return {}
    profile = profiles.get(settings.PROFILE).key
    got = sets.get(profile) or sets.get("memes") or {}
    if profile not in sets:
        logger.warning("icon_set_fallback", extra={"profile": profile})
    # BASE-PREFIXED HERE, ONCE, so every consumer of `_icon_urls()` -
    # `_substituted()` filling `__ICON_192__` into index.html/manifest.json/
    # sw.js - gets a URL that already resolves correctly under `mount.BASE`,
    # without each of them having to remember to ().
    return {k: mount.url(v) for k, v in got.items()}



@lru_cache(maxsize=8)
def _substituted(name: str) -> str:
    """One served file with its deployment placeholders filled in.

    CACHED, unlike the first version which read from disk on every request.
    That was fine for three small files and is not for `app.js`, which is
    ~200 KB and is fetched on every cold load. The profile is fixed at
    startup (the environment's PROFILE decides it since 7.00.0, so nothing clears this).
    """
    with open(os.path.join(FRONTEND_DIR, name), encoding="utf-8") as fh:
        body = fh.read()
    body = (body.replace("__APP_NAME__", _app_name())
                .replace("__PRODUCT_NAME__", profiles.get(settings.PROFILE).app_name)
                .replace("__APP_TAGLINE__", profiles.get(settings.PROFILE).tagline)
                .replace("__VERSION__", f"v{settings.VERSION}")
                # Mount + namespacing (hkmit contract/spec.md §1 & §2,
                #): `BASE` is
                # "" standalone, so every substitution collapses to today's
                # path exactly - "standalone behaviour must not change" is
                # this line, not a second code path.
                .replace("__HMEDIA_BASE__", mount.BASE)
                .replace("__HMEDIA_APP__", mount.APP_ID))
    for placeholder, url in _icon_urls().items():
        body = body.replace(placeholder, url)
    return body

if FRONTEND_DIR:
    from fastapi.responses import Response as _Response

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    @app.get("/offline.html", include_in_schema=False)
    @app.get("/manifest.json", include_in_schema=False)
    @app.get("/app.js", include_in_schema=False)
    @app.get("/sw.js", include_in_schema=False)
    @app.get("/base.js", include_in_schema=False)
    @app.get("/utils/api.js", include_in_schema=False)
    async def _named_file(request: Request):
        name = _NAMED_FILES.get(request.url.path)
        if name is None:
            raise HTTPException(status_code=404)
        try:
            body = _substituted(name)
        except OSError:
            raise HTTPException(status_code=404)
        ext = os.path.splitext(name)[1]
        # The manifest must not be cached, or a cached manifest is a cached
        # NAME and a cached icon URL - the trap hmtrip hit one level up.
        # `StaticCacheHeaders` sets the rest by path, so this is the floor.
        return _Response(body, media_type=_MEDIA.get(ext, "text/plain"),
                         headers={"Cache-Control": "no-cache"})

    # Everything else, unchanged. Mounted AFTER the routes above, or the mount
    # would answer for `/` first and the substitution would never run.
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
else:
    logger.warning("frontend_missing", extra={
        "detail": "no static frontend found; serving the API only"})


# THE MOUNT (hkmit contract/spec.md §2). MUST be the last thing done to `app`: it wraps the whole
# ASGI application built above, stripping `HMEDIA_BASE_PATH` before every
# route sees a request. A no-op with the default `HMEDIA_BASE_PATH=/`, so
# every deployment that never sets it is unaffected byte-for-byte -
# `MountMiddleware.__getattr__` forwards anything else (`dependency_
# overrides`, `include_router`, ...) straight to the FastAPI object it
# wraps, which is what lets `tests/conftest.py` keep doing
# `app.dependency_overrides[get_db] = ...` against the name `main.app` even
# though that name is no longer a bare `FastAPI` instance.
app = mount.MountMiddleware(app)


if __name__ == "__main__":
    import uvicorn
    ssl_certfile = settings.SSL_CERTFILE
    ssl_keyfile = settings.SSL_KEYFILE
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=settings.PORT,
        reload=settings.DEBUG,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
    )
