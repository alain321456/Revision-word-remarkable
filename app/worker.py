"""One background thread: the loop's tick() every POLL_SECONDS, and the actions asked from the window (one at a time,
so two operations never write the same Word file together)."""
from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, loop, poll_seconds: float = 5):
        self.loop, self.poll = loop, poll_seconds
        self.q: queue.Queue[Callable[[], None]] = queue.Queue()
        self._stop = threading.Event()
        self._busy = threading.Event()
        self._t: threading.Thread | None = None
        self.last_error = ""

    def start(self) -> None:
        self._t = threading.Thread(target=self._run, name="revision-loop", daemon=True)
        self._t.start()

    def stop(self) -> None:
        self._stop.set()
        self.q.put(lambda: None)

    def busy(self) -> bool:
        return self._busy.is_set() or not self.q.empty()

    def submit(self, fn: Callable[[], None]) -> None:
        self.q.put(fn)

    def _do(self, fn: Callable[[], None]) -> None:
        self._busy.set()
        try:
            fn()
            self.last_error = ""
        except Exception as e:  # noqa: BLE001 — the loop never dies
            log.exception("worker")
            self.last_error = f"{type(e).__name__}: {e}"
        finally:
            self._busy.clear()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                fn = self.q.get(timeout=self.poll)
            except queue.Empty:
                fn = self.loop.tick
            self._do(fn)
