#!/usr/bin/env bash
# Step 2: Run guided ON/OFF sky-vs-ground verification at 610 MHz with fixed manual gain.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"

FREQ_MHZ="${FREQ_MHZ:-610}"
GAIN="${GAIN:-30}"
DURATION="${DURATION:-30}"
OUTPUT_DIR="${OUTPUT_DIR:-${REPO_ROOT}/test_out}"

echo "=== 610 MHz Helix: Sky (OFF) vs. Ground (ON) Test ==="
echo "  Frequency  : ${FREQ_MHZ} MHz"
echo "  Manual gain: ${GAIN} dB (no auto AGC)"
echo "  Phase time : ${DURATION} s each"
echo "  Output dir : ${OUTPUT_DIR}"
echo

exec "${REPO_ROOT}/ral" calibrate rfi_600 \
  --freq-mhz "${FREQ_MHZ}" \
  --gain "${GAIN}" \
  --duration "${DURATION}" \
  --antenna "10-turn axial helix (~600 MHz)" \
  --label "helix_610_sky_vs_ground" \
  --output-dir "${OUTPUT_DIR}" \
  --no-plot \
  "$@"
