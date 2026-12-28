"""A background pass is finished, not cut, when its loop is stopped."""
import asyncio

import pytest

from app.passes import whole


async def test_a_cancelled_loop_lets_its_pass_finish():
    done = []

    async def work():
        await asyncio.sleep(0.05)
        done.append(1)

    loop = asyncio.create_task(whole(work()))
    await asyncio.sleep(0.01)
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert done == [1]
