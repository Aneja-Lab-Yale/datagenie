from __future__ import annotations

import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import List

from askui import VisionAgent  # type: ignore

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import copy_to_clipboard, run_open_app, run_open_chrome

PLAN_ID = "retrieve_from_archive"
PLAN_TITLE = "Copy MRN from Chrome and retrieve studies from Visage archive"

# Placeholder coordinates. Replace with real values.
ID_BOX_X, ID_BOX_Y = 150, 300
FIRST_PATIENT_X, FIRST_PATIENT_Y = 400, 420
RETRIEVE_ARCHIVE_X, RETRIEVE_ARCHIVE_Y = 400, 600
CLOSE_WINDOW_X, CLOSE_WINDOW_Y = 1140, 340


def _copy_current_cell() -> str:
    script = (
        'tell application "System Events"\n'
        'keystroke "c" using command down\n'
        "end tell\n"
    )
    subprocess.run(["osascript", "-e", script], check=False)
    result = subprocess.run(["pbpaste"], capture_output=True, text=True, check=False)
    return (result.stdout or "").strip()


def _copy_mrn_from_column_a(control: RunControl, state: dict) -> None:
    def _copy_once(index: int) -> str:
        row = index + 1
        script = (
            'tell application "System Events"\n'
            'keystroke "g" using command down\n'
            "delay 2\n"
            'keystroke "a" using command down\n'
            "delay 0.3\n"
            f'keystroke "A{row}"\n'
            "delay 0.3\n"
            "key code 36\n"
            "delay 1\n"
            'keystroke "c" using command down\n'
            "end tell\n"
        )
        subprocess.run(["osascript", "-e", script], check=False)
        return _copy_current_cell()

    control.wait_until_resumed()
    mrn = _copy_once(state["index"])
    if not mrn:
        time.sleep(1)
        mrn = _copy_current_cell()
        if not mrn:
            time.sleep(1)
            mrn = _copy_once(state["index"])
            if not mrn:
                # state["last_mrn"] = mrn
                # state["force_stop"] = True
                # copy_to_clipboard(mrn)
                # print(
                #     "Stopping loop: copied text is empty after retries "
                #     "(waited 1s, then 10s)."
                # )
                # control.checkpoint()
                return

    if not mrn.upper().startswith("MR"):
        time.sleep(2)  # Wait a moment and try again, in case of clipboard lag
        retry_text = _copy_current_cell()
        if "MR" in retry_text.upper():
            mrn = retry_text
        else:
            # state["last_mrn"] = ""
            # state["force_stop"] = True
            # copy_to_clipboard(retry_text)
            # print(
            #     "Stopping loop: copied text is invalid after retry "
            #     f"(expected prefix/contain 'MR'). Copied text: {retry_text!r}"
            # )
            # control.checkpoint()
            return

    row = state["index"] + 1
    state["last_mrn"] = mrn
    copy_to_clipboard(mrn)
    print(f"Copied MRN from A{row} to clipboard: {mrn}")
    control.checkpoint()


def _paste_mrn_and_search() -> None:
    script = (
        'tell application "System Events"\n'
        'keystroke "v" using command down\n'
        "delay 0.2\n"
        "key code 36\n"
        "end tell\n"
    )
    subprocess.run(["osascript", "-e", script], check=False)


def _maybe_retrieve_from_archive(
    agent: VisionAgent,
    control: RunControl,
) -> None:
    control.wait_until_resumed()
    agent.tools.os.mouse_move(FIRST_PATIENT_X, FIRST_PATIENT_Y)
    agent.tools.os.click("left", 1)

    subprocess.run(
        ["osascript", "-e", 'tell application "System Events" to keystroke "a" using command down'],
        check=False,
    )

    agent.tools.os.mouse_move(RETRIEVE_ARCHIVE_X, RETRIEVE_ARCHIVE_Y)
    agent.tools.os.click("left", 1)

    agent.tools.os.mouse_move(CLOSE_WINDOW_X, CLOSE_WINDOW_Y)
    agent.tools.os.click("left", 1)
    control.checkpoint()


def _maybe_save_progress_screenshot(
    agent: VisionAgent,
    actions: ActionSink,
    state: dict,
) -> None:
    patient_num = state["index"] + 1
    if patient_num % 50 != 0:
        return

    try:
        image = agent.tools.os.screenshot().convert("RGB")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = Path("logs") / f"patient_{patient_num}_{timestamp}.png"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(output_path)
        actions.log("Progress Screenshot", f"Saved screenshot: {output_path}")
    except Exception as exc:  # noqa: BLE001
        actions.log("Progress Screenshot", f"Failed to save screenshot: {exc}")


def build_plan(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    start_on_patient_num: int = 1,
    patient_numbers: List[int] | None = None,
) -> DemoPlan:
    normalized_list = [num for num in (patient_numbers or []) if num > 0]
    state = {
        "index": max(start_on_patient_num, 1),
        "last_mrn": None,
        "force_stop": False,
        "patient_numbers": normalized_list,
        "patient_pos": 0,
    }
    if normalized_list:
        state["index"] = normalized_list[0]

    def should_continue() -> bool:
        if state["force_stop"]:
            return False
        if state["patient_numbers"]:
            return state["patient_pos"] < len(state["patient_numbers"])
        return state["last_mrn"] is None or state["last_mrn"] != ""

    def on_iteration_end(_: int) -> None:
        if state["last_mrn"]:
            if state["patient_numbers"]:
                state["patient_pos"] += 1
                if state["patient_pos"] < len(state["patient_numbers"]):
                    state["index"] = state["patient_numbers"][state["patient_pos"]]
            else:
                state["index"] += 1

    steps = [
        DemoStep(
            "Focus Chrome",
            lambda: (actions.log("Focus Chrome", "open Google Chrome"), run_open_chrome(control)),
            "Open Google Chrome from the dock",
            "Assumes Chrome is open and visible on the dock",
        ),
        DemoStep(
            "Copy MRN from row A",
            lambda: (
                actions.log(
                    "Copy MRN from row A",
                    f'Command+G, Command+A, "A{state["index"] + 1}", Enter, Command+C',
                ),
                _copy_mrn_from_column_a(control, state),
            ),
            "Command+G, Command+A, A(n+1), Enter, Command+C",
            "Assumes the spreadsheet is focused in Chrome",
        ),
        DemoStep(
            "Focus Visage",
            lambda: (
                actions.log("Focus Visage", "open Visage"),
                run_open_app(control, "Visage"),
            ),
            "Open Visage from the dock",
            "Assumes Visage is open and visible on the dock",
        ),
        DemoStep(
            "Search MRN in Visage",
            lambda: (
                actions.log(
                    "Search MRN in Visage",
                    f"triple-click ID box at ({ID_BOX_X}, {ID_BOX_Y}), paste MRN, press Enter",
                ),
                control.wait_until_resumed(),
                agent.tools.os.mouse_move(ID_BOX_X, ID_BOX_Y),
                time.sleep(0.1),
                agent.tools.os.click("left", 3),
                _paste_mrn_and_search(),
                control.checkpoint(),
            ),
            "Triple-click ID field, paste MRN, press Enter",
            "Uses placeholder coordinates for the ID box",
        ),
        DemoStep(
            "Retrieve From Archive If Available",
            lambda: (
                _maybe_save_progress_screenshot(agent, actions, state),
                actions.log("Retrieve From Archive If Available", "select first patient and retrieve from archive"),
                _maybe_retrieve_from_archive(agent, control),
            ),
            "Select first patient and execute retrieval flow",
            "Uses placeholder coordinates for patient selection, retrieve button, and close button",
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
