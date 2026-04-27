from __future__ import annotations

import argparse

try:
    from dotenv import load_dotenv
except ModuleNotFoundError:
    def load_dotenv() -> None:
        return None

from .flows.plan_registry import list_plan_ids, plan_title


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Offline askui VisionAgent demo runner")
    parser.add_argument(
        "--plan",
        default="psma_radiotracers",
        help="Which demo plan to run (use --list-plans to see options).",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "manual"],
        default="auto",
        help="Run in auto mode or manual (user-approve) mode.",
    )
    parser.add_argument(
        "--toolbar",
        choices=["compact", "full"],
        default="compact",
        help="Toolbar UI density.",
    )
    parser.add_argument(
        "--start-on-patient-num",
        type=int,
        default=1,
        help="Start get_psa on a specific patient number (1-based).",
    )
    parser.add_argument(
        "--patient-list",
        type=str,
        default="",
        help="Comma-separated patient numbers for get_psa (e.g., 17,25,100).",
    )
    parser.add_argument(
        "--push-non-pushed-only",
        action="store_true",
        help="For push_scans, use the existing _pull_status.csv and process only rows where Scan(s) Pushed is False.",
    )
    parser.add_argument(
        "--push-valid-non-pushed-only",
        action="store_true",
        help="For push_scans, process only rows where Scan(s) Pushed is False and StudyInfo is not Invalid MRN or No Scans.",
    )
    parser.add_argument(
        "--repull-mr-patientname-only",
        action="store_true",
        help="For push_scans, use the _pulled_info.csv and repull rows whose first data column starts with MR plus digits.",
    )
    parser.add_argument(
        "--debug-archive-indicator-box",
        action="store_true",
        help="For push_scans, save a cropped screenshot of the archive indicator box to logs on each check.",
    )
    parser.add_argument(
        "--list-plans",
        action="store_true",
        help="List available plan IDs and exit.",
    )

    args = parser.parse_args()

    if args.list_plans:
        print("Available plans:")
        for plan_id in list_plan_ids():
            print(f" - {plan_id}: {plan_title(plan_id)}")
        return

    patient_numbers = None
    if args.patient_list:
        patient_numbers = [
            int(item.strip())
            for item in args.patient_list.split(",")
            if item.strip()
        ]
    from .runner import run_demo

    run_demo(
        args.plan,
        mode=args.mode,
        toolbar_mode=args.toolbar,
        start_on_patient_num=args.start_on_patient_num,
        patient_numbers=patient_numbers,
        push_non_pushed_only=args.push_non_pushed_only,
        push_valid_non_pushed_only=args.push_valid_non_pushed_only,
        repull_mr_patientname_only=args.repull_mr_patientname_only,
        debug_archive_indicator_box=args.debug_archive_indicator_box,
    )


if __name__ == "__main__":
    main()
