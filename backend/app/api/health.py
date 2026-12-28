import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app import grouping, ocr_settings, profiles, media, recognition, theme
from app.database import get_db
from app.config import settings
from app.logging import get_logger
from app import metrics, wan

router = APIRouter()
log = get_logger("hmedia.health")


async def _db_ok(db: AsyncSession) -> tuple[bool, str]:
    try:
        await db.execute(text("SELECT 1"))
        return True, "healthy"
    except Exception as e:
        log.warning("db_unreachable", extra={"error": str(e)})
        return False, "unhealthy"


@router.get("/health")
async def health_check(response: Response, db: AsyncSession = Depends(get_db)):
    """Liveness. Returns 503 when the database is unreachable.

    This used to return `{"status": "healthy"}` with HTTP 200 unconditionally -
    the DB error was reported in a sibling field the probe never reads - so the
    liveness probe could not fail no matter what was wrong.
    """
    ok, db_status = await _db_ok(db)
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "healthy" if ok else "unhealthy",
        "version": settings.VERSION,
        "recognition": recognition.status()["available"],
        # Whether a video can be ingested at all. Reported for the same reason
        # as `recognition`: both are optional capabilities that degrade
        # silently, and "video uploads are being refused" is a question the
        # health route should be able to answer without reading the logs.
        "video": media.available(),
        "database": db_status,
    }


@router.get("/ready")
async def readiness_check(response: Response, db: AsyncSession = Depends(get_db)):
    """Readiness. Returns 503 when not ready, so the probe's HTTP status agrees
    with the body - it previously returned 200 alongside `"status": "not ready"`."""
    ok, _ = await _db_ok(db)
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not ready"}
    return {"status": "ready"}


@router.get("/version")
async def version():
    """Unauthenticated, so the running build can be identified even when
    signing in is what is broken (HMC's login, since 7.00.0), and the shell
    can be drawn before anybody has credentials: the deployment's profile,
    modules, skin and upload ceilings are here for that reason.
    """
    # HMC's copy, in memory (app/grouping.py): nothing to read that can fail.
    grouping_default = grouping.get()

    return {"version": settings.VERSION,
            # THE UPLOAD CEILINGS, here rather than in `/api/settings/`
            # because this is the call the client already makes at startup and
            # a second round trip for two integers is a round trip nobody
            # needed. Both are per deployment: a photos archive takes a
            # 48 MP JPEG that a memes one is right to refuse.
            "max_file_size": profiles.max_file_size(settings.PROFILE),
            "max_files_per_batch": settings.MAX_FILES_PER_BATCH,
            # WHAT THIS DEPLOYMENT IS FOR. Unauthenticated with the version and
            # for the same reason: the sign-in screen is drawn before anybody
            # has credentials, and what an archive holds decides how that
            # screen reads. It is also the one fact a support message needs
            # after the version, and the only place a stranger's deployment can
            # be identified from outside.
            "profile": profiles.get(settings.PROFILE).key,
            # Said out loud rather than silently corrected: an unknown key
            # falls back to the default so a typo cannot take the app off the
            # air, and this is how anybody finds out that it did.
            "profile_known": profiles.is_known(settings.PROFILE),
            # WHAT THIS DEPLOYMENT OFFERS, so the client can draw the nav from
            # the deployment rather than from an assumption. Unauthenticated
            # with the rest for the same reason: the shell is built before
            # anybody signs in, and a capability the client can only learn
            # afterwards is one the first paint cannot use.
            "modules": list(profiles.get(settings.PROFILE).modules),
            # THE LOOK, chosen by the profile rather than by a person. A
            # family should be able to tell at a glance which archive they are
            # in, and that is a property of the deployment - not a preference,
            # which is what the theme and the text size already are.
            "skin": profiles.get(settings.PROFILE).skin,
            # HOW MUCH CHROME THE TIMELINE CARRIES ("full" | "compact"),
            # for the same reason as the skin: the first paint draws the bar.
            "timeline_bar": profiles.get(settings.PROFILE).timeline_bar,
            # THE LABELS (6.44.0, app/labels.py), in toolbar order: one
            # button each beside the heart. Empty draws none.
            "labels": list(profiles.labels()),
            # THE HOUSEHOLD PALETTE, when HMC sets one (`hm/theme`): null means
            # each device keeps its own choice. Unauthenticated with the skin,
            # because the sign-in screen is painted in it too.
            "theme": theme.governed(),
            # WHAT TO CALL IT ON SCREEN. The product is hmedia; this is the
            # deployment's own name, and the client has no business guessing
            # it from a constant.
            "app_name": profiles.app_name(),
            # THE PROFILE'S FIELDS, so the client draws them from the
            # deployment rather than carrying a copy of the registry. Sent
            # even when empty (the memes profile) so a client has one code
            # path rather than two.
            "fields": [{"key": f.key, "label_key": f.label_key, "kind": f.kind,
                        "placeholder_key": f.placeholder_key}
                       for f in profiles.get(settings.PROFILE).fields],
            # HOW THE TIMELINE OPENS - flat, by day or by month. The
            # deployment's default and not the reader's choice, which lives in
            # their own browser; here so the FIRST paint can use it, because a
            # client that learns this after signing in draws the timeline
            # twice. Failing to read it is not a reason to refuse the whole
            # document: the default is what every deployment did before this
            # existed.
            "grouping": grouping_default,
            # WHETHER THE WORDS ON A PICTURE ARE READ HERE, so the client knows
            # whether to draw the box that holds them. Since 4.8.0 the
            # description is a field of its own on every profile and the OCR
            # box is drawn only where there is an OCR to correct: a
            # photos archive showing an empty "text on it" box is asking
            # a question about pictures that have no words.
            "runs_ocr": ocr_settings.enabled()}


@router.get("/ping")
async def ping(bytes: int = 0):
    """The connection light's probe (hmkit design/webapp.md §6).

    Unauthenticated and content-free: it exists to answer "is it me or the
    wifi", which is a question the app must be able to ask BEFORE and AFTER a
    session, and a probe that 401s during a lapsed session reports a dead link.

    `bytes` asks for a throughput sample. **Capped**, because an uncapped size
    parameter on an unauthenticated route is a bandwidth amplifier: one request
    with bytes=10000000000 is an outbound flood somebody else pays for. The
    module asks for 64 KB.

    The service worker bypasses this route explicitly - with the worker in the
    path a blocked probe is answered from cache and the light reports a perfect
    link with the cable out, which is the one moment it exists for.
    """
    padding = "." * min(max(bytes, 0), 65536)
    return Response(
        content=padding,
        media_type="text/plain",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/metrics")
async def prometheus_metrics(request: Request, db: AsyncSession = Depends(get_db)):
    """PRQ-1.3. Unauthenticated, like /version - but not from the internet.

    Prometheus does not sign in, and a metric readable only while authenticated
    is one you cannot see when authentication is what is broken. It exposes
    four counts and no content.

    **Private callers only, since 1.3.0.** A deployment may be published through a
    Cloudflare Tunnel, and WAN traffic reaches the app on localhost without
    traversing Traefik - so "it is LAN-only" stopped being true of anything the
    app did not check itself. `app/wan.py` carries the gate and the reason it
    reads every address rather than the leftmost `X-Forwarded-For`.
    `METRICS_TOKEN` lets a deliberate remote scraper in; unset means
    **nobody**, never anybody.

    **404 rather than 401** when refused, for the same reason as below: an
    authentication prompt confirms there is a metrics endpoint here worth
    coming back for.

    Disabled returns **404, not an empty 200**: an empty body is
    indistinguishable from a broken exporter, and a scrape target that answers
    200 with nothing is the kind of thing that goes unnoticed for months.
    """
    if not settings.METRICS_ENABLED:
        raise HTTPException(status_code=404, detail="Metrics are disabled")

    if not wan.is_local(request):
        token = settings.METRICS_TOKEN
        supplied = wan.bearer(request)
        # Constant time: a secret compared on a public endpoint.
        if not (token and supplied and hmac.compare_digest(supplied, token)):
            raise HTTPException(status_code=404, detail="Not found")

    body = await metrics.render(db)
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
