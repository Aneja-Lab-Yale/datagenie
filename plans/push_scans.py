from __future__ import annotations

"""
Plan to push scans for a list of MRNs from a CSV file. For each MRN, the plan will:
1. Copy the MRN from the CSV and search for it in Visage.
2. Check for the presence of green indicators to determine if scans are available or if retrieval from archive is needed.
3. If scans are available, copy the study info and execute the push workflow.
4. Update the status CSV with the results of each attempt.

To use this plan, ensure the input CSV is formatted with a column named "MRN" and adjust the placeholder coordinates to match the Visage interface on your screen. The plan will create/update a status CSV to track progress and a pulled info CSV to store details of successfully pushed scans.

To run this code, first log in to Visage, check the "PT" modality box (or whatever modality is appropriate for your scans), and drag the Visage window to fill the entire screen (but not maximized/full screen) on the primary monitor.

Make a spreadsheet with a column named "MRN" containing the MRNs of the patients you want to process, and save it as a CSV file in the same directory as this code. Update the INPUT_CSV_PATH variable to point to your CSV file.

Then call:
python -m src.app --plan push_scans

To push only scans that are still marked as not pushed in the existing status CSV, call:
python -m src.app --plan push_scans --push-non-pushed-only

To push only scans that are non-pushed and not marked as invalid/no scans, call:
python -m src.app --plan push_scans --push-valid-non-pushed-only

To repull only patients whose pulled-info CSV has a PatientName value starting with MR plus digits, call:
python -m src.app --plan push_scans --repull-mr-patientname-only

If you interrupt the plan, it will save the current progress to the status CSV. When you restart the plan, it will read from the status CSV and skip any MRNs that were already attempted, allowing you to continue from where you left off.
However, if you'd like to rerun from the start, simply delete the pull status and pulled info CSV files before restarting the plan.
"""

import csv
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import List

from askui import VisionAgent  # type: ignore

from src.core.logging import ActionSink
from src.core.models import DemoPlan, DemoStep
from src.core.state_machine import RunControl
from plans.utils import copy_to_clipboard

PLAN_ID = "push_scans"
PLAN_TITLE = "Push scans from CSV MRN list in Visage"

# Edit these defaults, or override them without changing code:
#   DATAGENIE_DATA_DIR=data/private
#   DATAGENIE_SCANS_INPUT=data/private/dotatate_scans_mrns.csv
DATA_DIR = Path(os.getenv("DATAGENIE_DATA_DIR", "data/private"))
INPUT_CSV_PATH = Path(
    os.getenv("DATAGENIE_SCANS_INPUT", str(DATA_DIR / "dotatate_scans_mrns.csv"))
)
STATUS_CSV_PATH = INPUT_CSV_PATH.with_name(
    INPUT_CSV_PATH.stem + "_pull_status.csv"
)
PULLED_INFO_CSV_PATH = INPUT_CSV_PATH.with_name(
    INPUT_CSV_PATH.stem + "_pulled_info.csv"
)
REPULL_PATIENT_NAME_PATTERN = re.compile(r"^MR\d+")

PULLED_INFO_HEADER = [
    "Patient Row Number",
    "PatientName",
    "StudyDate",
    "StudyDescription",
    "Modality",
    "3D",
    "StudyInstanceUID",
    "PatientBirthDate",
    "PatientID",
    "AccessionNumber",
    "NumberOfImagesInStudy",
    "InstitutionName",
    "StudyInsertionDate",
    "Interpretation",
    "PatientIndex",
]

# Coordinates for Visage interface elements. These are placeholders and should be updated to match the actual screen layout.
ID_BOX_X, ID_BOX_Y = 150, 300
FIRST_PATIENT_X, FIRST_PATIENT_Y = 400, 420
RETRIEVE_ARCHIVE_X, RETRIEVE_ARCHIVE_Y = 400, 600
CLOSE_WINDOW_X, CLOSE_WINDOW_Y = 1140, 340
SCAN_INDICATOR_LEFT, SCAN_INDICATOR_TOP = 920, 215
SCAN_INDICATOR_RIGHT, SCAN_INDICATOR_BOTTOM = 965, 230
ARCHIVE_INDICATOR_LEFT, ARCHIVE_INDICATOR_TOP = 360, 333
ARCHIVE_INDICATOR_RIGHT, ARCHIVE_INDICATOR_BOTTOM = 380, 355
COPY_FIRST_PATIENT_X, COPY_FIRST_PATIENT_Y = 300, 225
COPY_MENU_ITEM_X, COPY_MENU_ITEM_Y = 325, 530
COPY_ALL_STUDIES_X, COPY_ALL_STUDIES_Y = 550, 540
DICOM_QUICK_SEND_X, DICOM_QUICK_SEND_Y = 320, 480


def _load_status_rows(push_non_pushed_only: bool = False) -> tuple[list[dict[str, str]], list[str]]:
    source_path = STATUS_CSV_PATH if push_non_pushed_only else INPUT_CSV_PATH
    if not source_path.exists():
        if push_non_pushed_only:
            raise FileNotFoundError(
                f"Status CSV not found for --push-non-pushed-only: {source_path}"
            )
        raise FileNotFoundError(f"Input CSV not found: {source_path}")

    with source_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = [dict(row) for row in reader]
        input_fieldnames = list(reader.fieldnames or [])

    if "MRN" not in input_fieldnames:
        raise ValueError(f"CSV is missing required column 'MRN': {source_path}")

    fieldnames = list(input_fieldnames)
    if "Pull Status" not in fieldnames:
        fieldnames.append("Pull Status")
    if "StudyInfo" not in fieldnames:
        fieldnames.append("StudyInfo")
    if "Scan(s) Pushed" not in fieldnames:
        fieldnames.append("Scan(s) Pushed")
    if "Insertion Date" not in fieldnames:
        fieldnames.append("Insertion Date")
    if "Archive Status" not in fieldnames:
        fieldnames.append("Archive Status")
    if "Number of Scans" not in fieldnames:
        fieldnames.append("Number of Scans")

    status_rows: list[dict[str, str]] = []
    for row in rows:
        output_row = {name: row.get(name, "") for name in input_fieldnames}
        output_row["Pull Status"] = row.get("Pull Status", "")
        output_row["StudyInfo"] = row.get("StudyInfo", "Not Copied")
        output_row["Scan(s) Pushed"] = row.get("Scan(s) Pushed", "False")
        output_row["Insertion Date"] = row.get("Insertion Date", "Not Inserted")
        output_row["Archive Status"] = row.get("Archive Status", "False")
        output_row["Number of Scans"] = row.get("Number of Scans", "0")
        status_rows.append(output_row)

    if not push_non_pushed_only and STATUS_CSV_PATH.exists():
        try:
            with STATUS_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
                existing = list(csv.DictReader(f))
            if len(existing) == len(status_rows):
                for i, existing_row in enumerate(existing):
                    status_rows[i]["Pull Status"] = existing_row.get("Pull Status", "")
                    status_rows[i]["StudyInfo"] = existing_row.get("StudyInfo", "Not Copied")
                    status_rows[i]["Scan(s) Pushed"] = existing_row.get("Scan(s) Pushed", "False")
                    status_rows[i]["Insertion Date"] = existing_row.get("Insertion Date", "Not Inserted")
                    status_rows[i]["Archive Status"] = existing_row.get("Archive Status", "False")
                    status_rows[i]["Number of Scans"] = existing_row.get("Number of Scans", "0")
        except Exception:
            pass

    return status_rows, fieldnames


def _write_status_csv(state: dict) -> None:
    STATUS_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with STATUS_CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=state["fieldnames"])
        writer.writeheader()
        writer.writerows(state["rows"])


def _select_current_mrn(state: dict, control: RunControl) -> None:
    control.wait_until_resumed()

    positions: list[int] = state["positions"]
    patient_pos = state["patient_pos"]
    if patient_pos >= len(positions):
        state["force_stop"] = True
        state["last_mrn"] = ""
        return

    row_index = positions[patient_pos]
    state["index"] = row_index
    mrn = (state["rows"][row_index].get("MRN") or "").strip()

    if not mrn:
        state["force_stop"] = True
        state["last_mrn"] = ""
        print(f"Stopping loop: empty MRN at CSV row {row_index + 2}")
        control.checkpoint()
        return

    state["current_mrn"] = mrn
    state["last_mrn"] = mrn
    copy_to_clipboard(mrn)
    print(f"Copied MRN from CSV row {row_index + 2} to clipboard: {mrn}")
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


def _select_all_studies() -> None:
    subprocess.run(
        ["osascript", "-e", 'tell application "System Events" to keystroke "a" using command down'],
        check=False,
    )


def _read_clipboard_text() -> str:
    result = subprocess.run(["pbpaste"], capture_output=True, text=True, check=False)
    return (result.stdout or "").strip()


def _ensure_pulled_info_csv_exists() -> None:
    if PULLED_INFO_CSV_PATH.exists():
        return
    PULLED_INFO_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with PULLED_INFO_CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(PULLED_INFO_HEADER)


def _existing_pulled_row_numbers() -> set[int]:
    if not PULLED_INFO_CSV_PATH.exists():
        return set()

    existing: set[int] = set()
    try:
        with PULLED_INFO_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames and "Patient Row Number" in reader.fieldnames:
                for row in reader:
                    raw = (row.get("Patient Row Number") or "").strip()
                    if raw.isdigit():
                        existing.add(int(raw))
                return existing
    except Exception:
        return set()

    return existing


def _load_repull_positions_from_pulled_info(total_rows: int) -> list[int]:
    if not PULLED_INFO_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Pulled info CSV not found for --repull-mr-patientname-only: {PULLED_INFO_CSV_PATH}"
        )

    positions: list[int] = []
    seen: set[int] = set()
    with PULLED_INFO_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 2:
                continue
            patient_row_number = (row[0] or "").strip()
            patient_name = (row[1] or "").strip()
            if not patient_row_number.isdigit():
                continue
            if not REPULL_PATIENT_NAME_PATTERN.match(patient_name):
                continue
            position = int(patient_row_number) - 2
            if position < 0 or position >= total_rows or position in seen:
                continue
            seen.add(position)
            positions.append(position)
    return positions


def _replace_pulled_info_rows_for_patient(
    patient_row_number: int,
    replacement_rows: list[list[str]],
    actions: ActionSink,
) -> None:
    _ensure_pulled_info_csv_exists()

    try:
        with PULLED_INFO_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            existing_rows = list(csv.reader(f))
    except Exception:
        existing_rows = [PULLED_INFO_HEADER]

    header = existing_rows[0] if existing_rows else PULLED_INFO_HEADER
    kept_rows: list[list[str]] = [header]
    removed_count = 0
    target_row_number = str(patient_row_number)

    for row in existing_rows[1:]:
        if row and (row[0] or "").strip() == target_row_number:
            removed_count += 1
            continue
        kept_rows.append(row)

    kept_rows.extend(replacement_rows)

    PULLED_INFO_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with PULLED_INFO_CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(kept_rows)

    actions.log(
        "Study Info",
        (
            f"Rewrote {PULLED_INFO_CSV_PATH} for row {patient_row_number}: "
            f"removed {removed_count} row(s), added {len(replacement_rows)} row(s)"
        ),
    )


def _has_green_in_box(
    agent: VisionAgent,
    left: int,
    top: int,
    right: int,
    bottom: int,
) -> bool:
    image = agent.tools.os.screenshot().convert("RGB")
    region = image.crop(
        (
            left,
            top,
            right + 1,
            bottom + 1,
        )
    )
    for r, g, b in region.getdata():
        if g >= 90 and (g - r) >= 35 and (g - b) >= 35:
            return True
    return False


def _has_green_scan_indicator(agent: VisionAgent) -> bool:
    return _has_green_in_box(
        agent,
        SCAN_INDICATOR_LEFT,
        SCAN_INDICATOR_TOP,
        SCAN_INDICATOR_RIGHT,
        SCAN_INDICATOR_BOTTOM,
    )


def _has_green_archive_indicator(agent: VisionAgent) -> bool:
    return _has_green_in_box(
        agent,
        ARCHIVE_INDICATOR_LEFT,
        ARCHIVE_INDICATOR_TOP,
        ARCHIVE_INDICATOR_RIGHT,
        ARCHIVE_INDICATOR_BOTTOM,
    )


def _save_archive_indicator_debug_image(
    agent: VisionAgent,
    actions: ActionSink,
    row_index: int | None = None,
) -> None:
    try:
        image = agent.tools.os.screenshot().convert("RGB")
        region = image.crop(
            (
                ARCHIVE_INDICATOR_LEFT,
                ARCHIVE_INDICATOR_TOP,
                ARCHIVE_INDICATOR_RIGHT + 1,
                ARCHIVE_INDICATOR_BOTTOM + 1,
            )
        )
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        row_suffix = f"_row_{row_index + 2}" if row_index is not None and row_index >= 0 else ""
        output_path = Path("logs") / f"archive_indicator_box{row_suffix}_{timestamp}.png"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        region.save(output_path)
        actions.log("Archive Debug", f"Saved archive indicator box screenshot: {output_path}")
    except Exception as exc:  # noqa: BLE001
        actions.log("Archive Debug", f"Failed to save archive indicator box screenshot: {exc}")


def _append_study_rows_from_clipboard(
    clipboard_text: str,
    actions: ActionSink,
    patient_row_number: int,
) -> int:
    _ensure_pulled_info_csv_exists()

    existing_row_numbers = _existing_pulled_row_numbers()
    if patient_row_number in existing_row_numbers:
        actions.log(
            "Study Info",
            f"Skipped append for row {patient_row_number}; already exists in {PULLED_INFO_CSV_PATH}",
        )
        return 0

    if not clipboard_text:
        return 0

    lines = [line for line in clipboard_text.splitlines() if line.strip()]
    if not lines:
        return 0

    reader = csv.reader(lines, delimiter="\t")
    rows = list(reader)
    if not rows:
        return 0

    first_row = [cell.strip() for cell in rows[0]]
    source_header = [cell.strip() for cell in PULLED_INFO_HEADER[1:]]
    if first_row == source_header:
        data_rows = rows[1:]
    else:
        data_rows = rows

    normalized_rows = [row for row in data_rows if any(cell.strip() for cell in row)]
    if not normalized_rows:
        return 0

    output_rows = [[patient_row_number, *row] for row in normalized_rows]
    PULLED_INFO_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with PULLED_INFO_CSV_PATH.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(output_rows)
    actions.log("Study Info", f"Appended {len(output_rows)} study row(s) to {PULLED_INFO_CSV_PATH}")
    return len(output_rows)


def _maybe_retrieve_from_archive(
    agent: VisionAgent,
    control: RunControl,
    actions: ActionSink,
    state: dict,
    debug_archive_indicator_box: bool = False,
) -> None:
    control.wait_until_resumed()
    row_index = state["index"]
    patient_row_number = row_index + 2

    if patient_row_number in state["repull_patient_row_numbers"]:
        _replace_pulled_info_rows_for_patient(patient_row_number, [], actions)

    if debug_archive_indicator_box:
        _save_archive_indicator_debug_image(agent, actions, row_index)

    if _has_green_archive_indicator(agent):
        actions.log("Archive Check", "Green archive indicator detected; retrieving from archive.")
        agent.tools.os.mouse_move(FIRST_PATIENT_X, FIRST_PATIENT_Y)
        agent.tools.os.click("left", 1)
        time.sleep(0.1)
        _select_all_studies()
        time.sleep(0.1)
        agent.tools.os.mouse_move(RETRIEVE_ARCHIVE_X, RETRIEVE_ARCHIVE_Y)
        agent.tools.os.click("left", 1)
        time.sleep(0.1)
        agent.tools.os.mouse_move(CLOSE_WINDOW_X, CLOSE_WINDOW_Y)
        agent.tools.os.click("left", 1)
        state["rows"][row_index]["StudyInfo"] = "Not Copied"
        state["rows"][row_index]["Scan(s) Pushed"] = "False"
        state["rows"][row_index]["Insertion Date"] = "Not Inserted"
        state["rows"][row_index]["Archive Status"] = "True"
        state["rows"][row_index]["Number of Scans"] = "0"
        control.checkpoint()
        return

    state["rows"][row_index]["Archive Status"] = "False"
    if not _has_green_scan_indicator(agent):
        actions.log("Scan Check", "No scan green indicator detected; skipping copy/push.")
        state["rows"][row_index]["StudyInfo"] = "Invalid MRN or No Scans"
        state["rows"][row_index]["Scan(s) Pushed"] = "False"
        state["rows"][row_index]["Insertion Date"] = "Not Inserted"
        state["rows"][row_index]["Number of Scans"] = "0"
        control.checkpoint()
        return
    
    actions.log("Scan Check", "Green indicator detected; copying study info for push workflow.")
    # time.sleep(60)  # Wait for Visage to push the previous update to prevent dropped pushes
    agent.tools.os.mouse_move(COPY_FIRST_PATIENT_X, COPY_FIRST_PATIENT_Y)
    agent.tools.os.click("left", 1)
    time.sleep(0.1)
    _select_all_studies()
    time.sleep(0.1)
    agent.tools.os.mouse_move(COPY_FIRST_PATIENT_X, COPY_FIRST_PATIENT_Y)
    agent.tools.os.click("right", 1)
    time.sleep(0.1)
    agent.tools.os.mouse_move(COPY_MENU_ITEM_X, COPY_MENU_ITEM_Y)
    agent.tools.os.click("left", 1)
    agent.tools.os.mouse_move(COPY_ALL_STUDIES_X, COPY_ALL_STUDIES_Y)
    agent.tools.os.click("left", 1)
    time.sleep(0.1)
    agent.tools.os.mouse_move(COPY_FIRST_PATIENT_X, COPY_FIRST_PATIENT_Y)
    agent.tools.os.click("right", 1)
    time.sleep(0.1)
    agent.tools.os.mouse_move(DICOM_QUICK_SEND_X, DICOM_QUICK_SEND_Y)
    agent.tools.os.click("left", 1)
    state["rows"][row_index]["Scan(s) Pushed"] = "True"
    state["rows"][row_index]["Insertion Date"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    clipboard_text = _read_clipboard_text()
    if not clipboard_text:
        state["rows"][row_index]["StudyInfo"] = "Not Copied"
        state["rows"][row_index]["Number of Scans"] = "0"
        actions.log("Study Info", "Clipboard study info is empty.")
    else:
        appended = _append_study_rows_from_clipboard(clipboard_text, actions, patient_row_number)
        state["rows"][row_index]["StudyInfo"] = "Copied" if appended > 0 else "Not Copied"
        state["rows"][row_index]["Number of Scans"] = str(appended)
        if appended == 0:
            actions.log("Study Info", "Clipboard had no study rows after header stripping.")
    control.checkpoint()


def _mark_attempted_and_save(state: dict, actions: ActionSink) -> None:
    row_index = state["index"]
    state["rows"][row_index]["Pull Status"] = "Attempted"
    _write_status_csv(state)
    actions.log(
        "Pull Status",
        f"Marked Attempted for CSV row {row_index + 2} ({state['current_mrn']}) in {STATUS_CSV_PATH}",
    )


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
    push_non_pushed_only: bool = False,
    push_valid_non_pushed_only: bool = False,
    repull_mr_patientname_only: bool = False,
    debug_archive_indicator_box: bool = False,
) -> DemoPlan:
    _ensure_pulled_info_csv_exists()
    rows, fieldnames = _load_status_rows(
        push_non_pushed_only=(push_non_pushed_only or push_valid_non_pushed_only)
    )
    total_rows = len(rows)
    pending_positions = {
        i
        for i, row in enumerate(rows)
        if (row.get("Scan(s) Pushed") or "").strip().lower() != "true"
    }
    valid_pending_positions = {
        i
        for i, row in enumerate(rows)
        if (row.get("Scan(s) Pushed") or "").strip().lower() != "true"
        and (row.get("StudyInfo") or "").strip() != "Invalid MRN or No Scans"
    }
    repull_positions = (
        set(_load_repull_positions_from_pulled_info(total_rows))
        if repull_mr_patientname_only
        else set()
    )

    requested_positions = [num - 1 for num in (patient_numbers or []) if num > 0]
    if requested_positions:
        positions = [i for i in requested_positions if 0 <= i < total_rows]
    else:
        start_idx = max(start_on_patient_num - 1, 0)
        positions = list(range(start_idx, total_rows))

    if push_non_pushed_only:
        positions = [i for i in positions if i in pending_positions]
    if push_valid_non_pushed_only:
        positions = [i for i in positions if i in valid_pending_positions]
    if repull_mr_patientname_only:
        positions = [i for i in positions if i in repull_positions]

    state = {
        "rows": rows,
        "fieldnames": fieldnames,
        "positions": positions,
        "repull_patient_row_numbers": {i + 2 for i in repull_positions},
        "patient_pos": 0,
        "index": positions[0] if positions else 0,
        "last_mrn": None,
        "current_mrn": "",
        "force_stop": False,
    }

    _write_status_csv(state)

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
            "Copy MRN from CSV",
            lambda: (
                actions.log(
                    "Copy MRN from CSV",
                    (
                        f"copy MRN from {STATUS_CSV_PATH}"
                        if (push_non_pushed_only or push_valid_non_pushed_only)
                        else f"copy MRN from {INPUT_CSV_PATH}"
                    ),
                ),
                _select_current_mrn(state, control),
            ),
            "Read MRN from CSV and copy to clipboard",
            (
                "Uses rows selected from pulled-info entries whose PatientName starts with MR plus digits"
                if repull_mr_patientname_only
                else (
                    "Uses status CSV rows where Scan(s) Pushed is False and StudyInfo is not Invalid MRN or No Scans"
                    if push_valid_non_pushed_only
                    else (
                    "Uses status CSV filtered to non-pushed rows"
                    if push_non_pushed_only
                    else f"Uses {INPUT_CSV_PATH} column MRN"
                    )
                )
            ),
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
                _maybe_retrieve_from_archive(
                    agent,
                    control,
                    actions,
                    state,
                    debug_archive_indicator_box=debug_archive_indicator_box,
                ),
                _mark_attempted_and_save(state, actions),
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
        patient_progress=patient_progress,
    )
