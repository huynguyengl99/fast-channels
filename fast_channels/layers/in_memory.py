"""In-memory channel layer implementation.

This module provides a simple in-memory channel layer for development
and testing purposes that stores all data in process memory.
"""

import asyncio
import marshal
import random
import string
import time
from copy import deepcopy
from typing import TypeAlias

from fast_channels.exceptions import ChannelFull
from fast_channels.type_defs import ChannelCapacityDict, ChannelMessage

from .base import BaseChannelLayer

InMemoryQueueData: TypeAlias = tuple[float, bytes | ChannelMessage]
InMemoryGroups: TypeAlias = dict[str, dict[str, float]]


class InMemoryChannelLayer(BaseChannelLayer):
    """
    In-memory channel layer implementation
    """

    def __init__(
        self,
        expiry: float = 60,
        group_expiry: float = 86400,
        capacity: int = 100,
        channel_capacity: ChannelCapacityDict | None = None,
    ):
        """Initialize the in-memory channel layer.

        Args:
            expiry: Message expiry time in seconds (default: 60).
            group_expiry: Group membership expiry time in seconds (default: 86400).
            capacity: Default channel capacity (default: 100).
            channel_capacity: Dict mapping channel patterns to specific capacities.
        """
        super().__init__(
            expiry=expiry,
            capacity=capacity,
            channel_capacity=channel_capacity,
        )
        self.channels: dict[str, asyncio.Queue[InMemoryQueueData]] = {}
        self.groups: InMemoryGroups = {}
        self.group_expiry: float = group_expiry
        self._sweep_at: float = float("inf")

    # Channel layer API
    extensions = ["groups", "flush"]

    async def send(self, channel: str, message: ChannelMessage) -> None:
        """
        Send a message onto a (general or specific) channel.

        Args:
            channel: The channel name to send to.
            message: The message to send.

        Raises:
            ChannelFull: If the channel queue is at capacity.
        """
        # Typecheck
        assert isinstance(message, dict), "message is not a dict"
        self.require_valid_channel_name(channel)
        # If it's a process-local channel, strip off local part and stick full
        # name in message
        assert "__asgi_channel__" not in message

        self._put(channel, time.time() + self.expiry, self._pack(message))

    @staticmethod
    def _pack(message: ChannelMessage) -> bytes | ChannelMessage:
        """Copy a message, as bytes when it holds only plain values."""
        try:
            return marshal.dumps(message)  # type: ignore[arg-type]  # pyright: ignore
        except ValueError:
            return deepcopy(message)

    def _put(
        self, channel: str, expires: float, packed: bytes | ChannelMessage
    ) -> None:
        """Queue a packed message, raising ChannelFull at capacity."""
        queue = self.channels.get(channel)
        if queue is None:
            queue = self.channels[channel] = asyncio.Queue(
                maxsize=self.get_capacity(channel)
            )
        try:
            queue.put_nowait((expires, packed))
        except asyncio.QueueFull:
            raise ChannelFull(channel) from None
        self._sweep_at = min(self._sweep_at, expires)

    async def receive(self, channel: str) -> ChannelMessage:
        """
        Receive the first message that arrives on the channel.
        If more than one coroutine waits on the same channel, a random one
        of the waiting coroutines will get the result.

        Args:
            channel: The channel name to receive from.

        Returns:
            The received message.
        """
        self.require_valid_channel_name(channel)
        self._clean_expired()

        queue = self.channels.get(channel)
        if queue is None:
            queue = self.channels[channel] = asyncio.Queue[InMemoryQueueData](
                maxsize=self.get_capacity(channel)
            )

        # Do a plain direct receive
        try:
            _, packed = await queue.get()
        finally:
            if queue.empty() and self.channels.get(channel) is queue:
                del self.channels[channel]

        if isinstance(packed, bytes):
            return marshal.loads(packed)  # type: ignore[no-any-return]
        return packed

    async def new_channel(self, prefix: str = "specific.") -> str:
        """
        Returns a new channel name that can be used by something in our
        process as a specific channel.

        Args:
            prefix: Prefix for the new channel name (default: "specific.").

        Returns:
            A unique channel name.
        """
        return "{}.inmemory!{}".format(
            prefix,
            "".join(random.choice(string.ascii_letters) for _ in range(12)),
        )

    # Expire cleanup
    def _clean_expired(self) -> None:
        """
        Goes through all messages and groups and removes those that are expired.
        Any channel with an expired message is removed from all groups.
        """
        now = time.time()
        if now < self._sweep_at:
            return

        # Channel cleanup
        for channel, queue in list(self.channels.items()):
            # See if it's expired
            while not queue.empty() and queue._queue[0][0] < now:  # type: ignore[attr-defined]
                queue.get_nowait()
                # Any removal prompts group discard
                self._remove_from_groups(channel)
                # Is the channel now empty and needs deleting?
                if queue.empty():
                    self.channels.pop(channel, None)

        # Group Expiration
        timeout = int(now) - self.group_expiry
        for channels in self.groups.values():
            for name, timestamp in list(channels.items()):
                # If join time is older than group_expiry
                # end the group membership
                if timestamp and timestamp < timeout:
                    # Delete from group
                    channels.pop(name, None)

        self._sweep_at = self._next_expiry()

    def _next_expiry(self) -> float:
        """The earliest time a queued message or a membership can expire."""
        heads: list[float] = [
            queue._queue[0][0]  # type: ignore[attr-defined]
            for queue in self.channels.values()
            if not queue.empty()
        ]
        joins = [
            timestamp + self.group_expiry
            for channels in self.groups.values()
            for timestamp in channels.values()
            if timestamp
        ]
        return min(heads + joins, default=float("inf"))

    # Flush extension
    async def flush(self) -> None:
        """Clear all channels and groups from memory."""
        self.channels = {}
        self.groups = {}
        self._sweep_at = float("inf")

    async def close(self) -> None:
        """Close the channel layer (no-op for in-memory implementation)."""
        # Nothing to go
        pass

    def _remove_from_groups(self, channel: str) -> None:
        """
        Removes a channel from all groups. Used when a message on it expires.

        Args:
            channel: The channel name to remove from all groups.
        """
        for channels in self.groups.values():
            channels.pop(channel, None)

    # Groups extension
    async def group_add(self, group: str, channel: str) -> None:
        """
        Adds the channel name to a group.

        Args:
            group: The group name.
            channel: The channel name to add to the group.
        """
        # Check the inputs
        self.require_valid_group_name(group)
        self.require_valid_channel_name(channel)
        # Add to group dict
        now = time.time()
        self.groups.setdefault(group, {})[channel] = now
        self._sweep_at = min(self._sweep_at, now + self.group_expiry)

    async def group_discard(self, group: str, channel: str) -> None:
        """Remove a channel from a group.

        Args:
            group: The group name.
            channel: The channel name to remove from the group.
        """
        # Both should be text and valid
        self.require_valid_channel_name(channel)
        self.require_valid_group_name(group)
        # Remove from group set
        group_channels = self.groups.get(group, None)
        if group_channels:
            # remove channel if in group
            group_channels.pop(channel, None)
            # is group now empty? If yes remove it
            if not group_channels:
                self.groups.pop(group, None)

    async def group_send(self, group: str, message: ChannelMessage) -> None:
        """Send a message to all channels in a group.

        Args:
            group: The group name to send to.
            message: The message to send to all channels in the group.
        """
        # Check types
        assert isinstance(message, dict), "Message is not a dict"
        self.require_valid_group_name(group)
        # Run clean
        self._clean_expired()

        channels = self.groups.get(group)
        if not channels:
            return
        assert "__asgi_channel__" not in message

        # One copy serves the whole group; each receiver unpacks its own.
        expires = time.time() + self.expiry
        packed = self._pack(message)
        shared = isinstance(packed, bytes)
        for channel in list(channels):
            try:
                self._put(channel, expires, packed if shared else deepcopy(packed))
            except ChannelFull:
                pass
