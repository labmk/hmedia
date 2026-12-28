"""`admin.backup` at `api/admin/hmc/backup` (hmkit contract/spec.md §8,
contract 1.3; HMC#145 step 2). The snapshot itself is `app/snapshots.py`.

Under `hmc/`, as it always was, because `api/admin/backup` is the
household's export and import (`portability_api.py`), which stay.

**Who may call it:** HMC's own token (`sub: "hmc"`) only, since HMC#557: the nightly run has
no person behind it, and an admin acts through HMC. Writes need `Content-Type:
application/json` (415), the CSRF guard every JSON write here keeps.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import benchmark, mount, reset, snapshots
from app.api.auth import get_current_user, governor
from app.database import get_db

router = APIRouter()


async def _caller(who: str = Depends(governor)) -> str:
    """HMC's token only (HMC#557, as hmbi, hmtrip and hmarchivist): an admin's own token is 403.
    The backup panel that used an admin's went with the Administration page (4b); the snapshot's
    trigger stays "hmc"."""
    return "hmc"


def _json_only(request: Request) -> None:
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise HTTPException(415, "Content-Type must be application/json")


@router.get("/hmc/backup")
async def list_snapshots(_who: str = Depends(_caller)):
    return snapshots.listing()


@router.post("/hmc/backup", status_code=201)
async def take_snapshot(request: Request, who: str = Depends(_caller)):
    _json_only(request)
    try:
        entry = await run_in_threadpool(snapshots.take, who)
    except snapshots.Busy:
        raise HTTPException(409, "a snapshot is already running")
    except snapshots.NotSetUp:
        raise HTTPException(409, "nothing to snapshot before the first admin")
    return JSONResponse(entry, status_code=201)


@router.get("/hmc/backup/{snapshot_id}")
async def download_snapshot(snapshot_id: str, _who: str = Depends(_caller)):
    path = snapshots.path_for(snapshot_id)
    if path is None:
        raise HTTPException(404, "no such snapshot")
    return FileResponse(path, media_type="application/octet-stream", filename=snapshot_id)


# No DELETE since HMC#557: its only caller was the Administration page's backup panel, and HMC
# never deletes what it asked for; retention is the app's (snapshots.py).


# --- admin.reset (contract 1.20 §15, hmedia#214; app/reset.py) ---------------

async def _person_admin(request: Request, db: AsyncSession = Depends(get_db)):
    """An admin's own token only. Never the governor's (`sub: "hmc"`): a reset
    is a person's decision, and HMC does not reset anything by itself."""
    user = await get_current_user(request, db)   # the governor's token is a 403 there
    if user.role != "admin":
        raise HTTPException(403, "forbidden")
    return user


@router.get("/hmc/reset")
async def reset_scopes(_user=Depends(_person_admin), db: AsyncSession = Depends(get_db)):
    return await reset.body(db)


@router.post("/hmc/reset")
async def reset_scope(request: Request, user=Depends(_person_admin),
                      db: AsyncSession = Depends(get_db)):
    _json_only(request)
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    try:
        return await reset.run(db, payload, mount.APP_ID, user.id)
    except reset.Refused as r:
        return JSONResponse({"error": r.error}, status_code=r.status)


@router.post("/hmc/benchmark")
async def run_benchmark(request: Request, _who: str = Depends(_caller),
                        db: AsyncSession = Depends(get_db)):
    """admin.benchmark (contract 1.50, spec.md §10): the governor running HMC's Measure job; one timed job of a purpose in ai.benchmark (app/benchmark.py)."""
    _json_only(request)
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    try:
        return await benchmark.run(db, payload)
    except benchmark.Refused as r:
        return JSONResponse({"error": r.error}, status_code=r.status)
