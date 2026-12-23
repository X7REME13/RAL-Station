#!/usr/bin/env bash
# Step 1: Launch the live console monitor centered on 610 MHz (RFI & gain sweep).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"

FREQ_MHZ="${FREQ_MHZ:-610}"

echo "Starting RAL-Station live monitor at ${FREQ_MHZ} MHz (rfi_600 preset)..."
exec "${REPO_ROOT}/ral" monitor rfi_600 \
  --freq-mhz "${FREQ_MHZ}" \
  --rpi-health \
  "$@"
