from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import List, Optional

from .core.logging import ActionSink, DemoLogger
from .core.models import DemoPlan
from .core.state_machine import ControlInterrupted, RunControl
from .flows.agent import choose_agent
from .flows.plan_registry import get_plan
from .gui.toolbar import StepToolbar


DEMO_LOG_PATH = Path("logs/demo_run_log.jsonl")
EMERGENCY_STOP_HOTKEY = "<ctrl>+<alt>+q"
EMERGENCY_STOP_HOTKEY_LABEL = "Ctrl+Alt+Q"


class DecisionResult(str):
    ACCEPT = "accept"
    AUTO_ACCEPT = "auto_accept"
    REJECT = "reject"


def await_user_decision(
    plan: DemoPlan,
    step_index: int,
    toolbar: StepToolbar,
    control: RunControl,
    logger: DemoLogger,
    wait_seconds: float = 10.0,
) -> str:
    step = plan.steps[step_index - 1]
    accept_event = threading.Event()
    reject_event = threading.Event()
    deadline = time.monotonic() + wait_seconds
    pause_started_at: Optional[float] = None
    decision = {"value": None}

    def on_accept(source: str = "manual") -> None:
        decision["value"] = DecisionResult.ACCEPT
        logger.log(
            "user_response",
            {
                "step_index": step_index,
                "step_name": step.name,
                "decision": DecisionResult.ACCEPT,
                "source": source,
            },
        )
        accept_event.set()

    def on_reject() -> None:
        logger.log(
            "user_response",
            {
                "step_index": step_index,
                "step_name": step.name,
                "decision": DecisionResult.REJECT,
                "source": "manual",
            },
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
            if accept_event.wait(timeout=0.1):
                return decision["value"] or DecisionResult.ACCEPT
            if reject_event.is_set():
                return DecisionResult.REJECT
    finally:
        toolbar.clear_proposal()
        toolbar.root.unbind("<Return>")


def run_demo(
    plan_id: str,
    mode: str = "auto",
    toolbar_mode: str = "compact",
    start_on_patient_num: int | None = None,
    patient_numbers: list[int] | None = None,
    push_non_pushed_only: bool = False,
    push_valid_non_pushed_only: bool = False,
    repull_mr_patientname_only: bool = False,
    debug_archive_indicator_box: bool = False,
) -> None:
    agent = choose_agent()
    control = RunControl()
    action_sink = ActionSink()
    plan = get_plan(
        plan_id,
        agent,
        control,
        action_sink,
        start_on_patient_num=start_on_patient_num,
        patient_numbers=patient_numbers,
        push_non_pushed_only=push_non_pushed_only,
        push_valid_non_pushed_only=push_valid_non_pushed_only,
        repull_mr_patientname_only=repull_mr_patientname_only,
        debug_archive_indicator_box=debug_archive_indicator_box,
    )
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    log_path = Path(f"logs/{plan.plan_id}_{timestamp}.jsonl")
    logger = DemoLogger(log_path)

    print("Running demo with instructions:")
    for line in plan.instructions:
        print(f" - {line}")
    print("\nNote: actions are executed locally; no data is sent to online models.")

    toolbar = StepToolbar(
        plan.steps,
        control,
        logger,
        full_mode=toolbar_mode == "full",
        emergency_hotkey_label=EMERGENCY_STOP_HOTKEY_LABEL,
    )
    toolbar.set_mode(mode)
    action_sink.attach(logger, toolbar)

    def _update_patient_progress() -> None:
        if not plan.patient_progress:
            return
        try:
            current, total = plan.patient_progress()
            toolbar.set_patient_progress(current, total)
        except Exception:
            pass

    def _log_pause_change(paused: bool) -> None:
        logger.log("pause" if paused else "resume", {"mode": mode})

    def _log_stop() -> None:
        logger.log("run_end", {"mode": mode, "status": "stopped_by_user"})

    toolbar.bind_pause_change(_log_pause_change)
    toolbar.bind_stop(_log_stop)

    hotkey_listener = None
    hotkey_state = {"triggered": False}
    try:
        from pynput import keyboard as pynput_keyboard  # type: ignore

        def _request_hotkey_stop() -> None:
            if hotkey_state["triggered"]:
                return
            hotkey_state["triggered"] = True
            logger.log(
                "hotkey_stop_requested",
                {"hotkey": EMERGENCY_STOP_HOTKEY_LABEL},
            )
            print(
                f"\nEmergency stop requested via {EMERGENCY_STOP_HOTKEY_LABEL}. "
                "Stopping run..."
            )
            control.request_stop()

        hotkey_listener = pynput_keyboard.GlobalHotKeys(
            {EMERGENCY_STOP_HOTKEY: _request_hotkey_stop}
        )
        hotkey_listener.start()
        logger.log(
            "hotkey_listener_started",
            {"hotkey": EMERGENCY_STOP_HOTKEY_LABEL},
        )
        print(
            f"Emergency stop hotkey active: {EMERGENCY_STOP_HOTKEY_LABEL}"
        )
    except Exception as exc:  # noqa: BLE001
        logger.log(
            "hotkey_listener_unavailable",
            {"error": str(exc), "hotkey": EMERGENCY_STOP_HOTKEY_LABEL},
        )
        print(
            "Global emergency-stop hotkey unavailable in this environment; "
            "use the toolbar Stop button."
        )

    def _run_steps() -> None:
        current_step_name = None
        try:
            logger.log(
                "run_start",
                {
                    "mode": mode,
                    "plan_id": plan.plan_id,
                    "plan_title": plan.title,
                    "instructions": plan.instructions,
                },
            )

            iteration = 1
            if plan.loop:
                toolbar.set_patient_count(0)
            _update_patient_progress()
            with agent:
                while True:
                    if plan.loop and plan.should_continue and not plan.should_continue():
                        break
                    if plan.loop:
                        toolbar.reset_progress(len(plan.steps))

                    skip_remaining = False
                    for idx, step in enumerate(plan.steps, start=1):
                        if skip_remaining:
                            logger.log(
                                "step_skipped",
                                {
                                    "step_index": idx,
                                    "step_name": step.name,
                                    "reason": "prior_step_error",
                                },
                            )
                            continue
                        current_step_name = step.name
                        control.checkpoint()
                        toolbar.set_step(idx, step)

                        print(f"\n>>> Step {idx}/{len(plan.steps)}: {step.name}")
                        if step.note:
                            print(f"    {step.note}")

                        logger.log(
                            "step_start",
                            {"step_index": idx, "step_name": step.name, "mode": mode},
                        )

                        if mode == "manual":
                            decision = await_user_decision(
                                plan, idx, toolbar, control, logger
                            )
                            if decision == DecisionResult.REJECT:
                                logger.log(
                                    "step_skipped",
                                    {
                                        "step_index": idx,
                                        "step_name": step.name,
                                        "reason": "rejected",
                                    },
                                )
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
                        try:
                            step.run()
                        except Exception as exc:  # noqa: BLE001
                            error_message = f"Error in step '{step.name}': {exc}"
                            print(f"\n{error_message}")
                            action_sink.error(error_message)
                            logger.log(
                                "step_failed",
                                {
                                    "step_index": idx,
                                    "step_name": step.name,
                                    "error": str(exc),
                                },
                            )
                            skip_remaining = True
                            continue
                        toolbar.mark_step_complete(idx)
                        logger.log(
                            "step_completed",
                            {"step_index": idx, "step_name": step.name},
                        )

                        if plan.loop and plan.should_continue and not plan.should_continue():
                            break

                        control.sleep_with_checks(1.5)

                    if not plan.loop:
                        break

                    if plan.on_iteration_end:
                        plan.on_iteration_end(iteration)
                    if plan.loop:
                        toolbar.set_patient_count(iteration)
                        _update_patient_progress()
                    iteration += 1
                    if plan.should_continue and not plan.should_continue():
                        break

            print("\nDemo completed.")
            toolbar.mark_completed("Completed")
            logger.log("run_end", {"mode": mode, "status": "completed"})
        except ControlInterrupted:
            toolbar.mark_completed("Stopped")
            logger.log("run_end", {"mode": mode, "status": "stopped"})
        except Exception as exc:  # noqa: BLE001
            error_message = (
                f"Error in step '{current_step_name}': {exc}"
                if current_step_name
                else f"Error: {exc}"
            )
            print(f"\n{error_message}")
            toolbar.show_error(error_message)
            logger.log(
                "run_end",
                {
                    "mode": mode,
                    "status": "error",
                    "step_name": current_step_name,
                    "error": str(exc),
                },
            )

    worker = threading.Thread(target=_run_steps, daemon=True)
    worker.start()
    toolbar.run_loop()
    worker.join()
    if hotkey_listener is not None:
        try:
            hotkey_listener.stop()
        except Exception:
            pass
