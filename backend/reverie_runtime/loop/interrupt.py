"""Cooperative interruption controller supporting in-process events and cross-process signals."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from weakref import WeakSet

_EXTERNAL_POLL_SECONDS = 0.1


class InterruptController:
    """Propagates cancellation cleanly across a parent turn and any child subagents."""

    def __init__(
        self,
        *,
        external_check: Callable[[], Awaitable[bool]] | None = None,
        parent: InterruptController | None = None,
    ) -> None:
        self._event = asyncio.Event()
        self._external_check = external_check
        self._parent = parent
        self._children: WeakSet[InterruptController] = WeakSet()
        self._reason: str = ""
        if parent is not None:
            parent._children.add(self)
            if parent.is_set():
                self.request(parent.reason or "parent_interrupted")

    @property
    def reason(self) -> str:
        return self._reason

    def request(self, reason: str = "user_requested") -> None:
        if not self._reason:
            self._reason = reason
        self._event.set()
        for child in list(self._children):
            child.request(self._reason)

    def trigger(self, reason: str = "user_requested") -> None:
        self.request(reason)

    def create_child(self) -> InterruptController:
        return InterruptController(parent=self)

    def is_set(self) -> bool:
        return self._event.is_set() or (self._parent is not None and self._parent.is_set())

    async def is_interrupted(self) -> bool:
        return await self.is_requested()

    async def is_requested(self) -> bool:
        if self.is_set():
            return True
        if self._external_check is not None and await self._external_check():
            self.request("external_signal")
            return True
        return await self._parent.is_requested() if self._parent is not None else self.is_set()

    def _has_external_check(self) -> bool:
        return self._external_check is not None or (
            self._parent is not None and self._parent._has_external_check()
        )

    async def _poll_external(self) -> None:
        while not await self.is_requested():
            await asyncio.sleep(_EXTERNAL_POLL_SECONDS)

    async def wait(self) -> None:
        """Wait for a local request or a polled external signal, including from a parent."""
        if self.is_set():
            return
        if not self._has_external_check():
            await self._event.wait()
            return
        local = asyncio.create_task(self._event.wait())
        poll = asyncio.create_task(self._poll_external())
        try:
            done, _ = await asyncio.wait((local, poll), return_when=asyncio.FIRST_COMPLETED)
            if poll in done and not self.is_set():
                poll.result()
        finally:
            local.cancel()
            poll.cancel()
            await asyncio.gather(local, poll, return_exceptions=True)
