"""Named threads that each run their own asyncio event loop.

Mooncord runs the Discord bot and the Moonraker WebSocket in separate
threads, so a slow Discord request never delays reading the printer's
updates, and the other way round. Work is handed between them with
`submit` (from synchronous code) or `run` (awaited from another loop).
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")
# Threads for to_thread work (pictures, files) per loop. Python's default is the CPU count + 4 per loop; each
# thread can hold a picture and its own glibc memory pool, so a few are plenty for a bot.
WORKERS = 2


class LoopThread:
    """A daemon thread running one asyncio event loop until `stop` is called."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.loop: asyncio.AbstractEventLoop | None = None
        self.error: BaseException | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> LoopThread:
        self._thread.start()
        self._ready.wait()
        return self

    def _run(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.loop.set_default_executor(ThreadPoolExecutor(WORKERS, thread_name_prefix=f"{self.name}-work"))
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._ready.set)
        logger.debug("Thread %s started", self.name)
        try:
            self.loop.run_forever()
        finally:
            pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
            self.loop.close()
            logger.debug("Thread %s stopped", self.name)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def owns_current_loop(self) -> bool:
        try:
            return asyncio.get_running_loop() is self.loop
        except RuntimeError:
            return False

    def submit(self, coroutine: Coroutine[Any, Any, T]) -> "asyncio.Future[T]":
        """Schedule a coroutine on this thread's loop; returns a concurrent future."""
        if self.loop is None:
            raise RuntimeError(f"thread {self.name} is not running")
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    async def run(self, coroutine: Coroutine[Any, Any, T]) -> T:
        """Await a coroutine on this thread's loop from any other loop."""
        if self.owns_current_loop():
            return await coroutine
        return await asyncio.wrap_future(self.submit(coroutine))

    def call_soon(self, callback, *args) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(callback, *args)

    def stop(self, timeout: float = 10) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)
