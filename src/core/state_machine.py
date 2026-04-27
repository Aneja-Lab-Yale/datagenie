from __future__ import annotations

import threading
import time


class ControlInterrupted(Exception):
    """Raised when a stop is requested so execution can unwind quickly."""


class RunControl:
    """Shared pause/stop coordination for the demo thread and the toolbar."""

    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._cond = threading.Condition()

    def request_pause(self) -> None:
        with self._cond:
            self._pause_event.set()
            self._cond.notify_all()

    def request_resume(self) -> None:
        with self._cond:
            self._pause_event.clear()
            self._cond.notify_all()

    def request_stop(self) -> None:
        self.stop_event.set()
        with self._cond:
            self._cond.notify_all()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def checkpoint(self) -> None:
        if self.stop_event.is_set():
            raise ControlInterrupted()
        with self._cond:
            while self._pause_event.is_set() and not self.stop_event.is_set():
                self._cond.wait(timeout=0.05)
        if self.stop_event.is_set():
            raise ControlInterrupted()

    def wait_until_resumed(self) -> None:
        self.checkpoint()

    def sleep_with_checks(self, seconds: float, tick: float = 0.1) -> None:
        elapsed = 0.0
        while elapsed < seconds:
            self.checkpoint()
            slice_len = min(tick, seconds - elapsed)
            time.sleep(slice_len)
            elapsed += slice_len
