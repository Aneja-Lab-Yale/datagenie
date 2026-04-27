from __future__ import annotations

import csv
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, List, Optional

from askui import VisionAgent  # type: ignore

from src.core.state_machine import RunControl


DEFAULT_INSTRUCTIONS = [
    "open chrome browser",
    "open google drive",
    "create new document",
    "type psma pet/ct radiotracer list",
]

PSMA_RADIOTRACERS = [
    "68Ga-PSMA-11",
    "18F-DCFPyL (Pylarify)",
    "18F-PSMA-1007",
    "18F-rhPSMA-7.3",
    "18F-rhPSMA-7.4",
    "89Zr-PSMA-DFO",
    "64Cu-PSMA",
]

_clipboard_cache: str = ""
_NUMBER_RE = re.compile(r"([<>]=?)?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)")
_DATE_TOKEN_RE = re.compile(
    r"^\s*(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s+\d{1,2}:\d{2})?\s*$"
)


def copy_to_clipboard(text: str) -> None:
    global _clipboard_cache
    _clipboard_cache = text
    subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)


def _read_clipboard_text() -> str:
    result = subprocess.run(
        ["pbpaste"], capture_output=True, text=True, check=False
    )
    return (result.stdout or "").strip()


def _extract_value(cell: Any) -> Optional[object]:
    if cell is None:
        return None
    s = str(cell).strip()
    if not s or s.lower() == "nan":
        return None
    match = _NUMBER_RE.search(s)
    if not match:
        return None
    sign = (match.group(1) or "").strip()
    number_text = match.group(2)
    try:
        number_value = float(number_text.replace(",", ""))
    except ValueError:
        return None
    if sign:
        return f"{sign}{number_text}"
    return number_value


def _normalize_date(date_str: str) -> Optional[str]:
    s = (date_str or "").strip()
    if not s:
        return None
    match = _DATE_TOKEN_RE.match(s)
    if not match:
        return None
    month, day, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if year < 100:
        year += 2000
    try:
        return f"{year:04d}-{month:02d}-{day:02d}"
    except ValueError:
        return None


def _read_clipboard_as_table() -> List[List[str]]:
    raw = _read_clipboard_text()
    if not raw:
        raise ValueError("Clipboard is empty. Copy the Epic table first.")
    rows = list(csv.reader(raw.splitlines(), delimiter="\t"))
    if not rows:
        raise ValueError("Clipboard content is empty.")
    max_len = max(len(row) for row in rows)
    padded = [row + [""] * (max_len - len(row)) for row in rows]
    non_empty_rows = [row for row in padded if any(cell.strip() for cell in row)]
    if not non_empty_rows:
        raise ValueError("Clipboard content did not contain any data rows.")
    cols_to_keep = [
        idx
        for idx in range(max_len)
        if any(row[idx].strip() for row in non_empty_rows)
    ]
    trimmed = [
        [row[idx] for idx in cols_to_keep] for row in non_empty_rows
    ]
    if len(trimmed) < 2 or len(trimmed[0]) < 2:
        raise ValueError(
            f"Clipboard content didn't look like a table (shape={len(trimmed)}x{len(trimmed[0])})."
        )
    return trimmed


def _parse_clipboard_as_lines(raw: str) -> List[dict]:
    rows: List[dict] = []
    current_date: Optional[str] = None
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if _DATE_TOKEN_RE.match(text):
            current_date = _normalize_date(text)
            continue
        if current_date is None:
            continue
        val = _extract_value(text)
        if val is None:
            continue
        name = text.split(":", 1)[0].strip() if ":" in text else text
        rows.append({"date": current_date, "name": name, "value": val})
    rows.sort(key=lambda x: (x["date"] or "", x["name"]))
    return rows


def epic_table_clipboard_to_rows() -> List[dict]:
    raw = _read_clipboard_text()
    if not raw:
        raise ValueError("Clipboard is empty. Copy the Epic table first.")
    try:
        table = _read_clipboard_as_table()
    except ValueError:
        rows = _parse_clipboard_as_lines(raw)
        if not rows:
            raise
        return rows

    headers = table[0][1:]
    dates: List[Optional[str]] = [_normalize_date(h) for h in headers]
    if all(d is None for d in dates):
        rows = _parse_clipboard_as_lines(raw)
        if rows:
            return rows
        raise ValueError(
            "Could not detect date headers in the first row. "
            "Copy the Epic table including the date header row."
        )

    rows: List[dict] = []
    for r in range(1, len(table)):
        name = (table[r][0] or "").strip()
        if not name or name.lower() == "nan":
            continue
        for c in range(1, len(table[r])):
            date = dates[c - 1] if (c - 1) < len(dates) else None
            if date is None:
                continue
            val = _extract_value(table[r][c])
            if val is None:
                continue
            rows.append({"date": date, "name": name, "value": val})

    rows.sort(key=lambda x: (x["date"] or "", x["name"]))
    return rows


def clipboard_epic_to_compact_json_and_copy_back() -> str:
    rows = epic_table_clipboard_to_rows()
    compact = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    copy_to_clipboard(compact)
    return compact


def open_app(app_name: str, url: str | None = None) -> None:
    args = ["open", "-a", app_name]
    if url:
        args.append(url)
    subprocess.run(args, check=False)


def extract_and_copy_18f(agent: VisionAgent) -> List[str]:
    response = agent.get(
        "Read the visible PSMA radiotracer list from the document. "
        "Return only the entries that contain the substring '18F', one per line.",
        model="tars",
    )
    lines = [line.strip() for line in str(response).splitlines() if line.strip()]
    filtered = [line for line in lines if "18F" in line]
    if not filtered:
        print("Warning: askui.get returned no 18F entries; falling back to static list.")
        filtered = [rt for rt in PSMA_RADIOTRACERS if "18F" in rt]

    block = "\n".join(filtered)
    copy_to_clipboard(block)
    print("Copied 18F tracers to clipboard:\n", block)
    return filtered


def run_open_chrome(control: RunControl, url: str | None = None) -> None:
    control.wait_until_resumed()
    open_app("Google Chrome", url)
    control.checkpoint()


def run_open_app(control: RunControl, app_name: str) -> None:
    control.wait_until_resumed()
    open_app(app_name)
    control.checkpoint()


def run_type_radiotracers(agent: VisionAgent, control: RunControl) -> None:
    control.wait_until_resumed()
    agent.type("\n".join(PSMA_RADIOTRACERS))
    control.checkpoint()


def paste_into_excel(agent: VisionAgent) -> Path:
    excel_app = "Microsoft Excel"
    subprocess.run(["open", "-a", excel_app], check=False)
    time.sleep(3)

    agent.act(
        "In Excel, create a new blank workbook. Click the first cell. "
        "Paste the clipboard so each item is on its own row in column A. "
        "Save the workbook named '18F radiotracers' on the Desktop, replacing if prompted.",
        model="tars",
    )

    output_path = Path.home() / "Desktop" / "18F radiotracers.xlsx"
    print(f'Attempted to save workbook to: "{output_path}"')
    return output_path


def run_extract_and_copy_18f(agent: VisionAgent, control: RunControl) -> None:
    control.wait_until_resumed()
    extract_and_copy_18f(agent)
    control.checkpoint()


def run_paste_into_excel(agent: VisionAgent, control: RunControl) -> Path:
    control.wait_until_resumed()
    path = paste_into_excel(agent)
    control.checkpoint()
    return path


def _run_key_sequence(
    control: RunControl,
    commands: list[str],
    delay_s: float = 0.1,
) -> None:
    script_lines = ['tell application "System Events"']
    for command in commands:
        script_lines.append(command)
        script_lines.append(f"delay {delay_s}")
    script_lines.append("end tell")
    script = "\n".join(script_lines)
    subprocess.run(["osascript", "-e", script], check=False)
    control.sleep_with_checks(delay_s)


def copy_mrn_by_index(control: RunControl, index: int) -> str:
    row = index + 1
    commands = [
        'keystroke "g" using command down',
        'keystroke "a" using command down',
        f'keystroke "A{row}"',
        "key code 36",
        'keystroke "c" using command down',
    ]
    _run_key_sequence(control, commands, delay_s=0.3)
    result = subprocess.run(["pbpaste"], capture_output=True, text=True, check=False)
    return (result.stdout or "").strip()


def run_copy_mrn_by_index(control: RunControl, state: dict) -> None:
    control.wait_until_resumed()
    previous = state.get("last_mrn")
    mrn = copy_mrn_by_index(control, state["index"])
    if previous and mrn == previous:
        state["index"] += 1
        mrn = copy_mrn_by_index(control, state["index"])
    state["last_mrn"] = mrn
    copy_to_clipboard(mrn)
    print(f"Copied MRN to clipboard: {mrn}")
    control.checkpoint()


def run_hotkeys_search(control: RunControl) -> None:
    control.wait_until_resumed()
    _run_key_sequence(control, ['keystroke "4" using control down'], delay_s=0.2)
    control.sleep_with_checks(0.5)
    commands = [
        'keystroke "v" using command down',
        "key code 36",
        "key code 36",
    ]
    _run_key_sequence(control, commands, delay_s=0.2)
    control.sleep_with_checks(1.0)
    _run_key_sequence(control, ["key code 36"], delay_s=0.2)
    control.checkpoint()


def run_open_patient_chart(control: RunControl) -> None:
    control.wait_until_resumed()
    _run_key_sequence(control, ['keystroke "4" using control down'], delay_s=0.2)
    control.sleep_with_checks(0.5)
    commands = [
        'keystroke "v" using command down',
        "key code 36",
    ]
    _run_key_sequence(control, commands, delay_s=0.2)
    control.checkpoint()


def run_finish_open_patient_chart(control: RunControl) -> None:
    control.wait_until_resumed()
    commands = [
        "key code 36",
        "key code 36",
    ]
    _run_key_sequence(control, commands, delay_s=0.2)
    control.sleep_with_checks(1.0)
    _run_key_sequence(control, ["key code 36"], delay_s=0.2)
    control.checkpoint()


def run_paste_json_by_index(control: RunControl, state: dict, json_text: str) -> None:
    control.wait_until_resumed()
    row = state["index"] + 1
    copy_to_clipboard(json_text)
    commands = [
        'keystroke "g" using command down',
        'keystroke "a" using command down',
        f'keystroke "B{row}"',
        "key code 36",
        'keystroke "v" using command down',
    ]
    _run_key_sequence(control, commands, delay_s=0.3)
    control.checkpoint()


def run_paste_text_by_index(
    control: RunControl,
    state: dict,
    column: str,
    text: str,
) -> None:
    control.wait_until_resumed()
    row = state["index"] + 1
    copy_to_clipboard(text)
    commands = [
        'keystroke "g" using command down',
        'keystroke "a" using command down',
        f'keystroke "{column}{row}"',
        "key code 36",
        'keystroke "v" using command down',
    ]
    _run_key_sequence(control, commands, delay_s=0.3)
    control.checkpoint()


def run_act(agent: VisionAgent, control: RunControl, instruction: str) -> None:
    control.wait_until_resumed()
    agent.act(instruction, model="tars")
    control.checkpoint()
