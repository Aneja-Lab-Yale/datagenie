from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List

import numpy as np
from askui import VisionAgent  # type: ignore
from paddleocr import PaddleOCR

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import copy_to_clipboard, epic_table_clipboard_to_rows, run_open_app

PLAN_ID = "get_labs"
PLAN_TITLE = "Pull lab values from Hyperdrive into CSV JSON fields"

# Edit these defaults, or override them without changing code:
#   DATAGENIE_DATA_DIR=data/private
#   DATAGENIE_LABS_INPUT=data/private/psma_labs_mrns.csv
DATA_DIR = Path(os.getenv("DATAGENIE_DATA_DIR", "data/private"))
INPUT_CSV_PATH = Path(
    os.getenv("DATAGENIE_LABS_INPUT", str(DATA_DIR / "psma_labs_mrns.csv"))
)

RESULTS_REVIEW_X, RESULTS_REVIEW_Y = 570, 160
RESULTS_SEARCH_X, RESULTS_SEARCH_Y = 200, 260
DEAD_MSG_LEFT, DEAD_MSG_TOP = 130, 360
DEAD_MSG_RIGHT, DEAD_MSG_BOTTOM = 350, 380
NO_MATCH_LEFT, NO_MATCH_TOP = 190, 275
NO_MATCH_RIGHT, NO_MATCH_BOTTOM = 295, 295
FIRST_ROW_X, FIRST_ROW_Y = 450, 350
ROW_PICK_LEFT, ROW_PICK_TOP = 430, 345
ROW_PICK_RIGHT, ROW_PICK_BOTTOM = 580, 895
ACCIDENTAL_LAB_RED_LEFT, ACCIDENTAL_LAB_RED_TOP = 230, 185
ACCIDENTAL_LAB_RED_RIGHT, ACCIDENTAL_LAB_RED_BOTTOM = 255, 210

_PADDLE_OCR = None
_PAREN_RE = re.compile(r"\([^)]*\)")
_QUOTED_RE = re.compile(r'["\']([^"\']+)["\']')
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _get_paddle_ocr() -> PaddleOCR:
    global _PADDLE_OCR
    if _PADDLE_OCR is None:
        _PADDLE_OCR = PaddleOCR(
            lang="en",
            use_angle_cls=False,
            use_gpu=False,
            show_log=False,
        )
    return _PADDLE_OCR


def _load_rows() -> tuple[list[dict[str, str]], list[str]]:
    if not INPUT_CSV_PATH.exists():
        raise FileNotFoundError(f"Input CSV not found: {INPUT_CSV_PATH}")
    with INPUT_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = [dict(row) for row in reader]
        fieldnames = list(reader.fieldnames or [])
    if "MRN" not in fieldnames:
        raise ValueError(f"CSV is missing required column 'MRN': {INPUT_CSV_PATH}")
    return rows, fieldnames


def _write_rows(state: dict) -> None:
    with INPUT_CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=state["fieldnames"])
        writer.writeheader()
        writer.writerows(state["rows"])


def _ocr_text_in_rect(
    agent: VisionAgent,
    left: int,
    top: int,
    right: int,
    bottom: int,
) -> str:
    image = agent.tools.os.screenshot().convert("RGB")
    region = image.crop((left, top, right + 1, bottom + 1))
    result = _get_paddle_ocr().ocr(np.array(region), cls=False) or []
    texts: list[str] = []
    for line in result:
        if not line:
            continue
        for item in line:
            if len(item) > 1 and item[1]:
                texts.append(str(item[1][0]))
    return " ".join(texts).strip().lower()


def _has_red_in_rect(
    agent: VisionAgent,
    left: int,
    top: int,
    right: int,
    bottom: int,
) -> bool:
    image = agent.tools.os.screenshot().convert("RGB")
    region = image.crop((left, top, right + 1, bottom + 1))
    for r, g, b in region.getdata():
        if r >= 120 and (r - g) >= 35 and (r - b) >= 35:
            return True
    return False


def _open_patient_from_mrn(control: RunControl) -> None:
    control.wait_until_resumed()
    script = (
        'tell application "System Events"\n'
        'keystroke "4" using control down\n'
        "delay 1\n"
        'keystroke "v" using command down\n'
        "delay 1\n"
        "key code 36\n"
        "delay 0.3\n"
        "key code 36\n"
        "delay 1.5\n"
        "key code 36\n"
        "delay 1.5\n"
        "end tell\n"
    )
    subprocess.run(["osascript", "-e", script], check=False)
    control.checkpoint()


def _mark_dead(agent: VisionAgent, actions: ActionSink) -> None:
    actions.log("Check Dead", "No patients found; marking as Dead.")
    agent.tools.os.mouse_move(555, 280)
    time.sleep(1)
    agent.tools.os.click("left", 1)
    time.sleep(0.5)
    agent.tools.os.mouse_move(555, 390)
    time.sleep(1)
    agent.tools.os.click("left", 1)
    time.sleep(0.5)
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events"\n'
            "key code 36\n"
            "delay 1.5\n"
            "key code 36\n"
            "delay 1.5\n"
            "key code 36\n"
            "delay 1.5\n"
            "key code 36\n"
            "delay 1.5\n"
            "end tell\n",
        ],
        check=False,
    )


def _click_results_review(agent: VisionAgent, control: RunControl) -> None:
    control.wait_until_resumed()
    agent.tools.os.mouse_move(RESULTS_REVIEW_X, RESULTS_REVIEW_Y)
    time.sleep(1)
    agent.tools.os.click("left", 1)
    time.sleep(0.5)
    control.checkpoint()


def _run_check_dead(agent: VisionAgent, actions: ActionSink) -> None:
    try:
        dead_text = _ocr_text_in_rect(
            agent,
            DEAD_MSG_LEFT,
            DEAD_MSG_TOP,
            DEAD_MSG_RIGHT,
            DEAD_MSG_BOTTOM,
        )
    except Exception as exc:  # noqa: BLE001
        actions.log("Check Dead", f"OCR failed ({exc}); continuing without dead mark.")
        return
    if "no patients were found" in dead_text:
        _mark_dead(agent, actions)
        return
    actions.log("Check Dead", "Patient found; continuing")


def _search_for_lab(
    agent: VisionAgent,
    control: RunControl,
    search_text: str,
) -> None:
    control.wait_until_resumed()
    agent.tools.os.mouse_move(RESULTS_SEARCH_X, RESULTS_SEARCH_Y)
    agent.tools.os.click("left", 1)
    copy_to_clipboard(search_text)
    script = (
        'tell application "System Events"\n'
        "delay 0.2\n"
        'keystroke "a" using command down\n'
        "delay 0.3\n"
        'keystroke "v" using command down\n'
        "delay 0.75\n"
        "key code 36\n"
        "delay 1\n"
        "key code 36\n"
        "end tell\n"
    )
    subprocess.run(["osascript", "-e", script], check=False)
    control.checkpoint()


def _find_lowest_leftmost_black_point(agent: VisionAgent) -> tuple[int, int]:
    image = agent.tools.os.screenshot().convert("RGB")
    region = image.crop((ROW_PICK_LEFT, ROW_PICK_TOP, ROW_PICK_RIGHT + 1, ROW_PICK_BOTTOM + 1))
    pixels = np.array(region)
    black = np.where(
        (pixels[:, :, 0] <= 40)
        & (pixels[:, :, 1] <= 40)
        & (pixels[:, :, 2] <= 40)
    )
    if black[0].size == 0:
        return (ROW_PICK_LEFT, ROW_PICK_BOTTOM)

    ys = black[0]
    xs = black[1]
    max_y = int(ys.max())
    x_candidates = xs[ys == max_y]
    min_x = int(x_candidates.min()) if x_candidates.size else 0
    return (ROW_PICK_LEFT + min_x, ROW_PICK_TOP + max_y)


def _copy_rows_from_results(
    agent: VisionAgent,
    control: RunControl,
) -> str:
    control.wait_until_resumed()
    agent.tools.os.mouse_move(FIRST_ROW_X, FIRST_ROW_Y)
    agent.tools.os.click("left", 1)
    time.sleep(1)

    target_x, target_y = _find_lowest_leftmost_black_point(agent)
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to key down shift',
        ],
        check=False,
    )
    time.sleep(0.5)
    agent.tools.os.mouse_move(target_x, target_y)
    agent.tools.os.click("left", 1)
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to key up shift',
        ],
        check=False,
    )

    time.sleep(0.05)
    agent.tools.os.mouse_move(target_x, target_y)
    time.sleep(0.5)
    agent.tools.os.click("right", 1)
    time.sleep(0.05)
    agent.tools.os.mouse_move(target_x + 10, target_y + 10)
    time.sleep(2.5)
    agent.tools.os.click("left", 1)
    time.sleep(0.3)

    result = subprocess.run(["pbpaste"], capture_output=True, text=True, check=False)
    control.checkpoint()
    return (result.stdout or "").strip()


def _column_search_name(column_name: str) -> str:
    return _PAREN_RE.sub("", column_name).strip()


def _normalize_match_text(text: str) -> str:
    return _NON_ALNUM_RE.sub("", (text or "").strip().lower())


def _column_exclusions(column_name: str) -> list[str]:
    lowered = column_name.lower()
    if "exclude" not in lowered:
        return []
    quoted = [term.strip().lower() for term in _QUOTED_RE.findall(column_name) if term.strip()]
    if quoted:
        return quoted
    raw = lowered.split("exclude", 1)[1]
    return [part.strip().strip("() ").strip('"').strip("'") for part in raw.split("or") if part.strip()]


def _clipboard_rows_to_filtered_json(
    clipboard_text: str,
    column_name: str,
) -> str:
    if not clipboard_text:
        raise ValueError("Clipboard was empty after copy rows action.")
    copy_to_clipboard(clipboard_text)
    rows = epic_table_clipboard_to_rows()
    required_name = _normalize_match_text(_column_search_name(column_name))
    exclusions = [term for term in _column_exclusions(column_name) if term]
    exclusions_normalized = [_normalize_match_text(term) for term in exclusions]

    filtered = []
    for row in rows:
        raw_name = str(row.get("name") or "").strip()
        if not raw_name:
            continue
        name_lower = raw_name.lower()
        name_normalized = _normalize_match_text(raw_name)

        # Always require the base CSV lab name to appear in the parsed row name.
        if required_name and required_name not in name_normalized:
            continue

        # Then apply explicit exclusion terms from parentheticals.
        excluded = False
        for raw_term, normalized_term in zip(exclusions, exclusions_normalized, strict=False):
            if raw_term.lower() in name_lower:
                excluded = True
                break
            if normalized_term and normalized_term in name_normalized:
                excluded = True
                break
        if excluded:
            continue

        filtered.append(row)

    rows = filtered
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def _select_current_mrn(state: dict, control: RunControl, actions: ActionSink) -> None:
    control.wait_until_resumed()
    if not state.get("hyperdrive_focused_once"):
        actions.log("Focus Hyperdrive Once", "open Hyperdrive before processing starts")
        run_open_app(control, "Hyperdrive")
        control.sleep_with_checks(1.0)
        state["hyperdrive_focused_once"] = True

    positions: list[int] = state["positions"]
    patient_pos = state["patient_pos"]
    if patient_pos >= len(positions):
        state["force_stop"] = True
        state["current_mrn"] = ""
        return
    row_index = positions[patient_pos]
    state["index"] = row_index
    mrn = (state["rows"][row_index].get("MRN") or "").strip()
    state["current_mrn"] = mrn
    if mrn:
        copy_to_clipboard(mrn)
    control.checkpoint()


def _pull_labs_for_current_patient(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    state: dict,
) -> None:
    control.wait_until_resumed()
    row_index = state["index"]
    row = state["rows"][row_index]
    for column_name in state["lab_columns"]:
        control.wait_until_resumed()
        search_name = _column_search_name(column_name)
        if not search_name:
            continue
        actions.log("Search Lab", f'MRN {state["current_mrn"]}: searching "{search_name}"')
        _search_for_lab(agent, control, search_name)

        no_match_text = _ocr_text_in_rect(
            agent,
            NO_MATCH_LEFT,
            NO_MATCH_TOP,
            NO_MATCH_RIGHT,
            NO_MATCH_BOTTOM,
        )
        if "no match found" in no_match_text:
            actions.log("Search Lab", f'No match found for "{search_name}"')
            continue

        control.sleep_with_checks(0.5)
        if _has_red_in_rect(
            agent,
            ACCIDENTAL_LAB_RED_LEFT,
            ACCIDENTAL_LAB_RED_TOP,
            ACCIDENTAL_LAB_RED_RIGHT,
            ACCIDENTAL_LAB_RED_BOTTOM,
        ):
            actions.log("Search Lab", "Detected red indicator; closing accidentally opened lab window")
            agent.tools.os.mouse_move(1230, 750)
            control.sleep_with_checks(0.3)
            agent.tools.os.click("left", 1)
            control.sleep_with_checks(0.5)

        clipboard_text = _copy_rows_from_results(agent, control)
        try:
            compact_json = _clipboard_rows_to_filtered_json(clipboard_text, column_name)
        except ValueError as exc:
            actions.log("Copy Lab Rows", f'Failed for "{search_name}": {exc}')
            continue

        row[column_name] = compact_json
        _write_rows(state)
        actions.log("Write CSV", f'Updated row {row_index + 2} column "{column_name}"')
    control.checkpoint()


def build_plan(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    start_on_patient_num: int = 1,
    patient_numbers: List[int] | None = None,
) -> DemoPlan:
    rows, fieldnames = _load_rows()
    lab_columns = [name for name in fieldnames if name != "MRN"]

    requested_positions = [num - 1 for num in (patient_numbers or []) if num > 0]
    if requested_positions:
        positions = [i for i in requested_positions if 0 <= i < len(rows)]
    else:
        start_idx = max(start_on_patient_num - 1, 0)
        positions = list(range(start_idx, len(rows)))

    positions = [i for i in positions if (rows[i].get("MRN") or "").strip()]

    state = {
        "rows": rows,
        "fieldnames": fieldnames,
        "lab_columns": lab_columns,
        "positions": positions,
        "patient_pos": 0,
        "index": positions[0] if positions else 0,
        "current_mrn": "",
        "force_stop": False,
        "hyperdrive_focused_once": False,
    }

    def should_continue() -> bool:
        if state["force_stop"]:
            return False
        return state["patient_pos"] < len(state["positions"])

    def on_iteration_end(_: int) -> None:
        state["patient_pos"] += 1
        if state["patient_pos"] < len(state["positions"]):
            state["index"] = state["positions"][state["patient_pos"]]

    def patient_progress() -> tuple[int, int]:
        total_positions = len(state["positions"])
        if total_positions <= 0:
            return (0, 0)
        current = min(state["patient_pos"] + 1, total_positions)
        return (current, total_positions)

    steps = [
        DemoStep(
            "Select MRN From CSV",
            lambda: (
                actions.log("Select MRN From CSV", f"Select row {state['patient_pos'] + 1} from {INPUT_CSV_PATH}"),
                _select_current_mrn(state, control, actions),
            ),
            "Copy current MRN from CSV row into clipboard",
            f"Reads MRN values from {INPUT_CSV_PATH}",
        ),
        DemoStep(
            "Open Patient",
            lambda: (
                actions.log("Open Patient", "Control+4, paste MRN, Enter (0.3s), Enter (2s)"),
                _open_patient_from_mrn(control),
            ),
            "Use Control+4 search and open patient by MRN",
            "Matches requested Enter timing while opening the chart.",
        ),
        DemoStep(
            "Check Dead",
            lambda: (
                actions.log("Check Dead", "OCR inside dead-check rectangle"),
                _run_check_dead(agent, actions),
            ),
            "Check dead-status text in the requested rectangle",
            "Runs the provided dead-patient click sequence when text is detected.",
        ),
        DemoStep(
            "Open Results Review",
            lambda: (
                actions.log("Open Results Review", f"click at ({RESULTS_REVIEW_X}, {RESULTS_REVIEW_Y})"),
                _click_results_review(agent, control),
            ),
            "Open the Results Review tab",
            "Always runs after dead-check per requested flow.",
        ),
        DemoStep(
            "Pull Labs For Row",
            lambda: (
                actions.log("Pull Labs For Row", "Search each non-MRN column and write compact JSON"),
                _pull_labs_for_current_patient(agent, control, actions, state),
            ),
            "Loop through all lab columns, copy rows, filter exclusions, write to CSV",
            "Writes the CSV after each successful lab JSON write.",
        ),
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
        loop=True,
        should_continue=should_continue,
        on_iteration_end=on_iteration_end,
        patient_progress=patient_progress,
    )
