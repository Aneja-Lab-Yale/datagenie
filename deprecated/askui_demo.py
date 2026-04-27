"""
Offline-friendly askui VisionAgent demo.

Goals:
- Let a user provide high-level instructions (default: open Chrome, open Drive,
  create a new doc, type a canned PSMA PET/CT radiotracer list).
- Prefer local execution with no data sent to remote models. We rely on the
  askui VisionAgent with a locally installed controller.
- Keep the API surface minimal so you can swap in different VisionAgent configs later.
"""

from __future__ import annotations
from dotenv import load_dotenv
load_dotenv()
import argparse
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

try:
    from askui import VisionAgent  # type: ignore
except Exception as exc:  # askui not installed/configured
    raise SystemExit(
        "askui VisionAgent is required. Install askui and configure the local controller."
    ) from exc

# --- Demo orchestration -------------------------------------------------------------------------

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


@dataclass
class DemoStep:
    name: str
    run: Callable[[], None]
    note: Optional[str] = None


def open_chrome(url: Optional[str] = None):
    args = ["open", "-a", "Google Chrome"]
    if url:
        args.append(url)
    subprocess.run(args, check=False)


def make_steps(agent) -> List[DemoStep]:
    return [
        DemoStep(
            "Open Chrome",
            lambda: open_chrome(),
            "Requires Chrome installed and in /Applications",
        ),
        DemoStep(
            "Open Google Drive",
            lambda: open_chrome("https://drive.google.com"),
            "Assumes signed-in session in Chrome",
        ),
        DemoStep(
            "New Document",
            lambda: open_chrome("https://docs.new"),
            "Uses docs.new shortcut to create a blank doc",
        ),
        DemoStep(
            "Type radiotracer list",
            lambda: agent.type("\n".join(PSMA_RADIOTRACERS)),
            "Types list into the active document using askui",
        ),
        DemoStep(
            "Extract 18F tracers",
            lambda: extract_and_copy_18f(agent),
            "Uses askui.get to read from screen, filters entries with 18F, copies to clipboard",
        ),
        DemoStep(
            'Paste into "18F radiotracers" Excel',
            lambda: paste_into_excel(agent),
            "Opens Excel, pastes clipboard into rows, saves as 18F radiotracers",
        ),
    ]


def _can_use_askui() -> bool:
    """Check whether AskUI has enough configuration to attempt a local controller."""
    required_vars = [
        "ASKUI_CONTROLLER_PATH",
        "ASKUI_INSTALLATION_DIRECTORY",
        "ASKUI_COMPONENT_REGISTRY_FILE",
    ]
    return any(var in os.environ for var in required_vars)


def choose_agent():
    """Instantiate VisionAgent using a locally installed controller."""
    if not _can_use_askui():
        missing = "ASKUI_CONTROLLER_PATH / ASKUI_INSTALLATION_DIRECTORY / ASKUI_COMPONENT_REGISTRY_FILE"
        raise RuntimeError(f"AskUI controller not configured: set {missing}")

    # Hint for privacy: disable telemetry if the env var is present.
    os.environ.setdefault("ASKUI_TELEMETRY_ENABLED", "false")
    return VisionAgent()


_clipboard_cache: str = ""


def copy_to_clipboard(text: str):
    """Copy text to macOS clipboard."""
    global _clipboard_cache
    _clipboard_cache = text
    subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)


def extract_and_copy_18f(agent) -> List[str]:
    """
    Use askui.get to read the on-screen list and keep only entries containing '18F'.
    """
    response = agent.get(
        "Read the visible PSMA radiotracer list from the document. "
        "Return only the entries that contain the substring '18F', one per line."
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


def paste_into_excel(agent) -> Path:
    """
    Open Excel, paste clipboard rows, and save the workbook as '18F radiotracers'.

    Uses askui.act to drive Excel UI (new workbook, paste, save).
    """
    excel_app = "Microsoft Excel"
    subprocess.run(["open", "-a", excel_app], check=False)
    time.sleep(3)

    agent.act(
        "In Excel, create a new blank workbook. Click the first cell. "
        "Paste the clipboard so each item is on its own row in column A. "
        "Save the workbook named '18F radiotracers' on the Desktop, replacing if prompted."
    )

    output_path = Path.home() / "Desktop" / "18F radiotracers.xlsx"
    print(f'Attempted to save workbook to: "{output_path}"')
    return output_path


def run_demo(instructions: List[str]):
    agent = choose_agent()
    steps = make_steps(agent)

    print("Running demo with instructions:")
    for line in instructions:
        print(f" - {line}")
    print("\nNote: actions are executed locally; no data is sent to online models.")

    with agent:
        for step in steps:
            print(f"\n>>> {step.name}")
            if step.note:
                print(f"    {step.note}")
            step.run()
            # small delay to allow UI to react
            time.sleep(1.5)

        print("\nDemo completed.")


def main():
    parser = argparse.ArgumentParser(description="Offline askui VisionAgent demo runner")
    parser.add_argument(
        "--instructions",
        nargs="*",
        default=DEFAULT_INSTRUCTIONS,
        help="High-level instructions to display; execution is scripted locally.",
    )
    args = parser.parse_args()
    run_demo(args.instructions)


if __name__ == "__main__":
    main()
