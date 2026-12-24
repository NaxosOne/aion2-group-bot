"""Leading/trailing-edge coalescing for Discord message edits.

Under isolated clicks (and in unit tests), a requested redraw runs immediately
and finishes before `request()` returns, adding zero artificial latency.

Under burst load (e.g. 20–50 players clicking sign-up or RSVP simultaneously),
concurrent callers arrive while the first Discord `PATCH` is in flight: they
record the latest redraw callback and return immediately without blocking on
Discord's 5-edits/5s per-channel rate limit. As soon as the in-flight `PATCH`
completes, one single trailing redraw runs against the latest database state,
collapsing N burst edits into at most 2 Discord API calls.

State is scoped per running asyncio event loop via `WeakKeyDictionary` so
multiple loops (e.g. sequential `asyncio.run()` test cases) never interfere.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Hashable
from typing import Any
from weakref import WeakKeyDictionary

log = logging.getLogger(__name__)


class _LoopState:
    __slots__ = ("inflight", "pending")

    def __init__(self) -> None:
        self.inflight: dict[Hashable, asyncio.Task[None]] = {}
        self.pending: dict[Hashable, Callable[[], Coroutine[Any, Any, Any]]] = {}


class CoalescedRedrawer:
    """Per-key leading/trailing-edge async redraw coalescer."""

    def __init__(self, name: str = "redraw"):
        self._name = name
        self._loops: WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopState] = (
            WeakKeyDictionary()
        )

    def _state(self) -> _LoopState:
        loop = asyncio.get_running_loop()
        state = self._loops.get(loop)
        if state is None:
            state = _LoopState()
            self._loops[loop] = state
        return state

    async def request(
        self,
        key: Hashable,
        fn: Callable[[], Coroutine[Any, Any, Any]],
    ) -> None:
        """Schedules `fn` for `key`.

        - If idle: executes `fn` immediately and awaits its completion
          (propagating any exception to the caller). Any subsequent callers
          arriving while `fn` is in flight coalesce into one trailing run.
        - If a redraw is already in flight for `key`: replaces any queued
          trailing callback with `fn` and returns immediately.
        """
        state = self._state()
        existing = state.inflight.get(key)
        if existing is not None and not existing.done():
            state.pending[key] = fn
            return

        loop = asyncio.get_running_loop()
        first_done: asyncio.Future[None] = loop.create_future()

        async def _runner() -> None:
            try:
                try:
                    await fn()
                except BaseException as exc:
                    if not first_done.done():
                        first_done.set_exception(exc)
                    else:
                        log.debug(
                            "%s leading redraw failed for %r",
                            self._name,
                            key,
                            exc_info=True,
                        )
                else:
                    if not first_done.done():
                        first_done.set_result(None)

                # Drain any burst updates that arrived while the leading edit
                # was in flight, always running only the latest queued redraw.
                while True:
                    next_fn = state.pending.pop(key, None)
                    if next_fn is None:
                        break
                    try:
                        await next_fn()
                    except Exception:
                        log.debug(
                            "%s trailing redraw failed for %r",
                            self._name,
                            key,
                            exc_info=True,
                        )
            finally:
                if state.inflight.get(key) is asyncio.current_task():
                    state.inflight.pop(key, None)

        task = loop.create_task(_runner())
        state.inflight[key] = task
        await first_done

    def is_busy(self, key: Hashable) -> bool:
        """Whether a redraw is currently in flight for `key`."""
        try:
            state = self._state()
        except RuntimeError:
            return False
        existing = state.inflight.get(key)
        return existing is not None and not existing.done()

    def drop(self, key: Hashable) -> None:
        """Clears any queued redraw for a deleted/closed message."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        state = self._loops.get(loop)
        if state is not None:
            state.pending.pop(key, None)

    async def drain(self, key: Hashable) -> None:
        """Awaits any currently active redraw cycle for `key` (used in tests)."""
        state = self._state()
        task = state.inflight.get(key)
        if task is not None and not task.done():
            await task


EVENT_REDRAWER = CoalescedRedrawer("event_card")
PROMPT_REDRAWER = CoalescedRedrawer("rsvp_prompt")
BOARD_REDRAWER = CoalescedRedrawer("board")
POLL_REDRAWER = CoalescedRedrawer("poll")
