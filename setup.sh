#!/usr/bin/env bash
set -euo pipefail

ENV_NAME="datagenie"

if ! command -v conda >/dev/null 2>&1; then
  echo "conda not found. Install Miniconda/Anaconda first."
  exit 1
fi

# Initialize conda for non-interactive shells if needed
# shellcheck disable=SC1091
source "$(conda info --base)/etc/profile.d/conda.sh"

# Create or update env
if conda env list | awk '{print $1}' | grep -qx "${ENV_NAME}"; then
  echo "Updating existing conda env: ${ENV_NAME}"
  conda env update -n "${ENV_NAME}" -f environment.yaml --prune
else
  echo "Creating conda env: ${ENV_NAME}"
  conda env create -f environment.yaml
fi

echo ""
echo "Done."
echo "Activate with: conda activate ${ENV_NAME}"
echo "List plans with: python -m src.app --list-plans"
echo "Run labs mode with: python -m src.app --plan get_labs --mode manual"
echo "Run Visage mode with: python -m src.app --plan push_scans --mode manual"
