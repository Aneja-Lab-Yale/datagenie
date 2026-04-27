"""DataGenie Ghost Mouse prototype

This module implements a small prototype that shows a "ghost" mouse cursor
overlay at a user-specified screen coordinate, runs a short click animation
(repeated pulses), and optionally performs a real mouse click if the user
approves the recommendation (presses Enter). The overlay can be cancelled
by the user clicking anywhere or by timing out.

Primary components:
 - Config: simple dataclass storing behavior parameters
 - JsonlLogger: append-only JSONL logger for recommended and real actions
 - MouseAction/KeyboardAction: structured action definitions
 - GhostMouseOverlay/GhostKeyboardOverlay: PyQt overlays for suggestions
 - GhostActionComposer: sequences multiple suggested actions
 - InputMonitors: global listeners (pynput) capturing Enter and mouse clicks

Notes about permissions on macOS:
 - The system may print a message like
   "This process is not trusted! Input event monitoring will not be possible..."
   even when events are delivered. To be robust, add both your Terminal/IDE
   and the Python interpreter (if possible) to Accessibility and Input
   Monitoring in System Settings and restart them.

This file is intentionally small and self-contained for easy extension into a
background service (examples: system tray/menubar app, LaunchAgent/launchd,
or a small user daemon). See the end of this file for suggestions.
"""

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union
from enum import Enum

from PyQt6 import QtCore, QtGui, QtWidgets

from pynput import keyboard, mouse
from pynput.mouse import Controller as MouseController, Button


@dataclass
class Config:
    """Configuration for the ghost mouse behavior.

    Attributes
    ----------
    x, y:
        Target screen coordinates (pixels) where the ghost cursor will converge.
    timeout_s:
        How long (seconds) before the overlay auto-cancels if no action is taken.
    click_repeats:
        Number of visual click-pulse animations to show (these are NOT real clicks).
    click_interval_s:
        Seconds between consecutive click pulses.
    move_duration_s:
        How long the ghost cursor takes to move from the current cursor
        position to the target (seconds).
    log_path:
        Path to the JSONL log file used to record recommended and real events.
    """
    x: int
    y: int
    timeout_s: float = 10.0
    click_repeats: int = 3
    click_interval_s: float = 3.0  # one click pulse every few seconds
    move_duration_s: float = 0.6   # ghost cursor travel time
    log_path: Path = Path("logs/ghost_mouse_log.jsonl")


class MouseActionType(str, Enum):
    MOVE = "move"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    RIGHT_CLICK = "right_click"
    SCROLL_UP = "scroll_up"
    SCROLL_DOWN = "scroll_down"
    DRAG = "drag"


@dataclass
class MouseAction:
    kind: MouseActionType
    position: Tuple[int, int]
    button: str = "left"
    end_position: Optional[Tuple[int, int]] = None
    scroll_repeats: int = 1

    def description(self) -> str:
        if self.kind == MouseActionType.DRAG and self.end_position:
            return f"Drag {self.button} from {self.position} to {self.end_position}"
        if self.kind in (MouseActionType.SCROLL_UP, MouseActionType.SCROLL_DOWN):
            direction = "up" if self.kind == MouseActionType.SCROLL_UP else "down"
            return f"Scroll {direction} {self.scroll_repeats} steps at {self.position}"
        if self.kind == MouseActionType.MOVE:
            return f"Move cursor to {self.position}"
        return f"{self.kind.value.replace('_', ' ').title()} at {self.position} ({self.button})"


class KeyboardActionType(str, Enum):
    PRESS = "press"
    TEXT = "text"


@dataclass
class KeyboardAction:
    kind: KeyboardActionType
    keys: Optional[str] = None
    text: Optional[str] = None
    timeout_s: float = 10.0

    def description(self) -> str:
        if self.kind == KeyboardActionType.TEXT:
            return f"Type text: {self.text!r}"
        return f"Press keys: {self.keys}"


GhostAction = Union[MouseAction, KeyboardAction]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JsonlLogger:
    """Simple append-only JSONL logger used by the prototype.

    Each record is a single JSON object on a line with fields:
      - ts_utc: ISO-8601 UTC timestamp
      - event_type: semantic type (e.g. recommended_action, user_action, system_action)
      - ...payload: additional event-specific fields

    The logger ensures the parent directory exists and appends records safely.
    """
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event_type: str, payload: dict):
        record = {
            "ts_utc": utc_now_iso(),
            "event_type": event_type,
            **payload,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


class GhostMouseOverlay(QtWidgets.QWidget):
    """
    Transparent always-on-top overlay that draws a "ghost mouse" sprite and click pulse animation.
    """
    cancel_requested = QtCore.pyqtSignal(str)  # reason
    approve_requested = QtCore.pyqtSignal()    # user pressed Enter

    def __init__(self, cfg: Config, logger: JsonlLogger, mouse_action: MouseAction):
        super().__init__()
        self.cfg = cfg
        self.logger = logger
        self.mouse_action = mouse_action
        self._timed_out = False

        self.setWindowTitle("DataGenie Ghost Mouse Overlay")

        # Fullscreen transparent overlay
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool  # avoids dock/taskbar icon sometimes
            | QtCore.Qt.WindowType.WindowTransparentForInput  # click-through on macOS
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        screen = QtWidgets.QApplication.primaryScreen()
        geom = screen.geometry()
        self.setGeometry(geom)

        # Animation state
        self.start_time = time.monotonic()
        self.ghost_visible = True

        # ghost cursor current position (starts at current real cursor position)
        mc = MouseController()
        rx, ry = mc.position
        self.ghost_pos = QtCore.QPointF(float(rx), float(ry))
        self.ghost_target = QtCore.QPointF(float(cfg.x), float(cfg.y))

        # click pulse state
        self.click_count_done = 0
        self.last_click_pulse_t = None  # monotonic timestamp for last pulse start
        self.pulse_active = False

        # Timers
        self.repaint_timer = QtCore.QTimer(self)
        self.repaint_timer.timeout.connect(self._tick)
        self.repaint_timer.start(16)  # ~60fps

        self._movement_start_t = time.monotonic()
        self._movement_done = False

        # Log the recommendation immediately
        self.logger.log(
            "recommended_action",
            {
                "action": mouse_action.kind.value,
                "button": mouse_action.button,
                "x": cfg.x,
                "y": cfg.y,
                "end_position": mouse_action.end_position,
                "scroll_repeats": mouse_action.scroll_repeats,
                "timeout_s": cfg.timeout_s,
                "click_repeats": cfg.click_repeats,
            }
        )

    def _tick(self):
        now = time.monotonic()
        elapsed = now - self.start_time

        # Timeout => cancel overlay
        if not self._timed_out and elapsed >= self.cfg.timeout_s:
            self._timed_out = True
            self.cancel_requested.emit("timeout")
            return
        if self._timed_out:
            return

        # Move ghost cursor to target over move_duration_s
        if not self._movement_done:
            t = (now - self._movement_start_t) / max(self.cfg.move_duration_s, 1e-6)
            if t >= 1.0:
                t = 1.0
                self._movement_done = True
            # Smoothstep easing
            t2 = t * t * (3 - 2 * t)
            nx = self.ghost_pos.x() + (self.ghost_target.x() - self.ghost_pos.x()) * t2
            ny = self.ghost_pos.y() + (self.ghost_target.y() - self.ghost_pos.y()) * t2
            self.ghost_pos = QtCore.QPointF(nx, ny)

        # Start click pulses after reaching target
        if self._movement_done and self.click_count_done < self.cfg.click_repeats:
            if self.last_click_pulse_t is None:
                # start first pulse immediately
                self.last_click_pulse_t = now
                self.pulse_active = True
            else:
                # pulse lasts ~0.5s, then wait until interval
                pulse_age = now - self.last_click_pulse_t
                if pulse_age >= 0.5:
                    self.pulse_active = False
                # schedule next pulse
                if (now - self.last_click_pulse_t) >= self.cfg.click_interval_s:
                    self.last_click_pulse_t = now
                    self.pulse_active = True
                    self.click_count_done += 1

        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent):
        if not self.ghost_visible:
            return

        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

        x = self.ghost_pos.x()
        y = self.ghost_pos.y()

        # Draw a simple ghost cursor sprite:
        # - Outer soft circle
        # - Inner pointer-ish triangle
        # - Small highlight
        outer_radius = 14.0
        glow_radius = 26.0

        # Glow
        glow_grad = QtGui.QRadialGradient(QtCore.QPointF(x, y), glow_radius)
        glow_grad.setColorAt(0.0, QtGui.QColor(120, 170, 255, 90))
        glow_grad.setColorAt(1.0, QtGui.QColor(120, 170, 255, 0))
        painter.setBrush(QtGui.QBrush(glow_grad))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawEllipse(QtCore.QPointF(x, y), glow_radius, glow_radius)

        # Body
        painter.setBrush(QtGui.QColor(210, 235, 255, 190))
        painter.setPen(QtGui.QPen(QtGui.QColor(120, 170, 255, 220), 2))
        painter.drawEllipse(QtCore.QPointF(x, y), outer_radius, outer_radius)

        # Pointer triangle
        tri = QtGui.QPolygonF([
            QtCore.QPointF(x + 6, y + 18),
            QtCore.QPointF(x + 16, y + 8),
            QtCore.QPointF(x + 8, y + 6),
        ])
        painter.setBrush(QtGui.QColor(210, 235, 255, 200))
        painter.setPen(QtGui.QPen(QtGui.QColor(120, 170, 255, 220), 2))
        painter.drawPolygon(tri)

        # Highlight dot
        painter.setBrush(QtGui.QColor(255, 255, 255, 200))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawEllipse(QtCore.QPointF(x - 5, y - 5), 3.5, 3.5)

        # Click pulse animation (expanding ring)
        if self.pulse_active and self.last_click_pulse_t is not None:
            age = time.monotonic() - self.last_click_pulse_t
            # 0 -> 0.5s
            t = min(max(age / 0.5, 0.0), 1.0)
            ring_r = outer_radius + 6 + 26 * t
            alpha = int(180 * (1.0 - t))
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor(120, 170, 255, alpha), 3))
            painter.drawEllipse(QtCore.QPointF(self.cfg.x, self.cfg.y), ring_r, ring_r)

        # Instruction text near the target
        text = self._instruction_text()
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 220)))
        font = QtGui.QFont()
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)

        # draw a subtle text background
        metrics = QtGui.QFontMetrics(font)
        w = metrics.horizontalAdvance(text) + 18
        h = metrics.height() + 12
        tx = int(self.cfg.x + 22)
        ty = int(self.cfg.y + 22)

        painter.setBrush(QtGui.QColor(0, 0, 0, 130))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QtCore.QRect(tx, ty, w, h), 10, 10)

        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 230)))
        painter.drawText(tx + 9, ty + h - 7, text)

    def _instruction_text(self) -> str:
        if self.mouse_action.kind == MouseActionType.MOVE:
            action_text = "move"
        elif self.mouse_action.kind == MouseActionType.DRAG:
            action_text = "drag"
        elif self.mouse_action.kind in (MouseActionType.SCROLL_UP, MouseActionType.SCROLL_DOWN):
            direction = "up" if self.mouse_action.kind == MouseActionType.SCROLL_UP else "down"
            action_text = f"scroll {direction}"
        else:
            action_text = self.mouse_action.kind.value.replace("_", " ")
        return f"Press Enter to approve {action_text} • Click anywhere to cancel"


class GhostKeyboardOverlay(QtWidgets.QWidget):
    """
    Text-only overlay for keyboard suggestions (press/text).
    """
    cancel_requested = QtCore.pyqtSignal(str)
    approve_requested = QtCore.pyqtSignal()

    def __init__(self, keyboard_action: KeyboardAction, logger: JsonlLogger):
        super().__init__()
        self.keyboard_action = keyboard_action
        self.logger = logger
        self._timed_out = False
        self.setWindowTitle("DataGenie Ghost Keyboard Overlay")
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        screen = QtWidgets.QApplication.primaryScreen()
        self.setGeometry(screen.geometry())

        self.start_time = time.monotonic()
        self.repaint_timer = QtCore.QTimer(self)
        self.repaint_timer.timeout.connect(self._tick)
        self.repaint_timer.start(16)

        self.logger.log(
            "recommended_action",
            {"action": keyboard_action.kind.value, "keys": keyboard_action.keys, "text": keyboard_action.text, "timeout_s": keyboard_action.timeout_s},
        )

    def _tick(self):
        elapsed = time.monotonic() - self.start_time
        if not self._timed_out and elapsed >= self.keyboard_action.timeout_s:
            self._timed_out = True
            self.cancel_requested.emit("timeout")
            return
        if self._timed_out:
            return

        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

        screen_geom = self.geometry()
        cx = screen_geom.width() // 2
        cy = screen_geom.height() // 2

        title = "Ghost Keyboard Suggestion"
        subtitle = self.keyboard_action.description()
        footer = "Press Enter to approve • Click anywhere to cancel"

        font_title = QtGui.QFont()
        font_title.setPointSize(14)
        font_title.setBold(True)
        font_body = QtGui.QFont()
        font_body.setPointSize(12)

        painter.setFont(font_body)
        metrics = QtGui.QFontMetrics(font_body)
        max_width = max(metrics.horizontalAdvance(subtitle), metrics.horizontalAdvance(footer)) + 40
        title_metrics = QtGui.QFontMetrics(font_title)
        max_width = max(max_width, title_metrics.horizontalAdvance(title) + 40)

        total_height = title_metrics.height() + metrics.height() * 2 + 32
        rect = QtCore.QRect(cx - max_width // 2, cy - total_height // 2, max_width, total_height)

        painter.setBrush(QtGui.QColor(10, 15, 30, 180))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 12, 12)

        painter.setPen(QtGui.QPen(QtGui.QColor(180, 210, 255, 240)))
        painter.setFont(font_title)
        painter.drawText(rect.adjusted(16, 18, -16, -16), QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft, title)

        painter.setPen(QtGui.QPen(QtGui.QColor(230, 240, 255, 240)))
        painter.setFont(font_body)
        painter.drawText(rect.adjusted(16, 18 + title_metrics.height(), -16, -16), QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft, subtitle)

        painter.setPen(QtGui.QPen(QtGui.QColor(190, 200, 220, 220)))
        painter.drawText(rect.adjusted(16, rect.height() - 32, -16, -12), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignBottom, footer)

class InputMonitors(QtCore.QObject):
    """
    Global listeners:
      - Enter => approve
      - Any mouse click anywhere => cancel
    """
    approve = QtCore.pyqtSignal()
    cancel = QtCore.pyqtSignal(str)

    def __init__(self, cfg: Config, logger: JsonlLogger):
        super().__init__()
        self.cfg = cfg
        self.logger = logger
        self._kb_listener = None
        self._mouse_listener = None
        self._armed = False  # gate to avoid firing multiple times per action

    def arm(self):
        """Allow the next approve/cancel event to be emitted."""
        self._armed = True

    def disarm(self):
        """Ignore further events until re-armed."""
        self._armed = False

    def start(self):
        def on_press(key):
            if not self._armed:
                return

            # Log key presses (user actions)
            try:
                k = key.char
            except Exception:
                k = str(key)

            self.logger.log("user_action", {"type": "key_press", "key": k})

            if key in (keyboard.Key.enter, keyboard.KeyCode.from_char("\r"), keyboard.KeyCode.from_char("\n")):
                self.disarm()
                self.approve.emit()

        def on_click(x, y, button, pressed):
            if not self._armed or not pressed:
                return

            self.logger.log("user_action", {"type": "mouse_click", "x": x, "y": y, "button": str(button)})
            self.disarm()
            self.cancel.emit("user_mouse_click")

        self._kb_listener = keyboard.Listener(on_press=on_press)
        self._mouse_listener = mouse.Listener(on_click=on_click)

        self.arm()
        self._kb_listener.start()
        self._mouse_listener.start()

    def stop(self):
        try:
            if self._kb_listener is not None:
                self._kb_listener.stop()
        except Exception:
            pass
        try:
            if self._mouse_listener is not None:
                self._mouse_listener.stop()
        except Exception:
            pass


def _mouse_button_from_str(name: str) -> Button:
    mapping = {
        "left": Button.left,
        "right": Button.right,
        "middle": Button.middle,
    }
    return mapping.get(name.lower(), Button.left)


def perform_mouse_action(action: MouseAction, logger: JsonlLogger):
    mc = MouseController()
    button = _mouse_button_from_str(action.button)
    x, y = action.position

    def _move_target(tx: int, ty: int):
        logger.log("system_action", {"action": "move_mouse", "x": tx, "y": ty})
        mc.position = (tx, ty)
        time.sleep(0.03)

    _move_target(x, y)

    if action.kind == MouseActionType.MOVE:
        return

    if action.kind == MouseActionType.CLICK:
        logger.log("system_action", {"action": "mouse_click", "x": x, "y": y, "button": action.button, "count": 1})
        mc.click(button, 1)
        return

    if action.kind == MouseActionType.DOUBLE_CLICK:
        logger.log("system_action", {"action": "mouse_click", "x": x, "y": y, "button": action.button, "count": 2})
        mc.click(button, 2)
        return

    if action.kind == MouseActionType.RIGHT_CLICK:
        logger.log("system_action", {"action": "mouse_click", "x": x, "y": y, "button": "right", "count": 1})
        mc.click(_mouse_button_from_str("right"), 1)
        return

    if action.kind in (MouseActionType.SCROLL_UP, MouseActionType.SCROLL_DOWN):
        delta = action.scroll_repeats if action.kind == MouseActionType.SCROLL_UP else -action.scroll_repeats
        logger.log("system_action", {"action": "scroll", "x": x, "y": y, "delta": delta})
        mc.scroll(0, delta)
        return

    if action.kind == MouseActionType.DRAG:
        if action.end_position is None:
            raise ValueError("Drag action requires end_position")
        ex, ey = action.end_position
        logger.log("system_action", {"action": "drag_start", "x": x, "y": y, "button": action.button})
        mc.press(button)
        time.sleep(0.02)
        _move_target(ex, ey)
        time.sleep(0.02)
        mc.release(button)
        logger.log("system_action", {"action": "drag_end", "x": ex, "y": ey, "button": action.button})
        return

    raise ValueError(f"Unsupported mouse action: {action.kind}")


def _key_token_to_key(token: str):
    mapping = {
        "cmd": keyboard.Key.cmd,
        "command": keyboard.Key.cmd,
        "ctrl": keyboard.Key.ctrl,
        "control": keyboard.Key.ctrl,
        "shift": keyboard.Key.shift,
        "alt": keyboard.Key.alt,
        "option": keyboard.Key.alt,
        "enter": keyboard.Key.enter,
        "tab": keyboard.Key.tab,
        "space": keyboard.Key.space,
        "esc": keyboard.Key.esc,
        "escape": keyboard.Key.esc,
    }
    key_lower = token.lower()
    if key_lower in mapping:
        return mapping[key_lower]
    if len(token) == 1:
        return keyboard.KeyCode.from_char(token)
    return keyboard.KeyCode.from_char(token[-1])  # fallback best-effort


def perform_keyboard_action(action: KeyboardAction, logger: JsonlLogger):
    kc = keyboard.Controller()
    if action.kind == KeyboardActionType.PRESS:
        if not action.keys:
            raise ValueError("Press action requires keys")
        tokens = [t.strip() for t in action.keys.split("+") if t.strip()]
        key_objs = [_key_token_to_key(t) for t in tokens]
        logger.log("system_action", {"action": "keyboard_press", "keys": tokens})
        for k in key_objs:
            kc.press(k)
        for k in reversed(key_objs):
            kc.release(k)
        return

    if action.kind == KeyboardActionType.TEXT:
        if action.text is None:
            raise ValueError("Text action requires text")
        logger.log("system_action", {"action": "keyboard_text", "text": action.text})
        kc.type(action.text)
        return

    raise ValueError(f"Unsupported keyboard action: {action.kind}")


class GhostActionComposer(QtCore.QObject):
    """
    Runs a sequence of ghost suggestions (mouse or keyboard) back-to-back.
    Each action shows the appropriate overlay, waits for Enter approval or a cancel/timeout,
    and then advances to the next action.
    """

    def __init__(self, actions: Sequence[GhostAction], base_mouse_cfg: Config, logger: JsonlLogger):
        super().__init__()
        self.actions: List[GhostAction] = list(actions)
        self.base_mouse_cfg = base_mouse_cfg
        self.logger = logger
        self._current_overlay: Optional[QtWidgets.QWidget] = None
        self._monitors: Optional[InputMonitors] = None
        self._current_action: Optional[GhostAction] = None
        self._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        self._app.setQuitOnLastWindowClosed(False)

    def start(self):
        # One set of listeners for the entire sequence to avoid macOS TSM/dispatch churn.
        self._monitors = InputMonitors(self.base_mouse_cfg, self.logger)
        self._monitors.cancel.connect(lambda reason: self._on_cancel(reason))
        self._monitors.approve.connect(self._on_approve)
        self._monitors.start()

        self._start_next_action()
        self._app.aboutToQuit.connect(self._stop_monitors)
        self._app.exec()

    def _start_next_action(self):
        if self._current_overlay is not None:
            self._current_overlay.close()
        self._current_overlay = None
        self._current_action = None

        if self._monitors:
            self._monitors.arm()

        if not self.actions:
            self._app.quit()
            return

        action = self.actions.pop(0)
        self._current_action = action

        if isinstance(action, MouseAction):
            # Less visual pulsing for non-click actions.
            click_repeats = self.base_mouse_cfg.click_repeats if action.kind in (
                MouseActionType.CLICK,
                MouseActionType.DOUBLE_CLICK,
                MouseActionType.RIGHT_CLICK,
            ) else 0
            cfg = replace(
                self.base_mouse_cfg,
                x=action.position[0],
                y=action.position[1],
                click_repeats=click_repeats,
            )
            overlay = GhostMouseOverlay(cfg, self.logger, action)
        else:
            overlay = GhostKeyboardOverlay(action, self.logger)

        self._current_overlay = overlay
        overlay.cancel_requested.connect(lambda reason: self._on_cancel(reason))
        overlay.approve_requested.connect(self._on_approve)
        overlay.show()

    def _stop_monitors(self):
        try:
            if self._monitors:
                self._monitors.stop()
        finally:
            self._monitors = None

    def _finish_action(self, end_reason: str):
        if self._monitors:
            self._monitors.disarm()

        if self._current_overlay:
            self.logger.log("overlay_end", {"reason": end_reason, "action": self._describe_current_action()})
            self._current_overlay.close()
            self._current_overlay = None

        if not self.actions:
            self._stop_monitors()
            self._app.quit()
            return

        QtCore.QTimer.singleShot(0, self._start_next_action)

    def _on_cancel(self, reason: str):
        self.logger.log("approval", {"approved": False, "action": self._describe_current_action(), "reason": reason})
        self._finish_action(reason)

    def _on_approve(self):
        if self._current_action is None:
            return
        self.logger.log("approval", {"approved": True, "action": self._describe_current_action()})
        try:
            if isinstance(self._current_action, MouseAction):
                perform_mouse_action(self._current_action, self.logger)
            else:
                perform_keyboard_action(self._current_action, self.logger)
        finally:
            self._finish_action("approved")

    def _describe_current_action(self) -> Optional[str]:
        if self._current_action is None:
            return None
        if isinstance(self._current_action, MouseAction):
            return self._current_action.description()
        return self._current_action.description()


# Entry point: parses CLI arguments, creates the overlays/input listeners,
# and runs the Qt event loop. For a user-facing background service consider:
#  - Packaging this as a small menubar/tray app (PyQt supports QSystemTrayIcon)
#  - Running a lightweight LaunchAgent on macOS to start a per-user agent
#  - Creating a small wrapper that listens on IPC/HTTP so other tools can
#    request ghost clicks without needing to shell out every time
def main():
    parser = argparse.ArgumentParser(description="DataGenie Ghost Mouse Prototype")
    parser.add_argument(
        "--action",
        choices=[a.value for a in MouseActionType] + [a.value for a in KeyboardActionType],
        default=MouseActionType.CLICK.value,
        help="Action to suggest",
    )
    parser.add_argument("--x", type=int, help="Target screen x coordinate (pixels)")
    parser.add_argument("--y", type=int, help="Target screen y coordinate (pixels)")
    parser.add_argument("--end-x", type=int, help="End x for drag actions")
    parser.add_argument("--end-y", type=int, help="End y for drag actions")
    parser.add_argument("--button", choices=["left", "middle", "right"], default="left", help="Mouse button")
    parser.add_argument("--scroll-repeats", type=int, default=3, help="Scroll amount (default: 3)")
    parser.add_argument("--timeout", type=float, default=10.0, help="Timeout seconds (default: 10)")
    parser.add_argument("--repeats", type=int, default=3, help="Number of click pulse repeats (default: 3)")
    parser.add_argument("--interval", type=float, default=3.0, help="Seconds between pulses (default: 3)")
    parser.add_argument("--move-duration", type=float, default=0.6, help="Ghost cursor travel time (seconds)")
    parser.add_argument("--keys", type=str, help="Keyboard combo for press action, e.g. cmd+x")
    parser.add_argument("--text", type=str, help="Keyboard text for typing")
    parser.add_argument("--demo-sequence", action="store_true", help="Run built-in demo sequence")
    args = parser.parse_args()

    log_path = Path(os.environ.get("DATAGENIE_LOG", "logs/ghost_mouse_log.jsonl"))
    base_cfg = Config(
        x=args.x or 0,
        y=args.y or 0,
        timeout_s=args.timeout,
        click_repeats=args.repeats,
        click_interval_s=args.interval,
        move_duration_s=args.move_duration,
        log_path=log_path,
    )
    logger = JsonlLogger(log_path)

    if args.demo_sequence:
        actions = [
            MouseAction(MouseActionType.CLICK, position=(800, 450), button="left"),
            KeyboardAction(KeyboardActionType.TEXT, text="Hello", timeout_s=args.timeout),
            MouseAction(MouseActionType.DOUBLE_CLICK, position=(800, 450), button="left"),
            KeyboardAction(KeyboardActionType.PRESS, keys="cmd+x", timeout_s=args.timeout),
            MouseAction(MouseActionType.MOVE, position=(1200, 600)),
            KeyboardAction(KeyboardActionType.PRESS, keys="cmd+v", timeout_s=args.timeout),
        ]
    else:
        action_name = args.action
        actions: List[GhostAction] = []

        if action_name in [a.value for a in MouseActionType]:
            if args.x is None or args.y is None:
                parser.error("--x and --y are required for mouse actions")
            position = (args.x, args.y)
            if action_name == MouseActionType.DRAG.value:
                if args.end_x is None or args.end_y is None:
                    parser.error("--end-x and --end-y are required for drag")
                actions.append(
                    MouseAction(
                        MouseActionType.DRAG,
                        position=position,
                        end_position=(args.end_x, args.end_y),
                        button=args.button,
                    )
                )
            elif action_name in (MouseActionType.SCROLL_UP.value, MouseActionType.SCROLL_DOWN.value):
                kind = MouseActionType.SCROLL_UP if action_name == MouseActionType.SCROLL_UP.value else MouseActionType.SCROLL_DOWN
                actions.append(MouseAction(kind, position=position, scroll_repeats=args.scroll_repeats))
            elif action_name == MouseActionType.MOVE.value:
                actions.append(MouseAction(MouseActionType.MOVE, position=position))
            elif action_name == MouseActionType.DOUBLE_CLICK.value:
                actions.append(MouseAction(MouseActionType.DOUBLE_CLICK, position=position, button=args.button))
            elif action_name == MouseActionType.RIGHT_CLICK.value:
                actions.append(MouseAction(MouseActionType.RIGHT_CLICK, position=position, button=args.button))
            else:
                actions.append(MouseAction(MouseActionType.CLICK, position=position, button=args.button))
        else:
            keyboard_kind = KeyboardActionType.PRESS if action_name == KeyboardActionType.PRESS.value else KeyboardActionType.TEXT
            if keyboard_kind == KeyboardActionType.PRESS and not args.keys:
                parser.error("--keys is required for keyboard press")
            if keyboard_kind == KeyboardActionType.TEXT and args.text is None:
                parser.error("--text is required for keyboard text")
            actions.append(
                KeyboardAction(
                    keyboard_kind,
                    keys=args.keys,
                    text=args.text,
                    timeout_s=args.timeout,
                )
            )

    composer = GhostActionComposer(actions, base_cfg, logger)
    composer.start()


if __name__ == "__main__":
    main()
