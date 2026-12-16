import asyncio

import pytest
from fast_channels.exceptions import StopConsumer
from fast_channels.utils import await_many_dispatch


def source(*messages):
    queue = asyncio.Queue()
    for message in messages:
        queue.put_nowait(message)
    return queue


@pytest.mark.asyncio
async def test_single_source_dispatches_in_order_until_stopped():
    queue = source(1, 2, "stop")
    seen = []

    async def dispatch(message):
        if message == "stop":
            raise StopConsumer()
        seen.append(message)

    with pytest.raises(StopConsumer):
        await await_many_dispatch([queue.get], dispatch)

    assert seen == [1, 2]


@pytest.mark.asyncio
async def test_many_sources_dispatch_one_message_at_a_time():
    first, second = source("a1", "a2"), source("b1", "b2")
    seen = []
    running = 0

    async def dispatch(message):
        nonlocal running
        running += 1
        assert running == 1
        await asyncio.sleep(0.01)
        running -= 1
        seen.append(message)
        if len(seen) == 4:
            raise StopConsumer()

    with pytest.raises(StopConsumer):
        await await_many_dispatch([first.get, second.get], dispatch)

    assert sorted(seen) == ["a1", "a2", "b1", "b2"]
    assert seen.index("a1") < seen.index("a2")
    assert seen.index("b1") < seen.index("b2")


@pytest.mark.asyncio
async def test_many_sources_stop_receiving_when_cancelled():
    first, second = source(), source()
    receiving = 0

    async def receive_from(queue):
        nonlocal receiving
        receiving += 1
        try:
            return await queue.get()
        finally:
            receiving -= 1

    async def dispatch(message):
        pass

    task = asyncio.ensure_future(
        await_many_dispatch(
            [lambda: receive_from(first), lambda: receive_from(second)], dispatch
        )
    )
    await asyncio.sleep(0.01)
    assert receiving == 2

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert receiving == 0
