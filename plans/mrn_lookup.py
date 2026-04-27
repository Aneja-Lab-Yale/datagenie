from __future__ import annotations

from askui import VisionAgent  # type: ignore

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import run_copy_mrn_by_index, run_hotkeys_search, run_open_app, run_open_chrome

PLAN_ID = "mrn_lookup"
PLAN_TITLE = "Copy MRN from Chrome and search in Hyperdrive"


def build_plan(agent: VisionAgent, control: RunControl, actions: ActionSink) -> DemoPlan:
    state = {"index": 1, "last_mrn": None}

    def should_continue() -> bool:
        return state["last_mrn"] is None or state["last_mrn"] != ""

    def on_iteration_end(_: int) -> None:
        if state["last_mrn"]:
            state["index"] += 1

    steps = [
        DemoStep(
            "Focus Chrome",
            lambda: (actions.log("Focus Chrome", "open Google Chrome"), run_open_chrome(control)),
            "Open Google Chrome from the dock",
            "Assumes Chrome is open and visible on the dock",
        ),
        DemoStep(
            "Copy MRN from row A2",
            lambda: (
                actions.log(
                    "Copy MRN from row A2",
                    f'Command+G, Command+A, "A{state["index"] + 1}", Enter, Command+C',
                ),
                run_copy_mrn_by_index(control, state),
            ),
            "Command+G, Command+A, A(n+1), Enter, Command+C",
            "Assumes the spreadsheet is focused in Chrome",
        ),
        DemoStep(
            "Focus Hyperdrive",
            lambda: (
                actions.log("Focus Hyperdrive", "open Hyperdrive"),
                run_open_app(control, "Hyperdrive"),
            ),
            "Open Hyperdrive from the dock",
            "Assumes Hyperdrive is open and visible on the dock",
        ),
        DemoStep(
            "Search MRN",
            lambda: (
                actions.log(
                    "Search MRN",
                    "Ctrl+4, 0.5s delay, Cmd+V, Enter, Enter, 0.5s delay, Enter",
                ),
                run_hotkeys_search(control),
            ),
            "Ctrl+4, 0.5s delay, Cmd+V, Enter, Enter, 0.5s delay, Enter",
            "Assumes the input is already highlighted",
        ),
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
        loop=True,
        should_continue=should_continue,
        on_iteration_end=on_iteration_end,
    )
