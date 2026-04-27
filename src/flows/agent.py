from __future__ import annotations

import os

from askui import VisionAgent  # type: ignore


def _can_use_askui() -> bool:
    required_vars = [
        "ASKUI_CONTROLLER_PATH",
        "ASKUI_INSTALLATION_DIRECTORY",
        "ASKUI_COMPONENT_REGISTRY_FILE",
    ]
    return any(var in os.environ for var in required_vars)


def _enable_fast_mouse(agent: VisionAgent) -> None:
    os_tool = agent.tools.os
    original_mouse_move = os_tool.mouse_move

    # Controller backends support explicit delay configuration.
    if hasattr(os_tool, "set_mouse_delay"):
        try:
            os_tool.set_mouse_delay(0)
        except Exception:  # noqa: BLE001
            pass

    def _fast_mouse_move(x: int, y: int) -> None:
        x_i, y_i = int(x), int(y)

        # AskUI controller: bypass 500ms move animation.
        if hasattr(os_tool, "set_mouse_position"):
            try:
                os_tool.set_mouse_position(x_i, y_i)
                return
            except Exception:  # noqa: BLE001
                pass

        # Pynput backend: direct cursor assignment avoids wrapper sleeps.
        mouse = getattr(os_tool, "_mouse", None)
        if mouse is not None:
            try:
                mouse.position = (x_i, y_i)
                return
            except Exception:  # noqa: BLE001
                pass

        original_mouse_move(x_i, y_i)

    os_tool.mouse_move = _fast_mouse_move  # type: ignore[method-assign]


def choose_agent() -> VisionAgent:
    if not _can_use_askui():
        missing = "ASKUI_CONTROLLER_PATH / ASKUI_INSTALLATION_DIRECTORY / ASKUI_COMPONENT_REGISTRY_FILE"
        raise RuntimeError(f"AskUI controller not configured: set {missing}")

    # AskUI telemetry off (AskUI uses ASKUI__VA__TELEMETRY__ENABLED; keep your old one too)
    os.environ["ASKUI__VA__TELEMETRY__ENABLED"] = "False"
    os.environ["ASKUI_TELEMETRY_ENABLED"] = "false"

    # Prevent accidental cloud usage
    os.environ.pop("ANTHROPIC_API_KEY", None)

    # Point AskUI's "tars" model to your local endpoint
    os.environ.setdefault("TARS_URL", "http://127.0.0.1:8080/v1")
    os.environ.setdefault("TARS_API_KEY", "local-no-key")
    os.environ.setdefault("TARS_MODEL_NAME", "ui-tars")

    agent = VisionAgent(model="tars")
    _enable_fast_mouse(agent)
    return agent
