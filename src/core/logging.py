from __future__ import annotations

import json
import threading
import time
from pathlib import Path


class DemoLogger:
    """Append-only JSONL logger for demo runs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def log(self, event_type: str, payload: dict) -> None:
        record = {
            "ts": time.time(),
            "event": event_type,
            **payload,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


class ActionSink:
    def __init__(self) -> None:
        self._logger: DemoLogger | None = None
        self._toolbar = None

    def attach(self, logger: DemoLogger, toolbar) -> None:
        self._logger = logger
        self._toolbar = toolbar

    def log(self, step_name: str, action: str, reason: str | None = None) -> None:
        if self._logger:
            self._logger.log(
                "action",
                {
                    "step_name": step_name,
                    "action": action,
                    "reason": reason,
                },
            )
        if self._toolbar:
            self._toolbar.add_action(f"{step_name}: {action}")

    def error(self, message: str) -> None:
        if self._logger:
            self._logger.log(
                "error",
                {
                    "message": message,
                },
            )
        if self._toolbar:
            self._toolbar.show_error(message)
