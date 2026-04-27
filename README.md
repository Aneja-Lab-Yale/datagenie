# DataGenie

Local desktop automation for two clinical-data workflows:

- **Epic/Hyperdrive labs mode**: open patients by MRN and pull lab/result rows into a CSV.
- **Visage scans mode**: search MRNs in Visage, retrieve studies from archive when needed, push studies, and write status/output CSVs.

The automation runs locally through AskUI. The current `get_labs` and `push_scans` plans both use AskUI for screenshots, mouse movement, and clicks. They do not intentionally use UI-TARS visual reasoning for their core workflows.

Do not commit real patient data, screenshots, logs, MRNs, accession numbers, or generated pull outputs.

## Repository Layout

```text
plans/                Editable automation plans and screen coordinates
src/                  Runner, toolbar, logging, plan registry, shared core code
data/samples/         Fake CSV templates safe to commit
data/private/         Real input/output CSVs; gitignored
logs/                 Runtime logs/screenshots; gitignored
kwasi_pulls/          Local analysis outputs; gitignored
environment.yaml      Conda environment
setup.sh              Environment setup helper
```

## Setup

From a real git clone:

```bash
git pull
./setup.sh
conda activate datagenie
```

This working copy currently has no `.git` directory, so branch creation and commits must be done from a clone that includes git metadata.

### AskUI Setup

This repo uses the AskUI Python SDK and local AskUI controller to interact with desktop apps. See the upstream AskUI GitHub organization for installation/background docs: <https://github.com/askui>. The Python SDK package is installed from `environment.yaml`.

Configure AskUI in your shell or `.env`. The exact paths depend on your AskUI installation:

```bash
export ASKUI_CONTROLLER_PATH="/path/to/askui/controller"
export ASKUI_INSTALLATION_DIRECTORY="/path/to/askui"
export ASKUI_COMPONENT_REGISTRY_FILE="/path/to/component-registry.json"
```

What these do:

- `ASKUI_CONTROLLER_PATH`: path to the AskUI controller executable.
- `ASKUI_INSTALLATION_DIRECTORY`: AskUI installation directory.
- `ASKUI_COMPONENT_REGISTRY_FILE`: AskUI component registry JSON used by the controller.

Quick check after setup:

```bash
python -m src.app --list-plans
```

Then run one row in manual mode to verify that AskUI can move/click and take screenshots:

```bash
python -m src.app --plan get_labs --mode manual --patient-list 1
```

On macOS, allow permissions before the first run:

1. Open `System Settings > Privacy & Security`.
2. Enable `Accessibility` for Terminal/iTerm, Python, and any AskUI controller app. This is required for mouse/keyboard automation.
3. Enable `Screen Recording` for Terminal/iTerm, Python, and any AskUI controller app. This is required for screenshots and OCR checks.
4. If prompted, allow `Automation` permissions for controlling `System Events`, Epic/Hyperdrive, Visage, Chrome, and Finder.
5. If clicks or hotkeys are blocked, also check `Input Monitoring`.
6. Restart the terminal after changing permissions.

## Data Privacy

Real data goes in `data/private/`, which is gitignored. Safe fake templates are in `data/samples/`.

The quickstart uses fake sample files from `data/samples/`. Copy them into `data/private/` before running, because the plans write outputs next to the input file:

```bash
cp data/samples/labs_input_sample.csv data/private/psma_labs_mrns.csv
cp data/samples/scans_mrn_sample.csv data/private/dotatate_scans_mrns.csv
```

The root ignores `*.csv`, `*.xlsx`, `*.xls`, and `*.tsv` to avoid accidental PHI commits. `kwasi_pulls/` and `logs/` are also ignored.

## Run Basics

List plans:

```bash
python -m src.app --list-plans
```

Run in manual mode first so each step is visible in the toolbar. These commands use the copied fake sample files:

```bash
python -m src.app --plan get_labs --mode manual
python -m src.app --plan push_scans --mode manual
```

Run unattended only after validating coordinates/window layout:

```bash
python -m src.app --plan get_labs --mode auto
python -m src.app --plan push_scans --mode auto
```

Stop controls:

- Toolbar `Stop` button.
- Emergency hotkey: `Ctrl+Alt+Q` when available.
- Terminal interrupt: `Ctrl+C`.

Resume controls:

- `--start-on-patient-num N` starts from row `N`.
- `--patient-list 3,9,12` runs selected 1-based patient rows.

## Mode 1: Pull Labs From Epic/Hyperdrive

Default input:

```text
data/private/psma_labs_mrns.csv
```

Use the fake sample directly as a template, then copy it into private data:

```bash
cp data/samples/labs_input_sample.csv data/private/psma_labs_mrns.csv
```

Override input without editing code:

```bash
DATAGENIE_LABS_INPUT=data/private/my_labs.csv python -m src.app --plan get_labs --mode manual
```

Input format:

- Required column: `MRN`
- Every other column is treated as a lab/result search term.
- Parenthetical exclusions are supported, for example `Hgb (exclude "A1c")`.
- Output is written back into the same CSV, one compact JSON array per lab column.

The parenthetical helps avoid similarly named but clinically different rows. For example, `Hgb (exclude "A1c")` searches for hemoglobin/Hgb but filters out matching rows whose names include `A1c`, so hemoglobin A1c is not returned when you wanted hemoglobin. Multiple exclusions can be written as `Hgb (exclude "reticulocyte" or "equivalent")`.

Example:

```csv
MRN,Hemoglobin (exclude "A1c"),Hgb (exclude "reticulocyte" or "equivalent"),Creatinine
MR0000001,,,
MR0000002,,,
```

Window setup:

1. Log in to Epic/Hyperdrive before running.
2. Put Epic/Hyperdrive on the primary monitor and make it maximized, but not macOS full-screen.
3. Make sure the Results Review tab is reachable with the current plan coordinates.
4. Do not move or resize windows during a run.

Coordinates to check first:

- `plans/get_labs.py`
- Constants near the top, especially `RESULTS_REVIEW_X/Y`, `RESULTS_SEARCH_X/Y`, no-match/dead-message rectangles, and row-selection rectangles.

Expected outputs:

- Updated input CSV in `data/private/`.
- JSONL run logs in `logs/`.
- Debug screenshots only when the plan saves them for troubleshooting.

## Mode 2: Pull/Push Scans From Visage

Default input:

```text
data/private/dotatate_scans_mrns.csv
```

Use the fake sample directly as a template, then copy it into private data:

```bash
cp data/samples/scans_mrn_sample.csv data/private/dotatate_scans_mrns.csv
```

Override input without editing code:

```bash
DATAGENIE_SCANS_INPUT=data/private/my_scan_mrns.csv python -m src.app --plan push_scans --mode manual
```

Input format:

- Required column: `MRN`
- Other columns are preserved into the status CSV.

Example:

```csv
MRN,name,person_id,procedure_datetime,procedure_source_value
MR0000001,Jane Doe,1000001,2026-01-15 09:30:00,CT ABDOMEN PELVIS W IV CONTRAST
MR0000002,John Smith,1000002,2026-02-20 13:45:00,PET DOTATATE SKULL TO THIGH
```

Window setup:

1. Log in to Visage before running.
2. Select the desired modality filters before starting.
3. Put Visage on the primary monitor and make it maximized, but not macOS full-screen.
4. Do not use macOS full-screen mode; keep it as a normal maximized window so coordinates stay stable.
5. Keep the patient list/study table layout stable while the plan runs.

Coordinates to check first:

- `plans/push_scans.py`
- Constants near the top: ID box, first patient row, retrieve archive button, close button, scan/archive indicator boxes, copy menu items, and DICOM quick send.

Main command:

```bash
python -m src.app --plan push_scans --mode manual
```

Resume/retry commands:

```bash
# Process only rows not yet pushed
python -m src.app --plan push_scans --push-non-pushed-only --mode manual

# Skip rows already marked invalid/no scans
python -m src.app --plan push_scans --push-valid-non-pushed-only --mode manual

# Repull rows whose pulled-info PatientName starts with MR plus digits
python -m src.app --plan push_scans --repull-mr-patientname-only --mode manual

# Save archive-indicator crops for coordinate debugging
python -m src.app --plan push_scans --debug-archive-indicator-box --mode manual
```

Expected outputs next to the input file:

- `<input>_pull_status.csv`: one row per input MRN with `Pull Status`, `StudyInfo`, `Scan(s) Pushed`, `Insertion Date`, `Archive Status`, and `Number of Scans`.
- `<input>_pulled_info.csv`: copied study rows for pushed patients.
- `logs/<plan>_<timestamp>.jsonl`: run log.

## Editing Plans

Plans are intentionally plain Python files under `plans/`. The registered plan IDs come from each file’s `PLAN_ID`.

When adjusting for a new workstation:

1. Open the relevant plan in `plans/`.
2. Update constants at the top of the file.
3. Run in `--mode manual`.
4. Use debug screenshots/logs to confirm each click.
5. Switch to `--mode auto` only after a short successful test.

## Safety Checklist Before Running

- Real input CSV is in `data/private/`.
- For quickstart/testing, start by copying fake inputs from `data/samples/`.
- No PHI is in root-level files or sample files.
- Epic/Visage is logged in, on the primary monitor, and maximized but not full-screen.
- Accessibility, Screen Recording, and Automation permissions are granted.
- Coordinates match the current window layout.
- Run `--mode manual` for the first few rows.
- Confirm output CSVs are being written under `data/private/`.

## Future Exploration: UI-TARS

The primary labs and Visage plans are coordinate/OCR-driven AskUI workflows and do not need UI-TARS visual reasoning. Some demo/experimental plans can use an AskUI `VisionAgent` with a local UI-TARS-compatible endpoint for higher-level visual actions.

If exploring those plans, configure:

```bash
export TARS_URL="http://127.0.0.1:8080/v1"
export TARS_API_KEY="local-no-key"
export TARS_MODEL_NAME="ui-tars"
```

Then start a local UI-TARS server, for example:

```bash
llama-server -m "/path/to/ui-tars.gguf" --mmproj "/path/to/UI-TARS.mmproj-fp16.gguf" -c 4096 --host 127.0.0.1 --port 8080
```

Treat this as experimental until a plan explicitly documents that it uses model-driven visual actions.
