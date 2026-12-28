"""Download the archive, and hand it to a fresh deployment.

The routes take HMC's token only (HMC#557) and the export streams: an 8.7 GB file must never
exist twice on the disk it is being taken off.

**The tunnel's limits are ours to say, not to discover.** Cloudflare's free
plan caps a request body at **100 MB** and a request at about **100 seconds**,
and both belong to the edge rather than to this app - so an import of anything
substantial has to go over the LAN, and the route says so rather than failing
at 90% with a 413. hmtrip learnt that with a 120 MB photo upload.
"""
import os
import tempfile

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app import portability
from app.api.auth import governor
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Meme

router = APIRouter()
log = get_logger("hmedia.portability.api")

# `GET /export/preview` went in 7.11.0: its one caller was the Administration backup panel, which
# HMC's per-app Backup replaced . Export and
# import stay as routes (kept deliberately, no UI), HMC's token only since HMC#557;
# thumbnails moved to HMC's menu (app/api/menu.py).


@router.get("/export")
async def export_archive(
    media: bool = True,
    actor: str = Depends(governor),
):
    """One file, downloadable, that a fresh deployment accepts.

    **MEDIA IS IN BY DEFAULT, and leaving it out is the deliberate act**
   . The first version had this the other way round on
    the argument that the small file is the one somebody can actually download.
    That optimises for the easy case and gets the important one wrong: an
    export is what a person keeps in case they lose the machine, and an export
    without the pictures is not a copy of the archive - it is a copy of the
    index to an archive that no longer exists.

    A default that silently produces something less than a backup is the wrong
    default however convenient it is, because the person who needs it will not
    find out until the day they need it.

    `?media=false` is still there and still useful: moving a deployment to a
    box that already has the storage, testing an upgrade, or reading what the
    archive knew. Those are all cases where somebody has decided, which is
    exactly when a flag should be typed.
    """
    fd, path = tempfile.mkstemp(prefix="hmedia-export-", suffix=".tar.gz")
    os.close(fd)
    try:
        man = portability.build(path, media=media, version=settings.VERSION)
    except Exception as e:
        os.unlink(path)
        log.error("export_failed", extra={"error": str(e)})
        raise HTTPException(status_code=500, detail="The export could not be built")

    stamp = man["taken_at"][:10]
    # THE FILENAME SAYS WHICH OF THE TWO IT IS. Somebody with three of these
    # on a laptop a year from now needs to know which one is the backup
    # without opening it.
    name = f"hmedia-{man['profile']}-{stamp}-{'with-media' if media else 'index-only'}.tar.gz"
    log.info("export_built", extra={"actor": actor, "media": media,
                                    "bytes": os.path.getsize(path)})
    # DELETED AFTER IT IS SENT. A background task on the response rather than a
    # sweep later: the file is several gigabytes and the disk it is on is the
    # one holding the archive.
    return FileResponse(path, filename=name, media_type="application/gzip",
                        background=BackgroundTask(os.unlink, path))


@router.post("/import")
async def import_archive(
    request: Request,
    file: UploadFile = File(...),
    mode: str = "empty",
    confirm: str = "",
    actor: str = Depends(governor),
    db: AsyncSession = Depends(get_db),
):
    """Replace this deployment with the contents of an export.

    Refuses a newer export, an export from another app, and a deployment that
    already holds something - each with the reason in words, because "import
    failed" tells nobody what to do next.
    """
    existing = (await db.execute(select(func.count()).select_from(Meme))).scalar() or 0

    fd, path = tempfile.mkstemp(prefix="hmedia-import-", suffix=".tar.gz")
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
        # REPLACE IS TYPED, NOT CLICKED. `augment` only ever adds, so the
        # worst case is duplicates and one warning in the interface is enough.
        # `replace` deletes everything this deployment has that the file does
        # not, with no undo - and a confirmation people click through is not a
        # confirmation. The same shape as `ALLOW ANON`, for the same reason.
        if mode == "replace" and confirm.strip().upper() != "REPLACE":
            raise HTTPException(
                status_code=400,
                detail="Replacing everything needs REPLACE typed to confirm it.")
        try:
            result = portability.restore(path, settings.VERSION, existing, mode)
        except portability.Refused as e:
            # 409, not 400: the file is fine and the request is well formed.
            # What is wrong is the state of this deployment or the pairing, and
            # a person needs to be told which.
            raise HTTPException(status_code=409, detail=str(e))
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=400,
                                detail=f"That does not look like an hmedia export ({e})")
    finally:
        if os.path.exists(path):
            os.unlink(path)

    log.warning("import_applied", extra={"actor": actor,
                                         "from_version": result["manifest"].get("version")})
    man = result["manifest"]
    return {
        "imported": True,
        "mode": result["mode"],
        # WHAT AUGMENT DID NOT DO, said plainly. Ids are not carried across -
        # two deployments both start at 1 - so items arrive with their own
        # fields and the people named in them are NOT re-linked. "Imported
        # 400" with the names silently gone is the failure this whole feature
        # exists to avoid.
        "merged": result.get("merged"),
        "from_version": man.get("version"),
        "profile": man.get("profile"),
        "counts": man.get("counts", {}),
        "media_files": result["media_files"],
        # SAY WHEN THE ROWS HAVE NO BYTES. An import of a structure-only export
        # produces an archive whose pictures 404, and finding that out by
        # clicking one is the worst way to learn it.
        "media_included": bool(man.get("media")),
        "restart_required": True,
    }
