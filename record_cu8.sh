#!/usr/bin/env bash
# Simple chunked rtl_sdr recorder (plain rtl_sdr, no parameters, edit values below).
set -euo pipefail

# --- Settings (edit directly here) ---
FREQ_HZ=610000000
SAMPLE_RATE=2048000
GAIN=49.6
CHUNK_S=60
LABEL="obs_610"
BASE_DIR="$(pwd)/captures"
# -------------------------------------

OUT_DIR="${BASE_DIR}/$(date -u +%Y%m%d_%H%M%S)_${LABEL}"
SAMPLES=$(( CHUNK_S * SAMPLE_RATE ))
BYTES_PER_S=$(( SAMPLE_RATE * 2 ))
MB_PER_CHUNK=$(( (SAMPLES * 2) / 1000000 ))

mkdir -p "${OUT_DIR}"

# Calculate available recording time from free disk space (leaving ~1 GB safety margin).
FREE_BYTES=$(df -PB1 "${OUT_DIR}" | awk 'NR==2 {print $4}')
RESERVE_BYTES=$(( 1024 * 1024 * 1024 ))
USABLE_BYTES=$(( FREE_BYTES > RESERVE_BYTES ? FREE_BYTES - RESERVE_BYTES : 0 ))
AVAIL_SECS=$(( USABLE_BYTES / BYTES_PER_S ))
AVAIL_HOURS=$(( AVAIL_SECS / 3600 ))
AVAIL_MINS=$(( (AVAIL_SECS % 3600) / 60 ))
AVAIL_CHUNKS=$(( AVAIL_SECS / CHUNK_S ))
FREE_HUMAN="$(df -h "${OUT_DIR}" | awk 'NR==2 {print $4 " available (" $5 " used)"}')"

trap 'echo; echo "Recording stopped. Files saved in: ${OUT_DIR}"; exit 0' INT TERM

echo "=== Simple rtl_sdr Recorder ==="
echo "  Freq       : ${FREQ_HZ} Hz"
echo "  Rate       : ${SAMPLE_RATE} S/s"
echo "  Gain       : ${GAIN} dB"
echo "  Chunk      : ${CHUNK_S} s (~${MB_PER_CHUNK} MB per file)"
echo "  Output dir : ${OUT_DIR}"
echo "  Free disk  : ${FREE_HUMAN}"
echo "  Max time   : ~${AVAIL_HOURS}h ${AVAIL_MINS}m (${AVAIL_CHUNKS} full chunks, 1 GB reserved)"
echo "  Stop       : Press Ctrl+C"
echo

i=1
while true; do
  outfile="${OUT_DIR}/$(printf "%s_%03d.cu8" "${LABEL}" "${i}")"
  echo "[$(date -u +%H:%M:%S)] Recording ${outfile} (${CHUNK_S} s)..."
  rtl_sdr -f "${FREQ_HZ}" -s "${SAMPLE_RATE}" -g "${GAIN}" -n "${SAMPLES}" "${outfile}" || {
    echo "rtl_sdr exited with an error; retrying in 2 s (Ctrl+C to stop)..." >&2
    sleep 2
    continue
  }
  i=$((i + 1))
done
