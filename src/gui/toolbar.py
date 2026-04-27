from __future__ import annotations

import os
import signal
import time
import tkinter as tk
from tkinter import ttk
from typing import List, Optional

from ..core.logging import DemoLogger
from ..core.models import DemoStep
from ..core.state_machine import RunControl


class StepToolbar:
    """Always-on-top toolbar for controlling the scripted steps."""

    def __init__(
        self,
        steps: List[DemoStep],
        control: RunControl,
        logger: DemoLogger,
        *,
        full_mode: bool = False,
        emergency_hotkey_label: str = "Ctrl+Alt+Q",
    ):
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

        width, height = 380, 300
        self._full_height = height
        self._compact_height = 185
        self._compact = not full_mode
        self.emergency_hotkey_label = emergency_hotkey_label
        screen_w = self.root.winfo_screenwidth()
        x = max(screen_w - width - 20, 0)
        y = 20
        self.root.geometry(f"{width}x{self._compact_height}+{x}+{y}")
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
        self.patient_progress_var = tk.StringVar(
            value="Patient Row: 0/0   Estimated Time Remaining: ? hrs ? min"
        )
        self.action_vars = [
            tk.StringVar(value=""),
            tk.StringVar(value=""),
            tk.StringVar(value=""),
        ]
        self._last_patient_row_seen: int | None = None
        self._last_patient_row_at: float | None = None
        self._ema_seconds_per_row: float | None = None
        self._eta_alpha = 0.25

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

        header = tk.Frame(container, bg=card)
        header.pack(fill=tk.X)

        title = tk.Label(
            header,
            text="AskUI demo",
            font=("Menlo", 12, "bold"),
            bg=card,
            fg=text_main,
        )
        title.pack(side=tk.LEFT)

        mode_label = tk.Label(
            header,
            textvariable=self.mode_var,
            font=("Menlo", 9),
            bg=card,
            fg=text_sub,
        )
        mode_label.pack(side=tk.RIGHT)

        self.progress_frame = tk.Frame(container, bg=card)
        self.progress_frame.pack(fill=tk.X, pady=(12, 4))

        self.step_label = tk.Label(
            self.progress_frame,
            textvariable=self.step_var,
            font=("Menlo", 10),
            bg=card,
            fg=text_main,
        )
        self.step_label.pack(anchor="w")

        self.progress = ttk.Progressbar(
            self.progress_frame,
            style="Overlay.Horizontal.TProgressbar",
            orient=tk.HORIZONTAL,
            length=320,
            mode="determinate",
            maximum=self.total_steps,
        )
        self.progress.pack(fill=tk.X, pady=(4, 0))

        self.patient_progress_label = tk.Label(
            self.progress_frame,
            textvariable=self.patient_progress_var,
            font=("Menlo", 9),
            bg=card,
            fg=text_sub,
        )
        self.patient_progress_label.pack(anchor="w", pady=(6, 0))

        self.patient_progress = ttk.Progressbar(
            self.progress_frame,
            style="Overlay.Horizontal.TProgressbar",
            orient=tk.HORIZONTAL,
            length=320,
            mode="determinate",
            maximum=1,
        )
        self.patient_progress.pack(fill=tk.X, pady=(4, 0))

        self.hotkey_hint_label = tk.Label(
            self.progress_frame,
            text=f"Emergency Stop: {self.emergency_hotkey_label}",
            font=("Menlo", 9),
            bg=card,
            fg="#fbbf24",
        )
        self.hotkey_hint_label.pack(anchor="w", pady=(6, 0))

        self.desc_label = tk.Label(
            container,
            textvariable=self.desc_var,
            font=("Menlo", 10),
            bg=card,
            fg=text_main,
            wraplength=320,
            justify=tk.LEFT,
        )
        self.desc_label.pack(anchor="w", pady=(10, 2))

        self.status_label = tk.Label(
            container,
            textvariable=self.status_var,
            font=("Menlo", 9),
            bg=card,
            fg=text_sub,
        )

        self.proposal_box = tk.Frame(container, bg=card)

        self.proposal_label = tk.Label(
            self.proposal_box,
            textvariable=self.proposal_var,
            font=("Menlo", 9),
            bg=card,
            fg="#fbbf24",
            wraplength=320,
            justify=tk.LEFT,
        )
        self.proposal_label.pack(anchor="w")

        self.countdown_label = tk.Label(
            self.proposal_box,
            textvariable=self.countdown_var,
            font=("Menlo", 9),
            bg=card,
            fg="#94a3b8",
        )
        self.countdown_label.pack(anchor="w")

        self.action_box = tk.Frame(container, bg=card)
        action_title = tk.Label(
            self.action_box,
            text="Recent actions",
            font=("Menlo", 9, "bold"),
            bg=card,
            fg=text_sub,
        )
        action_title.pack(anchor="w")
        self.action_labels = []
        for var in self.action_vars:
            label = tk.Label(
                self.action_box,
                textvariable=var,
                font=("Menlo", 9),
                bg=card,
                fg="#a5b4fc",
                wraplength=320,
                justify=tk.LEFT,
            )
            label.pack(anchor="w")
            self.action_labels.append(label)

        self.button_row = tk.Frame(container, bg=card)

        self.pause_btn = tk.Button(
            self.button_row,
            text="II Pause",
            font=("Menlo", 10, "bold"),
            bg="#334155",
            fg=text_main,
            activebackground="#475569",
            activeforeground=text_main,
            relief=tk.FLAT,
            command=self.toggle_pause,
            width=12,
        )
        self.pause_btn.pack(side=tk.LEFT)

        self.accept_btn = tk.Button(
            self.button_row,
            text="Accept",
            font=("Menlo", 10, "bold"),
            bg=accent,
            fg="#052e16",
            activebackground="#16a34a",
            activeforeground="#052e16",
            relief=tk.FLAT,
            width=8,
        )
        self.accept_btn.pack(side=tk.LEFT, padx=(10, 0))

        self.reject_btn = tk.Button(
            self.button_row,
            text="Reject",
            font=("Menlo", 10, "bold"),
            bg="#f97316",
            fg="#fff7ed",
            activebackground="#fb923c",
            activeforeground="#fff7ed",
            relief=tk.FLAT,
            width=8,
        )
        self.reject_btn.pack(side=tk.LEFT, padx=(6, 0))

        self.stop_btn = tk.Button(
            self.button_row,
            text="Stop",
            font=("Menlo", 10, "bold"),
            bg=danger,
            fg="#fff5f5",
            activebackground="#dc2626",
            activeforeground="#fff5f5",
            relief=tk.FLAT,
            command=self.stop,
            width=8,
        )
        self.stop_btn.pack(side=tk.RIGHT)

        if self._compact:
            self.root.geometry(
                f"{width}x{self._compact_height}+{x}+{y}"
            )
            self.status_label.pack(anchor="w")
        else:
            self.root.geometry(
                f"{width}x{self._full_height}+{x}+{y}"
            )
            self.status_label.pack(anchor="w")
            self.proposal_box.pack(fill=tk.X, pady=(8, 0))
            self.action_box.pack(fill=tk.X, pady=(8, 0))
            self.button_row.pack(fill=tk.X, pady=(12, 0))

    def _enforce_topmost(self) -> None:
        if self._closed:
            return
        self.root.attributes("-topmost", True)
        self.root.after(1000, self._enforce_topmost)

    def set_step(self, index: int, step: DemoStep) -> None:
        def update() -> None:
            self.step_var.set(f"Step {index}/{self.total_steps}")
            self.desc_var.set(step.name)
            self.status_var.set("In progress")
            self.status_label.config(fg="#38bdf8")
            self.proposal_var.set("")
            self.countdown_var.set("")
        self.root.after(0, update)

    def set_patient_count(self, count: int) -> None:
        return

    def set_patient_progress(self, current: int, total: int) -> None:
        def update() -> None:
            safe_total = max(total, 1)
            clamped_current = min(max(current, 0), safe_total)

            now = time.time()
            previous_row = self._last_patient_row_seen
            if previous_row is None:
                self._last_patient_row_seen = clamped_current
                self._last_patient_row_at = now
            elif clamped_current > previous_row:
                if self._last_patient_row_at is not None:
                    elapsed = max(now - self._last_patient_row_at, 0.0)
                    rows_advanced = clamped_current - previous_row
                    if rows_advanced > 0:
                        sample_seconds_per_row = elapsed / rows_advanced
                        if self._ema_seconds_per_row is None:
                            self._ema_seconds_per_row = sample_seconds_per_row
                        else:
                            self._ema_seconds_per_row = (
                                self._eta_alpha * sample_seconds_per_row
                                + (1.0 - self._eta_alpha) * self._ema_seconds_per_row
                            )
                self._last_patient_row_seen = clamped_current
                self._last_patient_row_at = now

            if self._ema_seconds_per_row is None:
                eta_text = "? hrs ? min"
            else:
                remaining_rows = max(safe_total - clamped_current, 0)
                eta_seconds = self._ema_seconds_per_row * remaining_rows
                eta_minutes = int(round(eta_seconds / 60.0))
                eta_hours = eta_minutes // 60
                eta_mins = eta_minutes % 60
                eta_text = f"{eta_hours} hrs {eta_mins} min"

            self.patient_progress_var.set(
                f"Patient Row: {clamped_current}/{safe_total}   Estimated Time Remaining: {eta_text}"
            )
            self.patient_progress.configure(maximum=safe_total)
            self.patient_progress["value"] = clamped_current

        self.root.after(0, update)

    def set_mode(self, mode: str) -> None:
        def update() -> None:
            self.mode_var.set(f"Mode: {mode}")
            if mode == "manual":
                self.accept_btn.config(state=tk.NORMAL)
                self.reject_btn.config(state=tk.NORMAL)
            else:
                self.accept_btn.config(state=tk.DISABLED)
                self.reject_btn.config(state=tk.DISABLED)
        self.root.after(0, update)

    def set_proposal(self, text: str) -> None:
        self.root.after(0, lambda: self.proposal_var.set(text))

    def clear_proposal(self) -> None:
        def update() -> None:
            self.proposal_var.set("")
            self.countdown_var.set("")
        self.root.after(0, update)

    def set_countdown(self, seconds: float) -> None:
        self.root.after(0, lambda: self.countdown_var.set(f"Auto-accept in {seconds:0.1f}s"))

    def add_action(self, text: str) -> None:
        def update() -> None:
            current = [var.get() for var in self.action_vars if var.get()]
            updated = [text] + current
            updated = updated[:3]
            for var, value in zip(self.action_vars, updated, strict=False):
                var.set(value)
            for var in self.action_vars[len(updated):]:
                var.set("")
        self.root.after(0, update)

    def bind_accept(self, callback) -> None:
        self.accept_btn.config(command=callback)

    def bind_reject(self, callback) -> None:
        self.reject_btn.config(command=callback)

    def bind_pause_change(self, callback) -> None:
        self.on_pause_change = callback

    def bind_stop(self, callback) -> None:
        self.on_stop = callback

    def toggle_pause(self) -> None:
        if self.paused:
            self.control.request_resume()
            self.paused = False
            self.pause_btn.config(text="II Pause", bg="#334155", activebackground="#475569")
            self.status_var.set("Running")
            self.status_label.config(fg="#38bdf8")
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

    def mark_step_complete(self, index: int) -> None:
        def update() -> None:
            self.progress["value"] = index
        self.root.after(0, update)

    def reset_progress(self, total_steps: int) -> None:
        def update() -> None:
            self.total_steps = total_steps
            self.step_var.set(f"Step 0/{self.total_steps}")
            self.progress.configure(maximum=self.total_steps)
            self.progress["value"] = 0
        self.root.after(0, update)

    def stop(self) -> None:
        if self.on_stop:
            self.on_stop()
        os.kill(os.getpid(), signal.SIGINT)

    def mark_completed(self, message: str) -> None:
        def update() -> None:
            self.status_var.set(message)
            self.pause_btn.config(state=tk.DISABLED)
            self.stop_btn.config(state=tk.DISABLED)
            self.status_label.config(fg="#cbd5e1")
            self.progress["value"] = self.total_steps
            self.clear_proposal()
        self.root.after(0, update)
        self.close(after_ms=1200)

    def show_error(self, message: str) -> None:
        def update() -> None:
            self.status_var.set(message)
            self.status_label.config(fg="#ef4444")
            self.add_action(message)
        self.root.after(0, update)


    def close(self, after_ms: int = 0) -> None:
        if self._closed:
            return
        self._closed = True

        def _close() -> None:
            if self.root.winfo_exists():
                self.root.quit()
                self.root.destroy()

        self.root.after(after_ms, _close)

    def run_loop(self) -> None:
        self.root.mainloop()
