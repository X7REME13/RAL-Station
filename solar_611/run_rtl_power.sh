#!/usr/bin/env bash
# Minimal auto-reconnecting rtl_power wrapper for multi-hour 611 MHz solar runs.
# - Always appends (`>>`) to ONE single CSV so web history is never lost.
# - Watches rtl_power stderr for USB-unplug "Error: dropped samples." storms
#   (where rtl_power otherwise hangs forever writing frozen values) and forces
#   a clean kill + reconnect.

set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CAPTURES_DIR="${CAPTURES_DIR:-$REPO_ROOT/captures}"

# RF & integration settings (edit here or override via environment variables)
FREQ_RANGE="${FREQ_RANGE:-610M:612M:10k}"
GAIN="${GAIN:-49.6}"
INTERVAL="${INTERVAL:-10}"
WINDOW="${WINDOW:-hamming}"
RETRY_DELAY="${RETRY_DELAY:-3}"
MAX_DROP_ERRORS="${MAX_DROP_ERRORS:-5}"

mkdir -p "$CAPTURES_DIR"
STAMP="$(date -u +%Y%m%d_%H%M%S)"
GAIN_TAG="${GAIN//./p}"
OUT_FILE="${1:-$CAPTURES_DIR/solar_611_g${GAIN_TAG}_i${INTERVAL}_${STAMP}.csv}"

STOPPED=0
RTL_PID=""
ERR_FIFO=""

cleanup() {
  if [ -n "$RTL_PID" ] && kill -0 "$RTL_PID" 2>/dev/null; then
    kill -TERM "$RTL_PID" 2>/dev/null || true
    sleep 0.5
    kill -KILL "$RTL_PID" 2>/dev/null || true
  fi
  if [ -n "$ERR_FIFO" ]; then
    rm -f "$ERR_FIFO"
  fi
}

on_stop() {
  STOPPED=1
  cleanup
  echo "" >&2
  echo "[$(date -u +%T)] Stopping capture. Data saved in: $OUT_FILE" >&2
  exit 0
}
trap on_stop INT TERM

echo "============================================================" >&2
echo " RAL-Station — rtl_power Auto-Reconnect Capture (611 MHz)" >&2
echo " Output : $OUT_FILE" >&2
echo " Range  : $FREQ_RANGE | Gain: ${GAIN} dB | Int: ${INTERVAL}s | Win: $WINDOW" >&2
echo " Press Ctrl+C to stop cleanly." >&2
echo "============================================================" >&2

# Use stdbuf -oL so redirected stdout flushes every CSV line immediately.
STDBUF_CMD=()
if command -v stdbuf >/dev/null 2>&1; then
  STDBUF_CMD=(stdbuf -oL)
fi

RECONNECTS=0
while [ "$STOPPED" -eq 0 ]; do
  ERR_FIFO="$(mktemp -u /tmp/rtl_power_err.XXXXXX)"
  mkfifo "$ERR_FIFO"

  "${STDBUF_CMD[@]}" rtl_power \
    -f "$FREQ_RANGE" \
    -g "$GAIN" \
    -i "$INTERVAL" \
    -w "$WINDOW" \
    - >> "$OUT_FILE" 2> "$ERR_FIFO" &
  RTL_PID=$!

  DROPS=0
  STALLED=0
  while IFS= read -r line; do
    echo "$line" >&2
    if [[ "$line" == *"dropped samples"* ]] || [[ "$line" == *"LIBUSB_ERROR"* ]]; then
      DROPS=$((DROPS + 1))
      if [ "$DROPS" -ge "$MAX_DROP_ERRORS" ]; then
        STALLED=1
        echo "[$(date -u +%T)] USB disconnect/stall detected ($DROPS errors) — restarting rtl_power..." >&2
        kill -TERM "$RTL_PID" 2>/dev/null || true
        sleep 0.5
        kill -KILL "$RTL_PID" 2>/dev/null || true
        break
      fi
    fi
  done < "$ERR_FIFO"

  wait "$RTL_PID" 2>/dev/null
  RC=$?
  RTL_PID=""
  rm -f "$ERR_FIFO"
  ERR_FIFO=""

  [ "$STOPPED" -eq 1 ] && break
  RECONNECTS=$((RECONNECTS + 1))
  if [ "$STALLED" -eq 1 ]; then
    echo "[$(date -u +%T)] Reconnect #$RECONNECTS in ${RETRY_DELAY}s..." >&2
  else
    echo "[$(date -u +%T)] rtl_power exited (code $RC). Reconnect #$RECONNECTS in ${RETRY_DELAY}s..." >&2
  fi
  sleep "$RETRY_DELAY"
done
