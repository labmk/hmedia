"""What the channel liked, applied to the archive once a day.

**A bot cannot ask Telegram about reactions.** There is no `getMessageReactions`
and nothing on `getChat` that carries them; the Bot API only *pushes*
`message_reaction` and `message_reaction_count` updates, and only to a bot that
is an administrator of the chat and has named those types in `allowed_updates`.
So the plugin writes down every reaction it is told about
(`models.TelegramReaction`) and this reconciles them against the archive.

**Why a daily pass rather than marking the meme when the update arrives.** The
two facts arrive independently and in either order: a reaction can land while
the picture is still being OCR'd, or on a message this archive only takes a
copy of minutes later, or on one it never copies at all. Marking on arrival
would silently drop every reaction that beat its picture - and there would be
nothing to re-run, because the update is not repeated. A reconciliation reads
both sides and does not care which arrived first, so a reaction from Tuesday
still finds a meme stored on Wednesday.

**It only ever turns the heart ON.** A reaction being retracted (`count` back
to 0) does NOT un-favourite: the flag is also set by hand in the app, and a
job that quietly undid somebody's choice because a cousin changed their mind
about an emoji would be the last time anybody trusted it. Un-favouriting is a
person's action, in the app.
"""
import asyncio
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_factory
from app.logging import get_logger
from app.models import Meme, TelegramReaction
from app.passes import whole

log = get_logger("hmedia.favorites")

# Once a day, and the first pass runs a minute after startup rather than
# waiting a whole day: a deployment that has just been given the reaction
# updates should not need a day before the hearts appear.
INTERVAL_SECONDS = 24 * 60 * 60
FIRST_RUN_DELAY = 60

_task: Optional[asyncio.Task] = None


async def record(db: AsyncSession, chat_id: int, message_id: int, count: int) -> None:
    """Write down what a reaction update said. Upsert on (chat, message).

    Stored even when no meme matches - the picture may still be on its way, or
    may never be taken at all, and either way the reaction is a fact about the
    channel that costs one row.
    """
    row = (await db.execute(
        select(TelegramReaction).where(
            TelegramReaction.chat_id == chat_id,
            TelegramReaction.message_id == message_id)
    )).scalar_one_or_none()
    if row is None:
        db.add(TelegramReaction(chat_id=chat_id, message_id=message_id,
                                count=max(0, int(count))))
    else:
        row.count = max(0, int(count))
        row.updated_at = datetime.now(timezone.utc)


async def apply_reactions(db: AsyncSession) -> dict:
    """Mark as favourite every meme whose message was reacted to.

    One UPDATE over a join rather than a row at a time: at 50k memes and a few
    hundred reactions this is a single statement, and the loop version was a
    query per reaction.
    """
    liked = select(TelegramReaction.chat_id, TelegramReaction.message_id).where(
        TelegramReaction.count > 0).subquery()

    result = await db.execute(
        update(Meme)
        .where(
            Meme.is_favorite == False,  # noqa: E712 - only ever turns it ON
            Meme.tg_chat_id.is_not(None),
            Meme.tg_message_id.is_not(None),
            select(1).select_from(liked).where(
                liked.c.chat_id == Meme.tg_chat_id,
                liked.c.message_id == Meme.tg_message_id).exists(),
        )
        .values(is_favorite=True)
        .execution_options(synchronize_session=False)
    )
    await db.commit()

    total_reactions = (await db.execute(
        select(TelegramReaction).where(TelegramReaction.count > 0))).scalars().all()
    marked = result.rowcount or 0
    log.info("favorites_reconciled", extra={
        "newly_marked": marked, "reactions_held": len(total_reactions)})
    return {"newly_marked": marked, "reactions_held": len(total_reactions)}


async def run_once() -> dict:
    async with async_session_factory() as db:
        return await apply_reactions(db)


async def _loop() -> None:
    await asyncio.sleep(FIRST_RUN_DELAY)
    while True:
        try:
            await whole(run_once())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # It must not die: a reconciliation that stops running is one
            # nobody notices, because its failure looks exactly like nobody
            # having reacted to anything.
            log.warning("favorites_pass_failed", extra={"error": str(e)})
        await asyncio.sleep(INTERVAL_SECONDS)


async def start() -> None:
    global _task
    _task = asyncio.create_task(_loop())


async def stop() -> None:
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):
            pass
        _task = None
