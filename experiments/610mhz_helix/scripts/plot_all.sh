#!/usr/bin/env bash
# Offline batch visualizer: generate PNG plots for saved captures and ON/OFF sessions.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"
TARGET_DIR="${1:-${REPO_ROOT}/test_out}"

if [[ ! -d "${TARGET_DIR}" ]]; then
  echo "Error: directory not found: ${TARGET_DIR}" >&2
  exit 1
fi

plotted=0
skipped=0

for run_dir in "${TARGET_DIR}"/*/; do
  [[ -d "${run_dir}" ]] || continue
  run_dir="${run_dir%/}"

  if [[ -f "${run_dir}/calibrated.npz" && -d "${run_dir}/on" && -d "${run_dir}/off" ]]; then
    if [[ -f "${run_dir}/calibrated.png" ]]; then
      skipped=$((skipped + 1))
      continue
    fi
    echo "Plotting ON/OFF session: ${run_dir}"
    "${REPO_ROOT}/ral" plot "${run_dir}/on" \
      --baseline-dir "${run_dir}/off" \
      --output "${run_dir}/calibrated.png"
    plotted=$((plotted + 1))
  elif [[ -f "${run_dir}/observation.npz" ]]; then
    if [[ -f "${run_dir}/spectrum.png" ]]; then
      skipped=$((skipped + 1))
      continue
    fi
    echo "Plotting capture: ${run_dir}"
    "${REPO_ROOT}/ral" plot "${run_dir}"
    plotted=$((plotted + 1))
  fi
done

echo "Done. Generated ${plotted} plot(s), skipped ${skipped} already plotted."
