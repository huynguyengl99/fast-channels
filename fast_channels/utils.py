"""Utility functions for fast-channels framework.

This module contains helper functions used across the fast-channels framework,
including async utilities and domain matching functions.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from .type_defs import ASGIReceiveCallable


async def await_many_dispatch(
    consumer_callables: list[ASGIReceiveCallable],
    dispatch: Callable[[Any], Awaitable[None]],
) -> None:
    """
    Given a set of consumer callables, awaits on them all and passes results
    from them to the dispatch awaitable as they come in.

    Args:
        consumer_callables: List of async callables to await on.
        dispatch: Function to call with results as they come in.
    """
    if len(consumer_callables) == 1:
        receive = consumer_callables[0]
        while True:
            await dispatch(await receive())

    lock = asyncio.Lock()

    async def pump(receive: ASGIReceiveCallable) -> None:
        """Dispatch one source's messages, one at a time across sources."""
        while True:
            message = await receive()
            async with lock:
                await dispatch(message)

    tasks = [asyncio.ensure_future(pump(receive)) for receive in consumer_callables]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        # Make sure we clean up tasks on exit
        for task in tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


def is_same_domain(host: str, pattern: str) -> bool:
    """
    Return ``True`` if the host is either an exact match or a match
    to the wildcard pattern.

    Any pattern beginning with a period matches a domain and all of its
    subdomains. (e.g. ``.example.com`` matches ``example.com`` and
    ``foo.example.com``). Anything else is an exact string match.

    Args:
        host: The hostname to check.
        pattern: The pattern to match against (may include wildcards).

    Returns:
        True if the host matches the pattern.
    """
    if not pattern:
        return False

    pattern = pattern.lower()
    return (
        pattern[0] == "."
        and (host.endswith(pattern) or host == pattern[1:])
        or pattern == host
    )
