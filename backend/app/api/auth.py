"""Identity: HMC's `hm-access/1` token, the level in its `apps` claim, one `users` row per person.

hmedia#281 (contract 2.0, hmkit contract/spec.md §3 and §4 App state): who may open hmedia, and at
which level, is HMC's. The token comes as `Authorization: Bearer` or the `hm_access` cookie, the
header first, is verified locally (app/sso.py) and its `apps` claim names the level, `user` or
`admin` (`hmstate.level`) for THIS deployment (`mount.APP_ID`: deployments share the image,
not the entry), read on every request. A valid token without an entry is a 403, no token a 401.
hmedia keeps no credential: until 7.00.0 it also signed its own JWTs, held passphrases, passkeys, a
sign-in throttle, a first-run flow, a guest reader and a governed mode, none of which has a use
when HMC signs people in.

What stays is a `users` row per person, because every upload, collection and face is keyed by
`users.id`: found by `hmc_sub`, else an unlinked row whose username is the handle is linked once
(governed mode named accounts by handle, and the older local accounts used the same names), else
created. `role` is rewritten from the level whenever the two differ, so the copy never decides
anything. `email` is NOT NULL and UNIQUE and the person's real address is not needed here, so a row
`for_person` creates carries the sentinel `<handle>@hmc.invalid` (the shape governed mode used).

HMC's own token (`sub: "hmc"`) is nobody here: it is the governor's, accepted only on the routes
that name it (`api/hmc_backup.py`, `api/routing.py`: `governor_claims`).
"""
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import hmstate, mount, profiles, sso, storage
from app.database import get_db
from app.config import settings
from app.models import User
from app.logging import get_logger

router = APIRouter()
log = get_logger("hmedia.auth")

ADMIN = "admin"
USER = "user"
NO_ACCESS = "HMC has not given you access to this archive"
SENTINEL_DOMAIN = "hmc.invalid"

_USERNAME_STRIP = re.compile(r"[^a-z0-9._-]")

# HMC's access cookie (hmkit contract/spec.md §3). HMC sets it Path=/ on the one origin, so every
# mounted app receives it; this app only READS it. It is also the only credential an <img> can
# send, which is why the picture routes authenticate like every other route.
HMC_ACCESS_COOKIE = "hm_access"


class UserResponse(BaseModel):
    id: int
    username: str
    email: str
    is_active: bool
    role: str
    display_name: Optional[str] = None
    # HMC is the only way in: the page labels the account "Managed by HMC".
    governed: bool = True
    managed: bool = True

    class Config:
        from_attributes = True


def _sentinel_email(handle: str) -> str:
    return f"{handle}@{SENTINEL_DOMAIN}"


async def by_hmc_sub(db: AsyncSession, sub: str) -> Optional[User]:
    return (await db.execute(select(User).where(User.hmc_sub == sub))).scalar_one_or_none()


async def _free_username(db: AsyncSession, base: str) -> str:
    """A username no row has, case-insensitively, made from `base` (<= 50 chars, the column)."""
    base = _USERNAME_STRIP.sub("", (base or "").lower()).lstrip("._-")[:32] or "person"
    name, n = base, 1
    while (await db.execute(select(User.id).where(func.lower(User.username) == name.lower()))).first():
        n += 1
        suffix = str(n)
        name = base[:32 - len(suffix)] + suffix
    return name


async def for_person(db: AsyncSession, sub: str, level: str,
                     display: Optional[str] = None, email: Optional[str] = None) -> User:
    """The row behind HMC person `sub` at `level`: found by `hmc_sub`, else an unlinked non-system
    row whose username is the handle is linked once, else a new row. Role follows HMC, and so does
    the display name when given. The email column is the sentinel for a new row and is left alone
    afterwards (an address HMC lists is never needed here and the column is unique)."""
    row = await by_hmc_sub(db, sub)
    if row is None:
        row = (await db.execute(select(User).where(
            User.hmc_sub.is_(None), User.is_system.is_(False),
            func.lower(User.username) == sub.lower()))).scalar_one_or_none()
        if row is not None:
            row.hmc_sub = sub
    if row is None:
        row = User(username=await _free_username(db, sub), hmc_sub=sub,
                   email=_sentinel_email(sub), display_name=(display or sub)[:100],
                   role=USER, is_active=True)
        db.add(row)
    want = ADMIN if level == ADMIN else USER
    if row.role != want:
        row.role = want
    if not row.is_active:
        row.is_active = True
    if display and row.display_name != display[:100]:
        row.display_name = display[:100]
    if row in db.new or db.is_modified(row):
        await db.commit()
        await db.refresh(row)
    return row


async def sync_people(db: AsyncSession, people: list[dict]) -> None:
    """A row for every person HMC lists for this app (app/state `people`), so a collection's owner
    or a face's namer reaches someone who has not opened the archive yet."""
    for p in people or []:
        handle = str(p.get("handle") or "").strip()
        if handle and p.get("level") in (ADMIN, USER):
            await for_person(db, handle, p["level"], p.get("display") or "")


def hmc_claims(request: Request) -> Optional[dict]:
    """The claims of a currently valid `hm-access` token on this request, or None.
    Header over cookie (hmkit contract/spec.md §3)."""
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else request.cookies.get(HMC_ACCESS_COOKIE)
    if not token or sso.HMC_JWKS is None:
        return None
    verdict, claims = sso.verify(token, sso.HMC_JWKS, sso.HMC_AUD, int(time.time()))
    if verdict != "valid":
        log.info("hmc_token_invalid", extra={"verdict": verdict})
        return None
    return claims


def governor_claims(request: Request) -> Optional[dict]:
    """The claims when this request carries HMC's own token (`sub: "hmc"`), else None. For the
    routes the governor calls as itself; a person's token is None here."""
    claims = hmc_claims(request)
    return claims if claims and claims.get("sub") == sso.GOVERNOR_SUB else None


def governor(request: Request) -> str:
    """FastAPI dependency for the routes only HMC calls as itself (its menu, contract 2.0;
    `admin.*`; export and import): the governor's token or 403, an admin's own token included.

    Answers who acted, from `X-HM-Actor`: written into the log and the record, never authority
    (the token already said HMC let them). "hmc" when HMC acts with nobody behind it."""
    claims = hmc_claims(request)
    if claims is None:   # no token, or not one of HMC's: a stranger, as everywhere (contract §3)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in",
                            headers={"WWW-Authenticate": "Bearer"})
    if claims.get("sub") != sso.GOVERNOR_SUB:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the governor's token is needed")
    return (request.headers.get("x-hm-actor") or "").strip()[:64] or sso.GOVERNOR_SUB


async def get_current_user(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    """FastAPI dependency: the person on this request, from HMC's token only.

    No valid token is a 401 (the page sends the browser to HMC's login), a valid one without an
    entry for this deployment in `apps` is a 403, and so is HMC's own token, which is nobody's."""
    claims = hmc_claims(request)
    if claims is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in",
                            headers={"WWW-Authenticate": "Bearer"})
    if claims.get("sub") == sso.GOVERNOR_SUB:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the governor's route")
    level = hmstate.level(claims, mount.APP_ID)
    if level is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, NO_ACCESS)
    return await for_person(db, claims["sub"], level)


# Kept as the name every route already depends on. There is no longer an "inactive" account to
# refuse: HMC withdrawing a level is the 403 above.
get_current_active_user = get_current_user
# Reading is signed in too: the guest reader is gone (anonymous is false, contract §1).
get_reader = get_current_user


REGRANT = "hm_regrant"


def _refused(request: Request) -> JSONResponse:
    """A valid token without this archive: sign in once more, then 403 (hmkit governance.md,
    hmkit#540).

    The `apps` claim is as old as `hm_access` (15 min), so a grant made in HMC after it was minted
    is not in it. The page cannot drop an HttpOnly cookie or tell a stale grant from a real
    refusal, so this answer does both: it deletes `hm_access`, sets the one-shot `hm_regrant`
    marker and says `regrant`, and the page sends the browser through `/_hmc/login`, which mints a
    token with the current grants. Refused again with the marker present is the real 403, which
    clears the marker, so it never loops. A bearer call (the phone) keeps the plain 403."""
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    bearer = request.headers.get("authorization", "")[:7].lower() == "bearer "
    if not bearer and REGRANT not in request.cookies:
        resp = JSONResponse({"detail": NO_ACCESS, "regrant": True}, status_code=403)
        resp.set_cookie(REGRANT, "1", max_age=60, path=mount.url("/"), httponly=True, secure=secure,
                        samesite="lax")
        resp.delete_cookie(HMC_ACCESS_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
        return resp
    resp = JSONResponse({"detail": NO_ACCESS}, status_code=403)
    resp.delete_cookie(REGRANT, path=mount.url("/"), secure=secure, httponly=True, samesite="lax")
    return resp


@router.get("/me", response_model=UserResponse)
async def read_users_me(request: Request, db: AsyncSession = Depends(get_db)):
    """The signed-in person, as the page draws them. The page's first call, so the one that
    turns a stale grant into a fresh sign-in (`_refused`)."""
    try:
        current_user = await get_current_user(request, db)
    except HTTPException as e:
        if e.status_code == 403 and e.detail == NO_ACCESS:
            return _refused(request)
        raise
    return UserResponse.model_validate(current_user)


@router.get("/me/export")
async def export_own_data(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Everything this account holds, as one zip.

    The ORIGINALS are in it, not just their metadata. A "download my data" that
    hands back a list of filenames is an inventory, not a copy - the pictures
    are the data, and the point of the button is that leaving does not have to
    mean losing them.

    Streamed and built in memory-bounded chunks: this is a household archive,
    but "all of it" for one member is hundreds of megabytes and materialising
    that as a single bytes object would take the container's memory limit with
    it.
    """
    import io
    import json as _json
    import zipfile
    from fastapi.responses import StreamingResponse

    from app.models import Meme

    rows = (await db.execute(
        select(Meme).where(Meme.uploader_id == current_user.id)
        .order_by(Meme.uploaded_at.asc())
    )).scalars().all()

    account = {
        "username": current_user.username,
        "email": current_user.email,
        "role": current_user.role,
        "is_active": bool(current_user.is_active),
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "meme_count": len(rows),
    }
    memes = [
        {
            "id": m.id,
            "filename": m.filename,
            "original_filename": m.original_filename,
            "file_size": m.file_size,
            "mime_type": m.mime_type,
            "width": m.width,
            "height": m.height,
            "content_hash": m.content_hash,
            "ocr_text": m.ocr_text,
            "is_hidden": bool(m.is_hidden),
            "file_created_at": m.file_created_at.isoformat() if m.file_created_at else None,
            "uploaded_at": m.uploaded_at.isoformat() if m.uploaded_at else None,
        }
        for m in rows
    ]

    buffer = io.BytesIO()
    # ZIP_STORED, not DEFLATE: the payload is JPEG and PNG, which do not
    # compress, so deflating them spends CPU on this container - the same
    # container whose CPU the uploads need - to save nothing.
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("account.json", _json.dumps(account, indent=2, ensure_ascii=False))
        zf.writestr("memes.json", _json.dumps(memes, indent=2, ensure_ascii=False))
        missing = []
        for m in rows:
            path = storage.meme_file(m, settings.UPLOAD_DIR)
            if os.path.exists(path):
                zf.write(path, arcname=f"memes/{m.filename}")
            else:
                missing.append(m.filename)
        if missing:
            # Named, not silently absent: an export that quietly omits a file
            # is worse than one that says which.
            zf.writestr("MISSING.txt",
                        "These rows had no file on disk at export time:\n"
                        + "\n".join(missing) + "\n")
    buffer.seek(0)

    log.info("data_exported", extra={"user_id": current_user.id,
                                     "username": current_user.username,
                                     "memes": len(rows)})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    # The DEPLOYMENT's name, not one archive's: this file lands in somebody's
    # downloads folder beside everything else they have ever exported.
    name = f"{profiles.app_name().lower()}-{current_user.username}-{stamp}.zip"
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
