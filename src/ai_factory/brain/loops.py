"""The Brain's background loops (brain.md, Background loops): asyncio tasks
in the server's own event loop, each running its work in a worker thread, as
the clients are synchronous. A loop that fails logs it and carries on at its
next turn.

The status loop, the chain kick's retry and the Inbox poll (notices.py) run
now. The credential checks and the drain watch join them in T6 and T7.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

log = logging.getLogger(__name__)

STATUS_EVERY = 60.0
"""Seconds between the status loop's looks."""
INBOX_EVERY = 60.0
"""Seconds between the Inbox poll's looks."""


@dataclass(frozen=True)
class Loop:
    name: str
    every: float
    work: Callable[[], object]
    """Runs in a worker thread."""

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.work)
            except Exception:
                log.exception("the %s loop failed; it runs again in %.0fs", self.name, self.every)
            await asyncio.sleep(self.every)


class Loops:
    def __init__(self, loops: Sequence[Loop]) -> None:
        self.loops = tuple(loops)
        self.tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self.tasks = [asyncio.create_task(loop.run(), name=loop.name) for loop in self.loops]

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.tasks = []
