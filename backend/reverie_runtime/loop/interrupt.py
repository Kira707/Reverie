"""Cooperative interruption controller supporting in-process events and cross-process signals."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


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
        self._children: list[InterruptController] = []
        self._reason: str = ""

    @property
    def reason(self) -> str:
        return self._reason

    def trigger(self, reason: str = "user_requested") -> None:
        if not self._reason:
            self._reason = reason
        self._event.set()
        for child in self._children:
            child.trigger(reason)

    def create_child(self) -> InterruptController:
        child = InterruptController(parent=self)
        if self._event.is_set():
            child.trigger(self._reason or "parent_interrupted")
        self._children.append(child)
        return child

    def is_set(self) -> bool:
        return self._event.is_set() or (self._parent is not None and self._parent.is_set())

    async def is_interrupted(self) -> bool:
        if self.is_set():
            return True
        if self._external_check is not None:
            if await self._external_check():
                self.trigger("external_signal")
                return True
        return False
