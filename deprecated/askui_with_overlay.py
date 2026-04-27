"""
askui demo runner with an on-screen control toolbar and optional manual approvals.

Manual mode proposes each step and waits for Accept/Reject (or Enter to accept) with a
10s auto-accept countdown. No global input hooks are used to avoid macOS accessibility
permissions; all controls live inside the Tk toolbar.

To run:
conda activate datagenie
python ./src/askui_with_overlay.py
"""

from __future__ import annotations
from dotenv import load_dotenv
load_dotenv()
import argparse
import json
import os
import signal
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

try:
    from askui import VisionAgent  # type: ignore
except Exception as exc:
    raise SystemExit(
        "askui VisionAgent is required. Install askui and configure the local controller."
    ) from exc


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

DEMO_LOG_PATH = Path("logs/demo_run_log.jsonl")


@dataclass
class DemoStep:
    name: str
    run: Callable[[], None]
    proposal: str
    note: Optional[str] = None


class ControlInterrupted(Exception):
    """Raised when a stop is requested so execution can unwind quickly."""


class RunControl:
    """Shared pause/stop coordination for the demo thread and the toolbar."""

    def __init__(self):
        self.stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._cond = threading.Condition()

    def request_pause(self):
        with self._cond:
            self._pause_event.set()
            self._cond.notify_all()

    def request_resume(self):
        with self._cond:
            self._pause_event.clear()
            self._cond.notify_all()

    def request_stop(self):
        self.stop_event.set()
        with self._cond:
            self._cond.notify_all()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def checkpoint(self):
        if self.stop_event.is_set():
            raise ControlInterrupted()
        with self._cond:
            while self._pause_event.is_set() and not self.stop_event.is_set():
                self._cond.wait(timeout=0.05)
        if self.stop_event.is_set():
            raise ControlInterrupted()

    def wait_until_resumed(self):
        self.checkpoint()

    def sleep_with_checks(self, seconds: float, tick: float = 0.1):
        elapsed = 0.0
        while elapsed < seconds:
            self.checkpoint()
            slice_len = min(tick, seconds - elapsed)
            time.sleep(slice_len)
            elapsed += slice_len


class DemoLogger:
    """Append-only JSONL logger for demo runs."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def log(self, event_type: str, payload: dict):
        record = {
            "ts": time.time(),
            "event": event_type,
            **payload,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


class StepToolbar:
    """Always-on-top toolbar for controlling the scripted steps."""

    def __init__(self, steps: List[DemoStep], control: RunControl, logger: DemoLogger):
        self.steps = steps
        self.total_steps = len(steps)
        self.control = control
        self.logger = logger
        self.paused = False
        self._closed = False
        self.on_pause_change = None
        self.on_stop = None

        self.root = tk.Tk()
        self.root.title("Demo controls")
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)

        width, height = 380, 260
        screen_w = self.root.winfo_screenwidth()
        x = max(screen_w - width - 20, 0)
        self.root.geometry(f"{width}x{height}+{x}+72")
        self.root.lift()
        self._enforce_topmost()

        bg = "#0f172a"
        card = "#111827"
        accent = "#22c55e"
        danger = "#ef4444"
        text_main = "#e5e7eb"
        text_sub = "#cbd5e1"

        self.step_var = tk.StringVar(value=f"Step 0/{self.total_steps}")
        self.desc_var = tk.StringVar(value="Waiting to start")
        self.status_var = tk.StringVar(value="Ready")
        self.mode_var = tk.StringVar(value="Mode: auto")
        self.proposal_var = tk.StringVar(value="")
        self.countdown_var = tk.StringVar(value="")

        self.root.configure(bg=bg)

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Overlay.Horizontal.TProgressbar",
            troughcolor=card,
            bordercolor=card,
            background=accent,
            lightcolor=accent,
            darkcolor=accent,
            thickness=8,
        )

        container = tk.Frame(
            self.root,
            bg=card,
            bd=1,
            highlightbackground="#1f2937",
            highlightthickness=1,
            relief=tk.SOLID,
        )
        container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        header = tk.Label(
            container,
            text="VisionAgent Demo",
            font=("SF Pro Display", 13, "bold"),
            fg=text_main,
            bg=card,
        )
        header.pack(anchor="w")

        mode_label = tk.Label(
            container,
            textvariable=self.mode_var,
            font=("SF Pro Display", 10),
            fg=text_sub,
            bg=card,
        )
        mode_label.pack(anchor="w")

        self.status_label = tk.Label(
            container,
            textvariable=self.status_var,
            font=("SF Pro Display", 10, "italic"),
            fg=accent,
            bg=card,
        )
        self.status_label.pack(anchor="w", pady=(2, 6))

        self.progress = ttk.Progressbar(
            container,
            mode="determinate",
            maximum=self.total_steps,
            style="Overlay.Horizontal.TProgressbar",
            length=320,
        )
        self.progress.pack(fill=tk.X, pady=(0, 10))

        step_label = tk.Label(
            container,
            textvariable=self.step_var,
            font=("SF Pro Text", 11, "bold"),
            fg=text_main,
            bg=card,
        )
        step_label.pack(anchor="w", pady=(0, 2))

        desc_label = tk.Label(
            container,
            textvariable=self.desc_var,
            font=("SF Pro Text", 10),
            fg=text_sub,
            wraplength=320,
            justify="left",
            bg=card,
        )
        desc_label.pack(anchor="w", pady=(0, 4))

        proposal_label = tk.Label(
            container,
            textvariable=self.proposal_var,
            font=("SF Pro Text", 10, "bold"),
            fg=text_main,
            wraplength=320,
            justify="left",
            bg=card,
        )
        proposal_label.pack(anchor="w", pady=(0, 2))

        countdown_label = tk.Label(
            container,
            textvariable=self.countdown_var,
            font=("SF Pro Text", 10),
            fg=text_sub,
            bg=card,
        )
        countdown_label.pack(anchor="w", pady=(0, 10))

        btn_row = tk.Frame(container, bg=card)
        btn_row.pack(anchor="e", fill=tk.X)

        self.accept_btn = tk.Button(
            btn_row,
            text="✅ Accept",
            width=10,
            bg="#22c55e",
            activebackground="#4ade80",
            fg="#0b1221",
            bd=0,
            relief=tk.FLAT,
            font=("SF Pro Text", 10, "bold"),
            padx=8,
            pady=6,
        )
        self.accept_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.reject_btn = tk.Button(
            btn_row,
            text="✖ Reject",
            width=10,
            bg="#f59e0b",
            activebackground="#fbbf24",
            fg="#0b1221",
            bd=0,
            relief=tk.FLAT,
            font=("SF Pro Text", 10, "bold"),
            padx=8,
            pady=6,
        )
        self.reject_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.pause_btn = tk.Button(
            btn_row,
            text="⏸ Pause",
            width=12,
            command=self.toggle_pause,
            bg="#0b8f42",
            activebackground="#0ea15f",
            fg="#0b1221",
            bd=0,
            relief=tk.FLAT,
            font=("SF Pro Text", 10, "bold"),
            padx=8,
            pady=6,
        )
        self.pause_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_btn = tk.Button(
            btn_row,
            text="⏹ Stop",
            width=10,
            command=self.stop,
            bg=danger,
            activebackground="#f87171",
            fg="#0b1221",
            bd=0,
            relief=tk.FLAT,
            font=("SF Pro Text", 10, "bold"),
            padx=8,
            pady=6,
        )
        self.stop_btn.pack(side=tk.LEFT)

        container.bind("<ButtonPress-1>", self._start_move)
        container.bind("<B1-Motion>", self._do_move)
        self.root.bind("<ButtonPress>", self._log_mouse)
        self.root.bind("<KeyPress>", self._log_key)
        self.root.protocol("WM_DELETE_WINDOW", self.stop)

    def set_mode(self, mode: str):
        self.mode_var.set(f"Mode: {mode}")

    def _enforce_topmost(self):
        if self._closed or not self.root.winfo_exists():
            return
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(1500, self._enforce_topmost)

    def _start_move(self, event):
        self._drag_start = (event.x, event.y)

    def _do_move(self, event):
        if not hasattr(self, "_drag_start"):
            return
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        x = self.root.winfo_x() + dx
        y = self.root.winfo_y() + dy
        self.root.geometry(f"+{x}+{y}")

    def set_proposal(self, text: str):
        self.proposal_var.set(text)

    def set_countdown(self, seconds: float):
        self.countdown_var.set(f"Auto-accept in {seconds:.1f}s")

    def clear_proposal(self):
        self.proposal_var.set("")
        self.countdown_var.set("")

    def _log_mouse(self, event):
        try:
            self.logger.log(
                "user_input",
                {
                    "kind": "mouse",
                    "button": getattr(event, "num", None),
                    "x": event.x_root,
                    "y": event.y_root,
                },
            )
        except Exception:
            pass

    def _log_key(self, event):
        try:
            self.logger.log(
                "user_input",
                {
                    "kind": "key",
                    "key": event.keysym,
                },
            )
        except Exception:
            pass

    def set_step(self, index: int, step: DemoStep):
        def update():
            self.step_var.set(f"Step {index}/{self.total_steps}")
            description = f"{step.name}"
            if step.note:
                description = f"{description}: {step.note}"
            self.desc_var.set(description)
            self.status_var.set("Running")
            self.status_label.config(fg="#22c55e")
            self.progress["value"] = index - 1
        self.root.after(0, update)

    def bind_accept(self, fn):
        self.accept_btn.config(command=fn)

    def bind_reject(self, fn):
        self.reject_btn.config(command=fn)

    def bind_pause_change(self, fn):
        self.on_pause_change = fn

    def bind_stop(self, fn):
        self.on_stop = fn

    def toggle_pause(self):
        if self.paused:
            self.control.request_resume()
            self.paused = False
            self.pause_btn.config(text="⏸ Pause", bg="#0b8f42", activebackground="#0ea15f")
            self.status_var.set("Running")
            self.status_label.config(fg="#22c55e")
            if self.on_pause_change:
                self.on_pause_change(False)
        else:
            self.control.request_pause()
            self.paused = True
            self.pause_btn.config(text="▶ Continue", bg="#2563eb", activebackground="#3b82f6")
            self.status_var.set("Paused")
            self.status_label.config(fg="#38bdf8")
            if self.on_pause_change:
                self.on_pause_change(True)

    def mark_step_complete(self, index: int):
        def update():
            self.progress["value"] = index
        self.root.after(0, update)

    def stop(self):
        if self.on_stop:
            self.on_stop()
        os.kill(os.getpid(), signal.SIGINT)

    def mark_completed(self, message: str):
        def update():
            self.status_var.set(message)
            self.pause_btn.config(state=tk.DISABLED)
            self.stop_btn.config(state=tk.DISABLED)
            self.status_label.config(fg="#cbd5e1")
            self.progress["value"] = self.total_steps
            self.clear_proposal()
        self.root.after(0, update)
        self.close(after_ms=1200)

    def close(self, after_ms: int = 0):
        if self._closed:
            return
        self._closed = True

        def _close():
            if self.root.winfo_exists():
                self.root.quit()
                self.root.destroy()

        self.root.after(after_ms, _close)

    def run_loop(self):
        self.root.mainloop()


def open_chrome(url: Optional[str] = None):
    args = ["open", "-a", "Google Chrome"]
    if url:
        args.append(url)
    subprocess.run(args, check=False)


def make_steps(agent, control: RunControl) -> List[DemoStep]:
    return [
        DemoStep(
            "Open Chrome",
            lambda: run_open_chrome(control),
            "Open Google Chrome application",
            "Requires Chrome installed and in /Applications",
        ),
        DemoStep(
            "Open Google Drive",
            lambda: run_open_chrome(control, "https://drive.google.com"),
            "Launch Chrome to https://drive.google.com",
            "Assumes signed-in session in Chrome",
        ),
        DemoStep(
            "New Document",
            lambda: run_open_chrome(control, "https://docs.new"),
            "Open docs.new in Chrome to create a blank doc",
            "Uses docs.new shortcut to create a blank doc",
        ),
        DemoStep(
            "Type radiotracer list",
            lambda: run_type_radiotracers(agent, control),
            "Type the PSMA radiotracer list into the active document",
            "Types list into the active document using askui",
        ),
        DemoStep(
            "Extract 18F tracers",
            lambda: run_extract_and_copy_18f(agent, control),
            "Read document text, filter entries containing '18F', copy to clipboard",
            "Uses askui.get to read from screen, filters entries with 18F, copies to clipboard",
        ),
        DemoStep(
            'Paste into "18F radiotracers" Excel',
            lambda: run_paste_into_excel(agent, control),
            "Open Excel, paste clipboard into column A, save as '18F radiotracers'",
            "Opens Excel, pastes clipboard into rows, saves as 18F radiotracers",
        ),
    ]


def _can_use_askui() -> bool:
    required_vars = [
        "ASKUI_CONTROLLER_PATH",
        "ASKUI_INSTALLATION_DIRECTORY",
        "ASKUI_COMPONENT_REGISTRY_FILE",
    ]
    return any(var in os.environ for var in required_vars)


def choose_agent():
    if not _can_use_askui():
        missing = "ASKUI_CONTROLLER_PATH / ASKUI_INSTALLATION_DIRECTORY / ASKUI_COMPONENT_REGISTRY_FILE"
        raise RuntimeError(f"AskUI controller not configured: set {missing}")

    # --- Hard safety rails ---
    # AskUI telemetry off (AskUI uses ASKUI__VA__TELEMETRY__ENABLED; keep your old one too)
    os.environ["ASKUI__VA__TELEMETRY__ENABLED"] = "False"
    os.environ["ASKUI_TELEMETRY_ENABLED"] = "false"  # your existing line, keep for compatibility

    # Prevent accidental cloud usage
    os.environ.pop("ANTHROPIC_API_KEY", None)

    # Point AskUI's "tars" model to YOUR local endpoint
    # If you're running llama-server, OpenAI-compatible endpoints are typically /v1
    os.environ.setdefault("TARS_URL", "http://127.0.0.1:8080/v1")
    os.environ.setdefault("TARS_API_KEY", "local-no-key")
    os.environ.setdefault("TARS_MODEL_NAME", "ui-tars")

    # Force default model to tars (used by click/get/act when model not passed)
    return VisionAgent(model="tars")



_clipboard_cache: str = ""


def copy_to_clipboard(text: str):
    global _clipboard_cache
    _clipboard_cache = text
    subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)


def extract_and_copy_18f(agent) -> List[str]:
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


def run_open_chrome(control: RunControl, url: Optional[str] = None):
    control.wait_until_resumed()
    open_chrome(url)
    control.checkpoint()


def run_type_radiotracers(agent, control: RunControl):
    control.wait_until_resumed()
    agent.type("\n".join(PSMA_RADIOTRACERS))
    control.checkpoint()


def paste_into_excel(agent) -> Path:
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


def run_extract_and_copy_18f(agent, control: RunControl):
    control.wait_until_resumed()
    extract_and_copy_18f(agent)
    control.checkpoint()


def run_paste_into_excel(agent, control: RunControl) -> Path:
    control.wait_until_resumed()
    path = paste_into_excel(agent)
    control.checkpoint()
    return path


class DecisionResult(str):
    ACCEPT = "accept"
    AUTO_ACCEPT = "auto_accept"
    REJECT = "reject"


def await_user_decision(
    step: DemoStep,
    step_index: int,
    toolbar: StepToolbar,
    control: RunControl,
    logger: DemoLogger,
    wait_seconds: float = 10.0,
) -> str:
    accept_event = threading.Event()
    reject_event = threading.Event()
    deadline = time.monotonic() + wait_seconds
    pause_started_at: Optional[float] = None
    decision = {"value": None}

    def on_accept(source="manual"):
        decision["value"] = DecisionResult.ACCEPT
        logger.log(
            "user_response",
            {"step_index": step_index, "step_name": step.name, "decision": DecisionResult.ACCEPT, "source": source},
        )
        accept_event.set()

    def on_reject():
        logger.log(
            "user_response",
            {"step_index": step_index, "step_name": step.name, "decision": DecisionResult.REJECT, "source": "manual"},
        )
        reject_event.set()

    toolbar.bind_accept(on_accept)
    toolbar.bind_reject(on_reject)
    toolbar.root.bind("<Return>", lambda _: on_accept("enter"))

    logger.log(
        "action_proposed",
        {
            "step_index": step_index,
            "step_name": step.name,
            "proposal": step.proposal,
            "mode": "manual",
            "wait_seconds": wait_seconds,
        },
    )
    toolbar.set_proposal(f"Proposed: {step.proposal}")

    try:
        while True:
            control.checkpoint()
            if control.is_paused():
                if pause_started_at is None:
                    pause_started_at = time.monotonic()
                control.wait_until_resumed()
                if pause_started_at is not None:
                    paused = time.monotonic() - pause_started_at
                    deadline += paused
                    pause_started_at = None
                continue

            if reject_event.is_set():
                return DecisionResult.REJECT
            if accept_event.is_set():
                return decision["value"] or DecisionResult.ACCEPT

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                toolbar.set_countdown(0)
                logger.log(
                    "user_response",
                    {
                        "step_index": step_index,
                        "step_name": step.name,
                        "decision": DecisionResult.AUTO_ACCEPT,
                        "source": "auto_timeout",
                    },
                )
                return DecisionResult.AUTO_ACCEPT

            toolbar.set_countdown(remaining)
            # Wait briefly so we can break quickly on user response.
            if accept_event.wait(timeout=0.1):
                return decision["value"] or DecisionResult.ACCEPT
            if reject_event.is_set():
                return DecisionResult.REJECT
    finally:
        toolbar.clear_proposal()
        toolbar.root.unbind("<Return>")


def run_demo(instructions: List[str], mode: str = "auto"):
    agent = choose_agent()
    control = RunControl()
    steps = make_steps(agent, control)
    logger = DemoLogger(DEMO_LOG_PATH)

    print("Running demo with instructions:")
    for line in instructions:
        print(f" - {line}")
    print("\nNote: actions are executed locally; no data is sent to online models.")

    toolbar = StepToolbar(steps, control, logger)
    toolbar.set_mode(mode)

    def _log_pause_change(paused: bool):
        logger.log("pause" if paused else "resume", {"mode": mode})

    def _log_stop():
        logger.log("run_end", {"mode": mode, "status": "stopped_by_user"})

    toolbar.bind_pause_change(_log_pause_change)
    toolbar.bind_stop(_log_stop)

    def _run_steps():
        try:
            logger.log("run_start", {"mode": mode, "instructions": instructions})

            with agent:
                for idx, step in enumerate(steps, start=1):
                    control.checkpoint()
                    toolbar.set_step(idx, step)

                    print(f"\n>>> Step {idx}/{len(steps)}: {step.name}")
                    if step.note:
                        print(f"    {step.note}")

                    logger.log("step_start", {"step_index": idx, "step_name": step.name, "mode": mode})

                    if mode == "manual":
                        decision = await_user_decision(step, idx, toolbar, control, logger)
                        if decision == DecisionResult.REJECT:
                            logger.log("step_skipped", {"step_index": idx, "step_name": step.name, "reason": "rejected"})
                            continue
                    else:
                        logger.log(
                            "action_proposed",
                            {
                                "step_index": idx,
                                "step_name": step.name,
                                "proposal": step.proposal,
                                "mode": "auto",
                                "wait_seconds": 0,
                            },
                        )
                        logger.log(
                            "user_response",
                            {
                                "step_index": idx,
                                "step_name": step.name,
                                "decision": DecisionResult.AUTO_ACCEPT,
                                "source": "auto_mode",
                            },
                        )

                    control.wait_until_resumed()
                    step.run()
                    toolbar.mark_step_complete(idx)
                    logger.log("step_completed", {"step_index": idx, "step_name": step.name})

                    control.sleep_with_checks(1.5)

            print("\nDemo completed.")
            toolbar.mark_completed("Completed")
            logger.log("run_end", {"mode": mode, "status": "completed"})
        except ControlInterrupted:
            toolbar.mark_completed("Stopped")
            logger.log("run_end", {"mode": mode, "status": "stopped"})

    worker = threading.Thread(target=_run_steps, daemon=True)
    worker.start()
    toolbar.run_loop()
    worker.join()


def main():
    parser = argparse.ArgumentParser(description="Offline askui VisionAgent demo runner")
    parser.add_argument(
        "--instructions",
        nargs="*",
        default=DEFAULT_INSTRUCTIONS,
        help="High-level instructions to display; execution is scripted locally.",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "manual"],
        default="auto",
        help="Run in auto mode or manual (user-approve) mode.",
    )
    args = parser.parse_args()
    run_demo(args.instructions, mode=args.mode)


if __name__ == "__main__":
    main()
