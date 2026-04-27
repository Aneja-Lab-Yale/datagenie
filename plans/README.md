# Plans

This folder contains the editable automation plans registered by `src/flows/plan_registry.py`.

Common plans:

- `get_labs.py`: pull lab values from Epic/Hyperdrive into JSON cells in a CSV.
- `push_scans.py`: search MRNs in Visage, retrieve/archive-check studies, push scans, and write status outputs.
- `retrieve_from_archive.py`: older/simple Visage archive retrieval flow.

Most screen-specific coordinates are defined near the top of each plan file. If clicks miss after moving windows or changing displays, update those constants first.
