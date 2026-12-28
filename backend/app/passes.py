"""Work a background loop is not cancelled in the middle of."""
import asyncio

FINISH_S = 5


async def whole(coro):
    """`coro`'s result; cancelled, the caller stops only once it has finished, or after FINISH_S.

    Cancelling a task inside an aiosqlite call leaves its connection holding the database lock, and the
    next thing to open the file gets "database is locked"."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task], timeout=FINISH_S)
        raise
