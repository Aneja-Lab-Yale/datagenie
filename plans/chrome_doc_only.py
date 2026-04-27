from __future__ import annotations

from askui import VisionAgent  # type: ignore

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import run_open_chrome, run_type_radiotracers

PLAN_ID = "chrome_doc_only"
PLAN_TITLE = "Chrome + Docs quick demo"


def build_plan(agent: VisionAgent, control: RunControl, actions: ActionSink) -> DemoPlan:
    steps = [
        DemoStep(
            "Open Chrome",
            lambda: (actions.log("Open Chrome", "open Google Chrome"), run_open_chrome(control)),
            "Open Google Chrome application",
            "Requires Chrome installed and in /Applications",
        ),
        DemoStep(
            "New Document",
            lambda: (
                actions.log("New Document", "open https://docs.new"),
                run_open_chrome(control, "https://docs.new"),
            ),
            "Open docs.new in Chrome to create a blank doc",
            "Uses docs.new shortcut to create a blank doc",
        ),
        DemoStep(
            "Type radiotracer list",
            lambda: (
                actions.log("Type radiotracer list", "type PSMA list"),
                run_type_radiotracers(agent, control),
            ),
            "Type the PSMA radiotracer list into the active document",
            "Types list into the active document using askui",
        ),
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
    )
