"""Deployment OCR switch. Profiles supply the default; HMC's value (app/runtime.py) overrides it.

The switch and the OCR purpose are separate: this archive may want words while
HMC has no reader configured. Neither changes or deletes words already stored.
"""
import json

from sqlalchemy import func, or_, select, update

from app import profiles, purposes, runtime
from app.config import settings
from app.models import Job, Meme

KEY = "ocr_enabled"
JOB_KIND = "ocr_backfill"


def default(profile=None):
    return profiles.runs("ocr", profile or settings.PROFILE)


def fills_description():
    # The field stays Description on these profiles, even with OCR enabled.
    return settings.PROFILE == "photos"


def enabled():
    held = runtime.ocr_enabled()
    return default() if held is None else held


def model(label=None):
    """The reader for an item, or None. A label in the profile's `ocr_labels`
    (Food on photos) is read whatever the switch: a recipe card is words."""
    if enabled() or profiles.reads_text(label):
        return purposes.ocr_model()
    return None


def fills_description_for(label):
    # Words read off a recipe card are its text, not what the photo shows.
    return fills_description() and not profiles.reads_text(label)


def missing_text(label=None):
    """No words, and nobody said so. A blank item marked `ocr` was read and shows none: a pass over
    a label skips it, or each photo put on Food would read every wordless one again. A pass over
    everything reads it, because it follows a new reader or the switch."""
    conditions = [func.trim(func.coalesce(Meme.ocr_text, ""), " \t\r\n") == "",
                  or_(Meme.text_source.is_(None), Meme.text_source != "human")]
    if label:
        conditions += [Meme.label == label, Meme.text_source.is_(None)]
    return conditions


async def shows_text(db):
    """Existing words remain editable after disabling recognition."""
    return enabled() or (await db.execute(
        select(Meme.id).where(Meme.ocr_text.is_not(None)).limit(1)
    )).first() is not None


def schema_entry():
    return {"key": KEY, "layer": "instance", "type": "bool", "default": default(),
            "label": "Text recognition", "group": "recognition",
            "help": "Read text in new uploads and fill empty text in existing items in the background; switching off keeps saved text."}


async def queue_backfill(db, created_by=None, label=None):
    """Caller holds the settings write transaction; duplicate enables serialize.

    With `label`, a pass over that label's items only (labelling items Food
    reads them whatever the switch). A QUEUED pass of the same scope is
    reused; a running one is not, because it chose its `last_id` before the
    items just labelled and would never reach them."""
    actives = (await db.execute(select(Job).where(
        Job.kind == JOB_KIND, Job.state.in_(("queued", "running")),
        Job.cancel_requested.is_(False)).order_by(Job.id))).scalars().all()
    for active in actives:
        scope = json.loads(active.params or "{}").get("label")
        if scope == label and (label is None or active.state == "queued"):
            return active
    count, last = (await db.execute(select(func.count(Meme.id), func.max(Meme.id))
                                   .where(*missing_text(label)))).one()
    if label and not count:
        return None
    params = {"last_id": last or 0, **({"label": label} if label else {})}
    job = Job(kind=JOB_KIND, total=count, created_by=created_by,
              params=json.dumps(params), message="Text recognition queued")
    db.add(job)
    await db.flush()
    return job


async def switched(db, before, after, created_by=None):
    """HMC changed the switch (app/runtime.py `on_change`): on turns the backfill on, off cancels
    what is queued and asks a running pass to stop. `before`/`after` are the held values."""
    was = default() if before is None else before
    now = default() if after is None else after
    if now and not was:
        job = await queue_backfill(db, created_by)
    elif was and not now:
        from datetime import datetime, timezone
        # A quick off/on must not revive the previous pass by accident.
        await db.execute(update(Job).where(Job.kind == JOB_KIND, Job.state == "queued")
                         .values(state="cancelled", cancel_requested=True,
                                 finished_at=datetime.now(timezone.utc), message="Text recognition switched off"))
        await db.execute(update(Job).where(Job.kind == JOB_KIND, Job.state == "running")
                         .values(cancel_requested=True))
        job = None
    else:
        return None
    await db.commit()
    return job
