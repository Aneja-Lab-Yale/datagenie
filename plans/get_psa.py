from __future__ import annotations

import json, re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
from askui import VisionAgent  # type: ignore
from paddleocr import PaddleOCR
from PIL import ImageDraw
from askui.tools.computer import Computer20250124Tool
from askui.utils.image_utils import draw_point_on_image, scale_coordinates

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.omniparser import parse_with_omniparser
from src.core.state_machine import RunControl
from plans.utils import (
    clipboard_epic_to_compact_json_and_copy_back,
    run_copy_mrn_by_index,
    run_finish_open_patient_chart,
    run_hotkeys_search,
    run_open_patient_chart,
    run_open_app,
    run_open_chrome,
    run_paste_json_by_index,
    run_paste_text_by_index,
)

PLAN_ID = "get_psa"
PLAN_TITLE = "Copy MRN and open Results tab in Hyperdrive"
_PADDLE_OCR = None


def _debug_results_tab_click(
    agent: VisionAgent,
    locator: str,
    actions: ActionSink,
    plan_id: str,
) -> None:
    raw_image = agent.tools.os.screenshot()
    computer_tool = Computer20250124Tool(agent_os=agent.tools.os)
    scaled_image = computer_tool(action="screenshot")

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_dir = Path("logs") / "debug_clicks"
    output_dir.mkdir(parents=True, exist_ok=True)

    scaled_path = output_dir / f"{plan_id}_scaled_{timestamp}.png"
    raw_path = output_dir / f"{plan_id}_raw_{timestamp}.png"
    scaled_image.save(scaled_path)
    raw_image.save(raw_path)

    try:
        scaled_point = agent.locate(locator, screenshot=scaled_image, model="tars")
    except Exception as exc:  # noqa: BLE001
        actions.log(
            "Open Results Review tab",
            f"debug screenshots (no match): {scaled_path.name}, {raw_path.name}",
            reason=str(exc),
        )
        raise

    raw_point = scale_coordinates(
        (scaled_point[0], scaled_point[1]),
        original_size=raw_image.size,
        target_size=scaled_image.size,
        inverse=True,
    )

    scaled_marked = draw_point_on_image(
        scaled_image, scaled_point[0], scaled_point[1], size=6
    )
    raw_marked = draw_point_on_image(
        raw_image, raw_point[0], raw_point[1], size=6
    )

    scaled_marked.save(scaled_path)
    raw_marked.save(raw_path)

    actions.log(
        "Open Results Review tab",
        f"debug screenshots: {scaled_path.name}, {raw_path.name}",
    )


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


def _screen_has_no_patients(agent: VisionAgent) -> bool:
    image = agent.tools.os.screenshot().convert("RGB")
    image_np = np.array(image)
    ocr = _get_paddle_ocr()
    result = ocr.ocr(image_np, cls=False) or []
    texts = []
    for line in result:
        if not line:
            continue
        for item in line:
            if len(item) > 1 and item[1]:
                texts.append(str(item[1][0]))
    joined = " ".join(texts).lower()
    return "no patients were found" in joined


def _save_omniparser_artifacts(
    plan_id: str,
    raw_image,
    annotated_image,
    elements: List[Dict[str, Any]],
) -> Tuple[Path, Path, Path, Path]:
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_dir = Path("logs") / "omniparser"
    output_dir.mkdir(parents=True, exist_ok=True)

    raw_path = output_dir / f"{plan_id}_raw_{timestamp}.png"
    annotated_path = output_dir / f"{plan_id}_omniparser_{timestamp}.png"
    elements_path = output_dir / f"{plan_id}_elements_{timestamp}.json"
    names_path = output_dir / f"{plan_id}_element_names_{timestamp}.txt"

    raw_image.save(raw_path)
    annotated_image.save(annotated_path)
    with elements_path.open("w", encoding="utf-8") as f:
        json.dump(elements, f, ensure_ascii=False, indent=2)
    with names_path.open("w", encoding="utf-8") as f:
        for idx, element in enumerate(elements):
            content = element.get("content")
            content_text = "" if content is None else str(content)
            f.write(f"{idx}: {content_text}\n")

    return raw_path, annotated_path, elements_path, names_path


def _save_paddle_ocr_artifacts(
    plan_id: str,
    raw_image,
    elements: List[Dict[str, Any]],
) -> Tuple[Path, Path, Path, Path]:
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_dir = Path("logs") / "paddle_ocr"
    output_dir.mkdir(parents=True, exist_ok=True)

    raw_path = output_dir / f"{plan_id}_raw_{timestamp}.png"
    annotated_path = output_dir / f"{plan_id}_paddle_ocr_{timestamp}.png"
    elements_path = output_dir / f"{plan_id}_elements_{timestamp}.json"
    names_path = output_dir / f"{plan_id}_element_names_{timestamp}.txt"

    raw_image.save(raw_path)
    annotated = raw_image.copy()
    draw = ImageDraw.Draw(annotated)
    width, height = raw_image.size
    for element in elements:
        bbox = element.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        x1 = int(bbox[0] * width)
        y1 = int(bbox[1] * height)
        x2 = int(bbox[2] * width)
        y2 = int(bbox[3] * height)
        draw.rectangle([x1, y1, x2, y2], outline="#22c55e", width=2)
    annotated.save(annotated_path)

    with elements_path.open("w", encoding="utf-8") as f:
        json.dump(elements, f, ensure_ascii=False, indent=2)
    with names_path.open("w", encoding="utf-8") as f:
        for idx, element in enumerate(elements):
            content = element.get("content")
            content_text = "" if content is None else str(content)
            f.write(f"{idx}: {content_text}\n")

    return raw_path, annotated_path, elements_path, names_path


def _ratio_bbox_to_pixels(
    bbox: List[float] | Tuple[float, float, float, float],
    size: Tuple[int, int],
) -> Tuple[float, float, float, float]:
    width, height = size
    x1, y1, x2, y2 = bbox
    return (x1 * width, y1 * height, x2 * width, y2 * height)


def _collect_prostate_matches(
    elements: List[Dict[str, Any]],
    size: Tuple[int, int],
) -> List[Dict[str, Any]]:
    matches: List[Dict[str, Any]] = []
    for element in elements:
        content = element.get("content")
        if not content:
            continue
        content_text = str(content).lower()
        if "prostate" not in content_text and "psa" not in content_text:
            continue
        bbox = element.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        px_bbox = _ratio_bbox_to_pixels(bbox, size)
        cx = (px_bbox[0] + px_bbox[2]) / 2
        cy = (px_bbox[1] + px_bbox[3]) / 2
        matches.append({"bbox": px_bbox, "center": (cx, cy), "element": element})
    return matches


def _pick_rightmost_highest(
    matches: List[Dict[str, Any]], width: int
) -> Dict[str, Any]:
    rightmost_x1 = max(match["bbox"][0] for match in matches)
    tolerance = max(2.0, width * 0.02)
    rightmost = [
        match for match in matches if rightmost_x1 - match["bbox"][0] <= tolerance
    ]
    return min(rightmost, key=lambda match: match["bbox"][1])


def _pick_lowest_aligned(
    matches: List[Dict[str, Any]],
    anchor: Dict[str, Any],
) -> Dict[str, Any]:
    anchor_bbox = anchor["bbox"]
    anchor_center_x = anchor["center"][0]
    x_tolerance = max(5.0, (anchor_bbox[2] - anchor_bbox[0]) * 0.5)
    aligned = [
        match
        for match in matches
        if abs(match["center"][0] - anchor_center_x) <= x_tolerance
    ]
    if not aligned:
        aligned = [anchor]
    return max(aligned, key=lambda match: match["bbox"][3])


def _shift_click(agent: VisionAgent, x: float, y: float) -> None:
    agent.tools.os.mouse_move(int(x), int(y))
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to key down shift',
        ],
        check=False,
    )
    time.sleep(0.05)
    agent.tools.os.click("left", 1)
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to key up shift',
        ],
        check=False,
    )


def _run_omniparser_prostate_selection(
    agent: VisionAgent,
    actions: ActionSink,
    plan_id: str,
    state: dict,
) -> None:
    raw_image = agent.tools.os.screenshot()
    parsed = parse_with_omniparser(raw_image)
    raw_path, annotated_path, elements_path, names_path = _save_omniparser_artifacts(
        plan_id,
        raw_image,
        parsed.annotated_image,
        parsed.elements,
    )
    actions.log(
        "Select prostate entries",
        (
            "omniparser outputs: "
            f"{raw_path.name}, {annotated_path.name}, {elements_path.name}, {names_path.name}"
        ),
    )

    matches = _collect_prostate_matches(parsed.elements, raw_image.size)
    if not matches:
        actions.log(
            "Select data entries",
            "No 'prostate' elements found; skipping selection for this patient.",
        )
        state["skip_paste"] = True
        return
    state["skip_paste"] = False

    width, _ = raw_image.size
    target = _pick_rightmost_highest(matches, width)
    target_x, target_y = target["center"]
    agent.tools.os.mouse_move(int(target_x), int(target_y))
    agent.tools.os.click("left", 1)

    lowest = _pick_lowest_aligned(matches, target)
    lowest_x, lowest_y = lowest["center"]
    _shift_click(agent, lowest_x, lowest_y)

    agent.tools.os.click("right", 1)
    agent.tools.os.mouse_move(int(lowest_x) + 2, int(lowest_y) + 2)
    agent.tools.os.click("left", 1)


def _paddle_ocr_elements(agent: VisionAgent) -> Tuple[List[Dict[str, Any]], Any]:
    raw_image = agent.tools.os.screenshot().convert("RGB")
    image_np = np.array(raw_image)
    ocr = _get_paddle_ocr()
    result = ocr.ocr(image_np, cls=False) or []
    width, height = raw_image.size
    elements: List[Dict[str, Any]] = []
    for line in result:
        if not line:
            continue
        for item in line:
            if not item or len(item) < 2:
                continue
            box = item[0]
            text = item[1][0] if item[1] else ""
            xs = [point[0] for point in box]
            ys = [point[1] for point in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            bbox_ratio = [x1 / width, y1 / height, x2 / width, y2 / height]
            elements.append({"bbox": bbox_ratio, "content": text})
    return elements, raw_image


def _run_paddleocr_selection(
    agent: VisionAgent,
    actions: ActionSink,
    plan_id: str,
    state: dict,
) -> None:
    elements, raw_image = _paddle_ocr_elements(agent)
    raw_path, annotated_path, elements_path, names_path = _save_paddle_ocr_artifacts(
        plan_id,
        raw_image,
        elements,
    )
    actions.log(
        "Select data entries",
        (
            "paddle ocr outputs: "
            f"{raw_path.name}, {annotated_path.name}, {elements_path.name}, {names_path.name}"
        ),
    )

    matches = _collect_prostate_matches(elements, raw_image.size)
    if not matches:
        actions.log(
            "Select data entries",
            "No 'prostate' elements found; skipping selection for this patient.",
        )
        state["skip_paste"] = True
        return
    state["skip_paste"] = False

    width, _ = raw_image.size
    target = _pick_rightmost_highest(matches, width)
    target_x, target_y = target["center"]
    agent.tools.os.mouse_move(int(target_x), int(target_y))
    agent.tools.os.click("left", 1)

    lowest = _pick_lowest_aligned(matches, target)
    lowest_x, lowest_y = lowest["center"]
    _shift_click(agent, lowest_x, lowest_y)

    agent.tools.os.click("right", 1)
    agent.tools.os.mouse_move(int(lowest_x) + 2, int(lowest_y) + 2)
    agent.tools.os.click("left", 1)


def _run_paste_epic_json(
    control: RunControl,
    state: dict,
    actions: ActionSink,
) -> None:
    if state.get("skip_paste"):
        actions.log(
            "Paste PSA JSON to sheet",
            "Skipped because no prostate/PSA data was found.",
        )
        return
    try:
        json_text = clipboard_epic_to_compact_json_and_copy_back()
    except ValueError as exc:
        actions.error(
            f"Error in step 'Paste PSA JSON to sheet': {exc}"
        )
        return
    run_open_chrome(control)
    run_paste_json_by_index(control, state, json_text)


def _run_check_dead(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    state: dict,
) -> None:
    if not _screen_has_no_patients(agent):
        actions.log("Check Dead", "No 'no patients were found' text; skipping.")
        return
    actions.log("Check Dead", "No patients found; marking as Dead.")
    agent.tools.os.mouse_move(555, 280)
    agent.tools.os.click("left", 1)
    agent.tools.os.mouse_move(555, 390)
    agent.tools.os.click("left", 1)
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events"\n'
            "key code 36\n"
            "delay 0.5\n"
            "key code 36\n"
            "delay 2\n"
            "key code 36\n"
            "delay 2\n"
            "key code 36\n"
            "end tell\n",
        ],
        check=False,
    )
    run_open_chrome(control)
    row = state["index"] + 1
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events"\n'
            'keystroke "g" using command down\n'
            "delay 0.2\n"
            'keystroke "a" using command down\n'
            "delay 0.2\n"
            f'keystroke "C{row}"\n'
            "key code 36\n"
            "delay 0.2\n"
            'keystroke "Dead"\n'
            "end tell\n",
        ],
        check=False,
    )
    run_open_app(control, "Hyperdrive")


def _find_last_visit_date(
    elements: List[Dict[str, Any]],
    size: Tuple[int, int],
) -> str | None:
    width, height = size
    anchors = []
    for element in elements:
        content = str(element.get("content") or "").lower()
        if "last visit" in content:
            bbox = element.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                continue
            anchors.append(_ratio_bbox_to_pixels(bbox, (width, height)))
    if not anchors:
        return None

    date_re = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
    candidates = []
    for element in elements:
        text = str(element.get("content") or "").strip()
        if not text:
            continue
        bbox = element.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        px = _ratio_bbox_to_pixels(bbox, (width, height))
        for anchor in anchors:
            if px[1] <= anchor[3]:
                continue
            overlap_width = max(0.0, min(px[2], anchor[2]) - max(px[0], anchor[0]))
            anchor_width = max(1.0, anchor[2] - anchor[0])
            overlap_ratio = overlap_width / anchor_width
            if overlap_ratio <= 0:
                continue
            match = date_re.search(text)
            has_date = 1 if match else 0
            candidates.append((has_date, overlap_ratio, px[1], text, match.group(0) if match else None))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
    _, _, _, text, date = candidates[0]
    return date or text


def _run_open_patient_chart(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    state: dict,
) -> None:
    run_open_patient_chart(control)
    elements, raw_image = _paddle_ocr_elements(agent)
    raw_path, annotated_path, elements_path, names_path = _save_paddle_ocr_artifacts(
        PLAN_ID,
        raw_image,
        elements,
    )
    actions.log(
        "Open Patient Chart",
        (
            "paddle ocr outputs: "
            f"{raw_path.name}, {annotated_path.name}, {elements_path.name}, {names_path.name}"
        ),
    )
    joined_text = " ".join(
        str(element.get("content") or "") for element in elements
    ).lower()
    is_dead = "no patients were found" in joined_text
    if is_dead:
        actions.log("Check Dead", "No patients found; marking as Dead.")
        agent.tools.os.mouse_move(555, 280)
        agent.tools.os.click("left", 1)
        agent.tools.os.mouse_move(555, 390)
        agent.tools.os.click("left", 1)
        subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events"\n'
                "key code 36\n"
                "delay 2\n"
                "end tell\n",
            ],
            check=False,
        )
    else:
        actions.log("Check Dead", "No 'no patients were found' text; skipping.")
    if is_dead:
        elements, raw_image = _paddle_ocr_elements(agent)
        raw_path, annotated_path, elements_path, names_path = _save_paddle_ocr_artifacts(
            PLAN_ID,
            raw_image,
            elements,
        )
        actions.log(
            "Open Patient Chart",
            (
                "paddle ocr outputs (post-dead): "
                f"{raw_path.name}, {annotated_path.name}, {elements_path.name}, {names_path.name}"
            ),
        )
    last_visit = _find_last_visit_date(elements, raw_image.size)
    if last_visit:
        run_open_chrome(control)
        run_paste_text_by_index(control, state, "F", last_visit)
    else:
        actions.log("Open Patient Chart", "No 'Last Visit' date found; skipping.")
    run_open_app(control, "Hyperdrive")
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events"\n'
            "key code 36\n"
            "delay 1\n"
            "key code 36\n"
            "delay 1\n"
            "key code 36\n"
            "end tell\n",
        ],
        check=False,
    )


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
        "patient_numbers": normalized_list,
        "patient_pos": 0,
    }
    if normalized_list:
        state["index"] = normalized_list[0]

    def should_continue() -> bool:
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
            "Open Patient Chart and Get Date of Last Contact",
            lambda: (
                actions.log("Open Patient Chart and Get Date of Last Contact", "open chart and check for deceased"),
                control.wait_until_resumed(),
                _run_open_patient_chart(agent, control, actions, state),
                control.checkpoint(),
            ),
            "Open chart, check for deceased, and capture Last Visit date",
            "Pastes Last Visit date into column F when available",
        ),
        # DemoStep(
        #     "Search MRN",
        #     lambda: (
        #         actions.log(
        #             "Search MRN",
        #             "Enter, Enter, 1s delay, Enter",
        #         ),
        #         run_finish_open_patient_chart(control),
        #     ),
        #     "Enter, Enter, 1s delay, Enter",
        #     "Finishes opening the chart after the initial search",
        # ),
        # DemoStep(
        #     "Open Results Review tab",
        #     lambda: (
        #         actions.log("Open Results Review tab", "click at (560, 160)"),
        #         control.wait_until_resumed(),
        #         agent.tools.os.mouse_move(560, 160),
        #         agent.tools.os.click("left", 1),
        #         control.checkpoint(),
        #     ),
        #     "Click Results Reviewtab near the top of the Hyperdrive window",
        #     "Looks for the button directly left of the Synopsis tab and to the right of the Review Flowsheets tab",
        # ),
        # DemoStep(
        #     "Search PSA in Results",
        #     lambda: (
        #         actions.log("Search PSA in Results", "click at (240, 260), type PSA, Enter x2"),
        #         control.wait_until_resumed(),
        #         agent.tools.os.mouse_move(240, 260),
        #         agent.tools.os.click("left", 1),
        #         subprocess.run(
        #             [
        #                 "osascript",
        #                 "-e",
        #                 'tell application "System Events"\n'
        #                 'keystroke "PSA"\n'
        #                 "key code 36\n"
        #                 "delay 0.5\n"
        #                 "key code 36\n"
        #                 "delay 0.5\n"
        #                 "key code 36\n"
        #                 "end tell\n",
        #             ],
        #             check=False,
        #         ),
        #         control.checkpoint(),
        #     ),
        #     "Click the search bar, type PSA, press Enter twice",
        #     "Uses a fixed coordinate click at (240, 260)",
        # ),
        # DemoStep(
        #     "Select data entries",
        #     lambda: (
        #         actions.log("Select data entries", "Paddle OCR screenshot and select data"),
        #         control.wait_until_resumed(),
        #         _run_paddleocr_selection(agent, actions, PLAN_ID, state),
        #         control.checkpoint(),
        #     ),
        #     "Run Paddle OCR on the Results view and select the data column range",
        #     "Saves raw and annotated screenshots plus parsed element names to logs",
        # ),
        # DemoStep(
        #     "Paste PSA JSON to sheet",
        #     lambda: (
        #         actions.log("Paste PSA JSON to sheet", "parse clipboard to JSON, paste into column B"),
        #         control.wait_until_resumed(),
        #         _run_paste_epic_json(control, state, actions),
        #         control.checkpoint(),
        #     ),
        #     "Convert Epic clipboard table to compact JSON and paste into column B",
        #     "Uses Command+G to jump to B(n+1) and paste in Chrome",
        # ),
    ]

    return DemoPlan(
        plan_id=PLAN_ID,
        title=PLAN_TITLE,
        steps=steps,
        loop=True,
        should_continue=should_continue,
        on_iteration_end=on_iteration_end,
    )
