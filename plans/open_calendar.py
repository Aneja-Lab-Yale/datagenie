from __future__ import annotations

import time
from pathlib import Path

from askui import VisionAgent  # type: ignore
from askui.tools.computer import Computer20250124Tool

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl

PLAN_ID = "open_calendar"
PLAN_TITLE = "Open Calendar app"


def _debug_act_screenshots(agent: VisionAgent, actions: ActionSink) -> None:
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_dir = Path("logs") / "debug_clicks"
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / f"{PLAN_ID}_raw_{timestamp}.png"
    scaled_path = output_dir / f"{PLAN_ID}_scaled_{timestamp}.png"

    try:
        raw_image = agent.tools.os.screenshot()
    except Exception as exc:  # noqa: BLE001
        actions.log(
            "Open Calendar",
            "debug raw screenshot failed",
            reason=str(exc),
        )
        return

    try:
        computer_tool = Computer20250124Tool(agent_os=agent.tools.os)
        scaled_image = computer_tool(action="screenshot")
    except Exception as exc:  # noqa: BLE001
        actions.log(
            "Open Calendar",
            "debug scaled screenshot failed",
            reason=str(exc),
        )
        return

    raw_image.save(raw_path)
    scaled_image.save(scaled_path)

    actions.log(
        "Open Calendar",
        f"debug screenshots: {scaled_path.name}, {raw_path.name}",
    )


def build_plan(agent: VisionAgent, control: RunControl, actions: ActionSink) -> DemoPlan:
    steps = [
        DemoStep(
            "Open Calendar",
            lambda: (
                actions.log("Open Calendar", "agent.act open Calendar"),
                _debug_act_screenshots(agent, actions),
                control.wait_until_resumed(),
                agent.act("Open the Calendar app by clicking the icon which is red and white with the number 10 in the bottom toolbar.", model="tars"),
                control.checkpoint(),
            ),
            "Open the Calendar app",
            "Uses agent.act to open Calendar",
        )
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
    )
