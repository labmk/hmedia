"""Setting the same field on many items at once.

THE CASE THIS EXISTS FOR. You come back from a museum with thirty
photos. Every one of them shares `where_seen`, most share the artist, and
several share the year. Setting that thirty times by hand is not tedium, it is
the reason the fields stay empty - and a field nobody fills is a field the
search cannot use, which is how hmtree's map came to be empty for the whole
life of the feature.

WHAT IT WILL NOT DO, and each refusal has a reason.

- **It never writes text a person wrote.** `ocr_text` is not settable here.
  A machine may write over a machine; nothing writes over a person, and a bulk
  edit is the one place where "nothing" has to be structural rather than
  remembered - thirty rows is thirty chances.
- **It never HIDES**, and it deletes only through a route of its own. Hiding
  is an admin verb and stays one.

  Deleting arrived here on the operator's ask (5.1.0), and the sentence this
  paragraph used to carry is still the danger: *putting it behind the same
  button as "set the year" is how somebody deletes an archive meaning to tidy
  it.* So it is not behind that button. It is a separate route, a separate
  button past a divider in the destructive colour, and a confirmation that
  says the number out loud - and it honours `may_delete` per item rather than
  taking the caller's word for it, so a bulk verb cannot become the way round
  a permission the single delete enforces.
- **Absent is not empty.** A key that is not in the request is left alone; a
  key sent empty is cleared. A route that confused them would wipe fields it
  was never asked about, across every row at once.
- **It reports what it refused.** A key this deployment does not declare is
  dropped rather than failing the call - but silently dropping thirty edits
  and answering 200 is indistinguishable from working, so the count and the
  refused keys come back.
"""
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import attrs as attrs_mod
from app import feed, metrics, profiles, similarity
from app.api.auth import get_current_active_user
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Meme, User

log = get_logger("hmedia.bulk")

def _enabled() -> bool:
    return profiles.has_module("bulk", settings.PROFILE)


def _require_module():
    """404 BEFORE authentication, which is why this is a ROUTER dependency.

    A guard called inside a handler runs AFTER `Depends(get_reader)` has
    already rejected an anonymous caller, so a deployment without the module
    answered **401** - an authentication-shaped refusal, which confirms there
    is something here worth coming back for. That is exactly what the "404,
    never 403" rule is about.

    It was invisible to the tests because every test sends a credential: with
    a token the auth dependency succeeds, the handler runs, and the guard
    returns the 404 the test asserted. Measured on the live deployments
    instead - `/api/people/` was 401 on all four, including the three whose
    profile has no such module.

    A router-level dependency is solved before the endpoint's own parameter
    dependencies, so this fires first for everybody.
    """
    # The router dependency already answered 404 for a deployment without the
    # module, before authentication. Kept as a belt: this function is called
    # directly by tests, and a route that depends on a decorator for its only
    # safety check is one a refactor quietly opens.
    if not _enabled():
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(dependencies=[Depends(_require_module)])

# A ceiling, because the whole request is one transaction and one page of a
# grid is the unit anybody actually selects. It is not a security control -
# it is what keeps a mistake small.
MAX_ITEMS = 200


class BulkAttrs(BaseModel):
    ids: List[int] = Field(..., min_length=1, max_length=MAX_ITEMS)
    attrs: Optional[dict] = None
    # WHEN IT WAS TAKEN, as `YYYY-MM-DD`. The one field a camera either got
    # wrong or never recorded, and the reason bulk editing exists at all for
    # photos: a roll scanned years later carries the scanner's date, and
    # correcting a hundred of them one at a time is why they stay wrong.
    #
    # A DATE, not a timestamp: nobody knows the minute, and a picker that
    # demands one invites an invented answer. Stored at midnight UTC.
    when: Optional[str] = None
    # THE SHELF (6.44.0, app/labels.py): the select bar's Art and Food. ""
    # takes the label off every chosen item; absent leaves it alone.
    label: Optional[str] = Field(default=None, max_length=16)



@router.post("/attrs")
async def set_attrs(
    body: BulkAttrs,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Set profile fields on many items.

    404 rather than 403 when the deployment has no `bulk` module: a route that
    refuses with an authentication-shaped answer confirms there is something
    here worth coming back for.
    """
    if not _enabled():
        raise HTTPException(status_code=404, detail="Not found")
    if not body.attrs and not body.when and body.label is None:
        raise HTTPException(status_code=400, detail="Nothing to change")
    from app import jobs, labels, metadata
    try:
        label = labels.parse(body.label) if body.label is not None else None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    taken = None
    if body.when:
        try:
            taken = datetime.strptime(body.when.strip(), "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400,
                                detail="A date has to look like 2026-09-07")

    # `may_edit` PER ITEM, as the single edit enforces it: without it a bulk
    # verb was the way round a permission, setting the date or the fields of a
    # hidden picture the caller cannot see (found 2026-10-24 wiring the views'
    # `date` action to this route). An item the caller may not edit is reported
    # missing, the single edit's 404, never a 403 that confirms it exists.
    from app.api.memes import may_edit
    rows = [m for m in (await db.execute(select(Meme).where(Meme.id.in_(body.ids)))).scalars().all()
            if may_edit(m, current_user)]
    found = {m.id for m in rows}
    missing = sorted(set(body.ids) - found)

    refused: list = []
    changed = 0
    for meme in rows:
        touched = False
        if body.attrs:
            current, refused_here = attrs_mod.coerce(
                attrs_mod.load(meme.attrs), body.attrs, settings.PROFILE,
                context={"meme_id": meme.id})
            refused = refused or refused_here
            after = attrs_mod.dump(current)
            if after != meme.attrs:
                before, meme.attrs = meme.attrs, after
                metadata.mark_by_hand(meme, attrs_before=before)
                touched = True
        if taken is not None:
            metadata.mark_by_hand(meme, date=True)   # a person's date, even if unchanged
        if taken is not None and meme.file_created_at != taken:
            # `file_created_at` is what the timeline orders by, so this is the
            # field that actually moves a picture to where it belongs.
            meme.file_created_at = taken
            touched = True
        if body.label is not None and labels.apply(meme, label):
            touched = True
        if touched:
            changed += 1

    reads = changed and await labels.queue_reads(db, [label], current_user.id)
    await db.commit()
    if reads:
        jobs.wake()
    if changed:
        # One `edited` per row, not one per call: the churn metric answers
        # "how much of the archive moved", and a bulk edit of thirty rows
        # moved thirty.
        for _ in range(changed):
            metrics.counters.record("edited")

    log.info("bulk_attrs", extra={
        "user_id": current_user.id, "asked": len(body.ids),
        "changed": changed, "missing": len(missing), "refused": refused,
    })
    return {"changed": changed, "asked": len(body.ids),
            "missing": missing, "refused": refused}


class BulkDelete(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=500)
    # THE COUNT, SENT BACK. Not a password and not theatre: it is the one
    # number the person was shown before they pressed the button, so if the
    # selection changed underneath them - a page finished loading, another
    # tab moved something - the request refuses instead of deleting a
    # different set than the one that was confirmed.
    confirm_count: int = Field(ge=1)
    device: bool = False


@router.post("/delete")
async def bulk_delete(
    payload: BulkDelete,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Delete the selected items - only the ones this caller may delete.

    **`may_delete` PER ITEM, not once for the caller.** An admin may delete
    anything and anybody else only their own uploads, and that rule is
    enforced on every row here rather than by a role check at the door: a
    bulk verb that took the caller's word for it would be the way round a
    permission the single delete enforces, and nobody would notice until
    somebody's pictures were gone.

    **What it refuses, it reports.** Deleting eleven of a selected fourteen
    and answering 200 is indistinguishable from deleting fourteen, so the
    counts come back split and the screen says so.

    There is no undo. The export is the undo (`/api/admin/backup/export`), and
    that is stated on the button rather than implied.
    """
    if payload.confirm_count != len(payload.ids):
        # 409, not 400: the request is well formed and what is wrong is that
        # the world moved between the confirmation and the press.
        raise HTTPException(
            status_code=409,
            detail=f"the selection changed: {len(payload.ids)} items, "
                   f"{payload.confirm_count} confirmed")

    from app.api.memes import may_delete, remove_meme
    from app.api.photo_sync import record_delete

    rows = (await db.execute(
        select(Meme).where(Meme.id.in_(payload.ids)))).scalars().all()
    found = {m.id for m in rows}

    deleted, refused = 0, 0
    for meme in rows:
        if meme.binned_at is not None or not may_delete(meme, current_user):
            refused += 1    # an item in the bin is nobody's until restored
            continue
        if payload.device:
            if settings.PROFILE != "photos" or meme.uploader_id != current_user.id:
                refused += 1
                continue
        await record_delete(db, meme, current_user, explicit=payload.device)
        await remove_meme(db, meme, current_user)  # with its parts (app/live.py)
        deleted += 1
    await db.commit()

    if deleted:
        similarity.invalidate()
        # IN QUANTITY, which is the shape the alert is watching for: this is
        # how an archive loses forty pictures at once, and deletion alerts
        # sooner and at a lower rate than addition because adding by mistake
        # costs a click and deleting costs the picture.
        metrics.counters.record("deleted", deleted)

    log.info("bulk_delete", extra={
        "requested": len(payload.ids), "deleted": deleted, "refused": refused,
        "missing": len(payload.ids) - len(found),
        "user_id": current_user.id,
    })
    return {"requested": len(payload.ids), "deleted": deleted,
            "refused": refused, "missing": len(payload.ids) - len(found)}
