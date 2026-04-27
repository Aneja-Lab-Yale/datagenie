from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class DemoStep:
    name: str
    run: Callable[[], None]
    proposal: str
    note: Optional[str] = None


@dataclass
class DemoPlan:
    plan_id: str
    title: str
    steps: list[DemoStep]
    loop: bool = False
    should_continue: Callable[[], bool] | None = None
    on_iteration_end: Callable[[int], None] | None = None
    patient_progress: Callable[[], tuple[int, int]] | None = None

    @property
    def instructions(self) -> list[str]:
        return [step.name for step in self.steps]
