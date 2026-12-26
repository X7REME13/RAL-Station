#!/usr/bin/env bash
# Step 3: Capture an integrated RFI baseline at 610 MHz (data only, no plotting).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"

FREQ_MHZ="${FREQ_MHZ:-610}"
GAIN="${GAIN:-30}"
DURATION="${DURATION:-60}"
INTERVAL="${INTERVAL:-5}"
OUTPUT_DIR="${OUTPUT_DIR:-${REPO_ROOT}/test_out}"

mkdir -p "${OUTPUT_DIR}"

echo "=== 610 MHz Helix: Integrated RFI Baseline Capture (data only) ==="
echo "  Frequency  : ${FREQ_MHZ} MHz"
echo "  Manual gain: ${GAIN} dB"
echo "  Duration   : ${DURATION} s (interval ${INTERVAL} s)"
echo "  Output dir : ${OUTPUT_DIR}"
echo

exec "${REPO_ROOT}/ral" capture rfi_600 \
  --freq-mhz "${FREQ_MHZ}" \
  --gain "${GAIN}" \
  --duration "${DURATION}" \
  --interval "${INTERVAL}" \
  --antenna "10-turn axial helix (~600 MHz)" \
  --label "helix_610_rfi_baseline" \
  --output-dir "${OUTPUT_DIR}" \
  "$@"
