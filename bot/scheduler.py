"""Unified event-driven background scheduler replacing fixed-interval polling.

Instead of waking 11 separate `@tasks.loop` coroutines every 30–60 seconds to
scan SQLite when nothing is due, each subsystem registers an `EventDrivenLoop`
that sleeps until the exact timestamp of its next real deadline (or wakes
immediately when a database write signals new work).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from typing import Any

log = logging.getLogger("kisk")


class EventDrivenLoop:
    """Async background runner that sleeps until `next_wakeup()` or `notify()`."""

    def __init__(
        self,
        bot,
        name: str,
        step: Callable[[], Coroutine[Any, Any, None]],
        next_wakeup: Callable[[float], float | None],
        *,
        max_sleep: float = 600.0,
        min_sleep: float = 0.5,
    ):
        self._bot = bot
        self._name = name
        self._step = step
        self._next_wakeup = next_wakeup
        self._max_sleep = max_sleep
        self._min_sleep = min_sleep
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name=f"kisk-sched:{self._name}")

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def notify(self) -> None:
        """Wakes the loop early because underlying state changed."""
        self._wake.set()

    async def _run(self) -> None:
        await self._bot.wait_until_ready()
        while True:
            self._wake.clear()
            try:
                await self._step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Background job %s failed", self._name)

            now = time.time()
            try:
                target = self._next_wakeup(now)
            except Exception:
                log.exception("next_wakeup failed for %s", self._name)
                target = now + 60.0

            if target is None:
                delay = self._max_sleep
            else:
                delay = max(self._min_sleep, min(self._max_sleep, target - now))

            if self._wake.is_set():
                # State changed while `_step()` was running: yield briefly to
                # coalesce rapid bursts before re-checking.
                await asyncio.sleep(self._min_sleep)
                continue
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
