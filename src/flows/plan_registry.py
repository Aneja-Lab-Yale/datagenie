from __future__ import annotations

import importlib
import inspect
from typing import TYPE_CHECKING, Callable, Dict, List

from ..core.logging import ActionSink
from ..core.models import DemoPlan
from ..core.state_machine import RunControl

if TYPE_CHECKING:
    from askui import VisionAgent  # type: ignore


PlanBuilder = Callable[["VisionAgent", RunControl, ActionSink], DemoPlan]

PLAN_MODULES: Dict[str, str] = {
    "chrome_doc_only": "plans.chrome_doc_only",
    "get_labs": "plans.get_labs",
    "get_psa": "plans.get_psa",
    "mrn_lookup": "plans.mrn_lookup",
    "open_calendar": "plans.open_calendar",
    "psma_radiotracers": "plans.psma_radiotracers",
    "push_scans": "plans.push_scans",
    "retrieve_from_archive": "plans.retrieve_from_archive",
}

PLAN_TITLES: Dict[str, str] = {
    "chrome_doc_only": "Open Chrome and create a document",
    "get_labs": "Pull lab values from Hyperdrive into CSV JSON fields",
    "get_psa": "Copy MRN and open Results tab in Hyperdrive",
    "mrn_lookup": "Look up MRNs",
    "open_calendar": "Open calendar",
    "psma_radiotracers": "PSMA radiotracer demo",
    "push_scans": "Push scans from CSV MRN list in Visage",
    "retrieve_from_archive": "Copy MRN from Chrome and retrieve studies from Visage archive",
}


def _load_builder(plan_id: str) -> PlanBuilder:
    if plan_id not in PLAN_MODULES:
        available = ", ".join(sorted(PLAN_MODULES.keys()))
        raise KeyError(f"Unknown plan '{plan_id}'. Available plans: {available}")
    module = importlib.import_module(PLAN_MODULES[plan_id])
    return module.build_plan


def list_plan_ids() -> List[str]:
    return sorted(PLAN_MODULES.keys())


def plan_title(plan_id: str) -> str:
    return PLAN_TITLES.get(plan_id, plan_id)


def get_plan(
    plan_id: str,
    agent: "VisionAgent",
    control: RunControl,
    actions: ActionSink,
    start_on_patient_num: int | None = None,
    patient_numbers: List[int] | None = None,
    push_non_pushed_only: bool = False,
    push_valid_non_pushed_only: bool = False,
    repull_mr_patientname_only: bool = False,
    debug_archive_indicator_box: bool = False,
) -> DemoPlan:
    builder = _load_builder(plan_id)
    params = inspect.signature(builder).parameters
    kwargs = {}
    if start_on_patient_num is not None and "start_on_patient_num" in params:
        kwargs["start_on_patient_num"] = start_on_patient_num
    if patient_numbers is not None and "patient_numbers" in params:
        kwargs["patient_numbers"] = patient_numbers
    if push_non_pushed_only and "push_non_pushed_only" in params:
        kwargs["push_non_pushed_only"] = push_non_pushed_only
    if push_valid_non_pushed_only and "push_valid_non_pushed_only" in params:
        kwargs["push_valid_non_pushed_only"] = push_valid_non_pushed_only
    if repull_mr_patientname_only and "repull_mr_patientname_only" in params:
        kwargs["repull_mr_patientname_only"] = repull_mr_patientname_only
    if debug_archive_indicator_box and "debug_archive_indicator_box" in params:
        kwargs["debug_archive_indicator_box"] = debug_archive_indicator_box
    return builder(agent, control, actions, **kwargs)
