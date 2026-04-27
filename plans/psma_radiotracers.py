from __future__ import annotations

from askui import VisionAgent  # type: ignore

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import (
    DEFAULT_INSTRUCTIONS,
    run_extract_and_copy_18f,
    run_open_chrome,
    run_paste_into_excel,
    run_type_radiotracers,
)

PLAN_ID = "psma_radiotracers"
PLAN_TITLE = "PSMA radiotracer doc + Excel"


def build_plan(agent: VisionAgent, control: RunControl, actions: ActionSink) -> DemoPlan:
    steps = [
        DemoStep(
            "Open Chrome",
            lambda: (actions.log("Open Chrome", "open Google Chrome"), run_open_chrome(control)),
            "Open Google Chrome application",
            "Requires Chrome installed and in /Applications",
        ),
        DemoStep(
            "Open Google Drive",
            lambda: (
                actions.log("Open Google Drive", "open https://drive.google.com"),
                run_open_chrome(control, "https://drive.google.com"),
            ),
            "Launch Chrome to https://drive.google.com",
            "Assumes signed-in session in Chrome",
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
        DemoStep(
            "Extract 18F tracers",
            lambda: (
                actions.log("Extract 18F tracers", "askui.get + copy to clipboard"),
                run_extract_and_copy_18f(agent, control),
            ),
            "Read document text, filter entries containing '18F', copy to clipboard",
            "Uses askui.get to read from screen, filters entries with 18F, copies to clipboard",
        ),
        DemoStep(
            'Paste into "18F radiotracers" Excel',
            lambda: (
                actions.log('Paste into "18F radiotracers" Excel', "open Excel and paste"),
                run_paste_into_excel(agent, control),
            ),
            "Open Excel, paste clipboard into column A, save as '18F radiotracers'",
            "Opens Excel, pastes clipboard into rows, saves as 18F radiotracers",
        ),
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
    )
