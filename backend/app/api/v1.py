"""A read-only API for things that are not a person in a browser.

A wall dashboard, a cron that posts the meme of the day, a script. Everything
here is a GET, there is no route that writes, and hidden memes do not exist as
far as it is concerned.

**The token is not an account.** A kitchen screen holds its credential forever
and is readable by whoever walks past it, so it must not be able to upload,
delete, edit, or reach a moderated picture. `API_TOKEN` unset means the
whole prefix answers **404** - not 401, which would confirm to a scanner that
there is a read-only API here worth guessing at, and not "anybody", which is
the failure mode every optional-auth feature has.

**Why an image gets a SIGNED URL instead of the token.** An `<img>` cannot send
an `Authorization` header - that is the same constraint that made this app's
session cookie load-bearing (0.7.0, when every picture in the app broke for
anybody not on localhost). A dashboard needs a URL it can put in `src`. Putting
the API token in a query string would solve it and would also write a key to
the whole archive into every access log and every referrer, permanently. So
`/api/v1/*` hands back a URL carrying an HMAC over **one meme id and one
expiry**: it is not a credential to anything else, it stops working on its own,
and a log full of them is a log full of nothing.

Signed with `SECRET_KEY`, which already signs the JWTs - so rotating that
invalidates outstanding image URLs along with outstanding sessions, which is
the behaviour anybody rotating it wants.
"""
import hashlib
import hmac
import time
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import media, storage, wan
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Meme

router = APIRouter()
log = get_logger("hmedia.v1")


# ---------------------------------------------------------------- the gate

def require_token(request: Request) -> None:
    """404 unless the caller carries the API token.

    404 and not 403 throughout: a 403 is an admission that the route exists.
    Constant-time comparison, because this is a secret checked on a route
    anybody can reach.
    """
    token = settings.API_TOKEN
    supplied = wan.bearer(request)
    if not (token and supplied and hmac.compare_digest(supplied, token)):
        raise HTTPException(status_code=404, detail="Not found")


# ------------------------------------------------------------ signed URLs

def _sign(meme_id: int, expires: int) -> str:
    msg = f"v1:{meme_id}:{expires}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), msg, hashlib.sha256).hexdigest()


def image_url(meme_id: int, ttl: Optional[int] = None) -> str:
    expires = int(time.time()) + int(ttl or settings.API_URL_TTL)
    return f"/api/v1/image/{meme_id}?exp={expires}&sig={_sign(meme_id, expires)}"


def _check_signature(meme_id: int, exp: int, sig: str) -> None:
    # Expiry FIRST, so an expired-but-valid signature is told apart from a
    # forged one in the logs. Both answer 404 to the caller.
    if exp < int(time.time()):
        raise HTTPException(status_code=404, detail="Not found")
    if not hmac.compare_digest(sig, _sign(meme_id, exp)):
        raise HTTPException(status_code=404, detail="Not found")


# ------------------------------------------------------------------ routes

def _json(meme: Meme, ttl: Optional[int] = None) -> dict:
    return {
        "id": meme.id,
        "url": image_url(meme.id, ttl),
        "ocr_text": meme.ocr_text,
        # So a dashboard can say where the words came from rather than
        # presenting tesseract's guess as a caption somebody wrote.
        "text_source": meme.text_source,
        # A dashboard has to know whether to draw a picture or play a clip.
        "is_video": media.is_video(meme),
        "mime_type": meme.mime_type,
        "width": meme.width,
        "height": meme.height,
        "uploaded_at": meme.uploaded_at.isoformat() if meme.uploaded_at else None,
        "file_created_at": (meme.file_created_at.isoformat()
                            if meme.file_created_at else None),
    }


def _visible():
    """Never a hidden meme. Not `visible_only(query, user)` - there is no user
    here, and the answer for a token is always the same one."""
    # Nor a companion (a Live Photo's motion, an edit's original; app/live.py).
    return select(Meme).where(Meme.is_hidden == False, Meme.companion_of.is_(None),  # noqa: E712
                              Meme.binned_at.is_(None))


@router.get("/random", dependencies=[Depends(require_token)])
async def v1_random(
    ttl: Optional[int] = Query(None, ge=60, le=604800),
    db: AsyncSession = Depends(get_db),
):
    """One meme, at random. The wall-dashboard route.

    `ttl` lets a caller ask for a URL that outlives its refresh interval; it is
    bounded at a week, because a dashboard that wants a URL good for a year
    wants the token, and the token is not what it is being given.
    """
    meme = (await db.execute(
        _visible().order_by(func.random()).limit(1)
    )).scalars().first()
    if meme is None:
        raise HTTPException(status_code=404, detail="No memes")
    return _json(meme, ttl)


@router.get("/search", dependencies=[Depends(require_token)])
async def v1_search(
    q: Optional[str] = Query(None, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    ttl: Optional[int] = Query(None, ge=60, le=604800),
    db: AsyncSession = Depends(get_db),
):
    """Newest first, or what matches.

    Substring matching over the meme text, deliberately, rather than the FTS
    index the web search uses: this route has no picture search behind it and
    no ranking to preserve, and an API whose results reorder because bm25
    changed its mind is harder to build a dashboard on than one that is simply
    newest-first.
    """
    query = _visible()
    if q and q.strip():
        query = query.where(Meme.ocr_text.ilike(f"%{q.strip()}%"))
    rows = (await db.execute(
        query.order_by(Meme.uploaded_at.desc(), Meme.id.desc()).limit(limit)
    )).scalars().unique().all()
    return {"memes": [_json(m, ttl) for m in rows], "count": len(rows)}


@router.get("/image/{meme_id}")
async def v1_image(
    meme_id: int,
    exp: int = Query(...),
    sig: str = Query(..., min_length=64, max_length=64),
    db: AsyncSession = Depends(get_db),
):
    """The picture, for a URL that was signed for it.

    **No token here on purpose** - this is the route an `<img>` fetches, and it
    cannot carry one. The signature is the credential. It still refuses a
    hidden meme: a picture moderated out of the archive after a URL was signed
    must stop being served, and the signature knows nothing about that.
    """
    if not settings.API_TOKEN:
        raise HTTPException(status_code=404, detail="Not found")
    _check_signature(meme_id, exp, sig)

    meme = (await db.execute(
        select(Meme).where(Meme.id == meme_id, Meme.is_hidden == False,  # noqa: E712
                           Meme.companion_of.is_(None), Meme.binned_at.is_(None))
    )).scalar_one_or_none()
    if meme is None:
        raise HTTPException(status_code=404, detail="Not found")

    path = storage.resolve(settings.UPLOAD_DIR, meme.filename, meme.content_hash)
    if not path:
        log.warning("v1_image_missing", extra={"meme_id": meme_id})
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type=meme.mime_type)
