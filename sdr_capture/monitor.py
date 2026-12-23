"""Lightweight curses live console monitor for RTL-SDR Blog V4 / RAL-Station."""

from __future__ import annotations

import argparse
from collections import deque
import csv
import curses
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

from sdr_capture.capture import (
    build_rtl_sdr_command,
    make_unique_run_dir,
    print_presets,
    read_exact,
    sanitize_label,
    utc_now_iso,
    validate_storage,
    write_outputs,
)
from sdr_capture.dsp import (
    HI_REST_FREQ_HZ,
    SUPPORTED_WINDOWS,
    compute_batch_psd,
    compute_on_off_calibration,
    cu8_to_complex,
    finalize_psd,
    frequency_axis_hz,
    generate_synthetic_cu8,
    make_window,
)
from sdr_capture.presets import PRESETS, CapturePreset, get_preset

SPECTRUM_BLOCKS = " ▁▂▃▄▅▆▇█"
SPARKLINE_BLOCKS = "▁▂▃▄▅▆▇█"
WATERFALL_SHADES = "·░▒▓█"
VIEW_MODES = ("SPLIT", "WATERFALL", "SPECTRUM")
VIEW_LABELS: dict[str, str] = {
    "SPLIT": "Mixta",
    "WATERFALL": "Cascada",
    "SPECTRUM": "Espectro",
}
FFT_SIZE_CHOICES = (512, 1024, 2048, 4096)


def parse_gain_input(raw: str) -> str:
    """Validate manual gain input ('auto' or dB in [0.0, 60.0])."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty gain value.")
    if cleaned.lower() == "auto":
        return "auto"
    val = float(cleaned)
    if not math.isfinite(val) or not (0.0 <= val <= 60.0):
        raise ValueError("Gain must be between 0.0 and 60.0 dB (or 'auto').")
    return f"{val:.1f}"


def step_gain_value(current_gain: str, delta_db: float) -> str:
    """Adjust gain in dB steps, switching cleanly from 'auto' when needed."""
    if current_gain.strip().lower() == "auto":
        val = 25.0 if delta_db < 0 else 30.0
    else:
        val = max(0.0, min(49.6, float(current_gain) + delta_db))
    return f"{val:.1f}"


def parse_freq_mhz_input(raw: str) -> int:
    """Parse center frequency in MHz and return Hz within RTL-SDR bounds."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty frequency value.")
    val_mhz = float(cleaned)
    if not math.isfinite(val_mhz) or not (0.1 <= val_mhz <= 2500.0):
        raise ValueError("Frequency must be between 0.1 and 2500.0 MHz.")
    return int(round(val_mhz * 1e6))


def parse_sample_rate_input(raw: str) -> int:
    """Parse sample rate in Hz, kHz (e.g. 1024k), or MHz (e.g. 2.048M)."""
    cleaned = raw.strip().lower()
    if not cleaned:
        raise ValueError("Empty sample rate.")

    if cleaned.endswith("mhz") or cleaned.endswith("m"):
        num_str = cleaned.removesuffix("mhz").removesuffix("m").strip()
        rate_val = float(num_str) * 1_000_000.0
    elif cleaned.endswith("khz") or cleaned.endswith("k"):
        num_str = cleaned.removesuffix("khz").removesuffix("k").strip()
        rate_val = float(num_str) * 1_000.0
    else:
        rate_val = float(cleaned)

    if not math.isfinite(rate_val):
        raise ValueError("Sample rate must be finite.")
    rate_hz = int(round(rate_val))
    if not (225_001 <= rate_hz <= 3_200_000):
        raise ValueError("Sample rate must be between 225,001 and 3,200,000 Hz.")
    return rate_hz


def parse_ppm_input(raw: str) -> int:
    """Parse integer oscillator frequency correction in [-500, 500] ppm."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty PPM value.")
    ppm = int(cleaned)
    if not (-500 <= ppm <= 500):
        raise ValueError("PPM must be between -500 and 500.")
    return ppm


def format_pending_changes(
    active_config: dict[str, object],
    draft_config: dict[str, object],
    active_preset: CapturePreset | None,
    draft_preset: CapturePreset | None,
) -> list[str]:
    """Return concise Spanish labels describing staged RF changes not yet applied."""
    diffs: list[str] = []
    active_p = active_preset.name if active_preset is not None else None
    draft_p = draft_preset.name if draft_preset is not None else None
    if active_p != draft_p and draft_p is not None:
        diffs.append(f"Preset={draft_p}")
    if active_config["center_freq_hz"] != draft_config["center_freq_hz"]:
        diffs.append(f"Frec={int(draft_config['center_freq_hz']) / 1e6:.4f}M")
    if active_config["sample_rate_hz"] != draft_config["sample_rate_hz"]:
        diffs.append(f"Tasa={int(draft_config['sample_rate_hz']) / 1e6:.3f}M")
    if active_config["gain_arg"] != draft_config["gain_arg"]:
        diffs.append(f"Gan={draft_config['gain_arg']}")
    if active_config["ppm"] != draft_config["ppm"]:
        diffs.append(f"PPM={draft_config['ppm']}")
    if active_config["fft_size"] != draft_config["fft_size"]:
        diffs.append(f"FFT={draft_config['fft_size']}")
    if active_config["bias_tee"] != draft_config["bias_tee"]:
        diffs.append(f"BiasT={'ON' if draft_config['bias_tee'] else 'OFF'}")
    return diffs


def downsample_linear_psd(psd_linear: np.ndarray, n_bins: int) -> np.ndarray:
    """Bin a 1D linear PSD onto n_bins columns by averaging power within each bin."""
    if n_bins <= 0:
        return np.empty(0, dtype=np.float64)
    if psd_linear.size == 0:
        return np.zeros(n_bins, dtype=np.float64)
    if psd_linear.size == n_bins:
        return psd_linear.astype(np.float64, copy=True)
    if psd_linear.size > n_bins:
        edges = np.linspace(0, psd_linear.size, n_bins + 1, dtype=np.intp)
        counts = np.diff(edges)
        return np.add.reduceat(psd_linear, edges[:-1]) / counts

    x_src = np.linspace(0.0, 1.0, psd_linear.size)
    x_dst = np.linspace(0.0, 1.0, n_bins)
    return np.interp(x_dst, x_src, psd_linear).astype(np.float64)


def downsample_linear_psd_2d(matrix: np.ndarray, n_bins: int) -> np.ndarray:
    """Bin a 2D waterfall PSD array onto n_bins columns in one vectorized pass."""
    if n_bins <= 0 or matrix.size == 0:
        return np.empty((matrix.shape[0], max(0, n_bins)), dtype=np.float64)
    n_cols = matrix.shape[1]
    if n_cols == n_bins:
        return matrix.astype(np.float64, copy=True)
    if n_cols > n_bins:
        edges = np.linspace(0, n_cols, n_bins + 1, dtype=np.intp)
        counts = np.diff(edges).astype(np.float64)
        return (
            np.add.reduceat(matrix.astype(np.float64, copy=False), edges[:-1], axis=1)
            / counts[np.newaxis, :]
        )
    return np.vstack([downsample_linear_psd(row, n_bins) for row in matrix])


def render_spectrum_rows(
    psd_db: np.ndarray,
    y_min: float,
    y_max: float,
    height: int,
    hi_col: int | None = None,
) -> list[str]:
    """Render a 1D dB spectrum into height terminal rows using 8-level Unicode blocks."""
    if height < 1 or psd_db.size == 0:
        return []

    span = y_max - y_min
    if span <= 1e-9:
        span = 1.0

    total_steps = height * 8
    norm = np.clip((psd_db - y_min) / span, 0.0, 1.0)
    filled_cols = np.rint(norm * float(total_steps)).astype(np.intp)
    row_bases = (np.arange(height - 1, -1, -1, dtype=np.intp) * 8)[:, np.newaxis]
    levels = np.clip(filled_cols[np.newaxis, :] - row_bases, 0, 8)

    rows: list[str] = []
    for row_levels in levels:
        chars = [SPECTRUM_BLOCKS[int(lvl)] for lvl in row_levels]
        if hi_col is not None and 0 <= hi_col < len(chars) and chars[hi_col] == " ":
            chars[hi_col] = "┆"
        rows.append("".join(chars))
    return rows


def draw_waterfall_row(
    stdscr: curses.window,
    y_row: int,
    x_start: int,
    row_db: np.ndarray,
    wf_min: float,
    wf_max: float,
    wf_attrs: list[int],
) -> None:
    """Draw one shaded waterfall row using run-length batched curses writes."""
    if row_db.size == 0:
        return
    span = max(1e-6, wf_max - wf_min)
    norm = np.clip((row_db - wf_min) / span, 0.0, 1.0)
    levels = np.clip(np.rint(norm * 4.0).astype(np.intp), 0, 4).tolist()

    n_cols = len(levels)
    col = 0
    while col < n_cols:
        lvl = levels[col]
        run_end = col + 1
        while run_end < n_cols and levels[run_end] == lvl:
            run_end += 1
        seg_text = WATERFALL_SHADES[lvl] * (run_end - col)
        safe_addstr(stdscr, y_row, x_start + col, seg_text, wf_attrs[lvl])
        col = run_end


def render_sparkline(values: list[float], width: int) -> str:
    """Render the most recent values as a right-aligned Unicode sparkline."""
    if width <= 0:
        return ""
    recent = values[-width:]
    if not recent:
        return " " * width

    v_min = min(recent)
    v_max = max(recent)
    if v_max - v_min < 1e-18:
        bars = SPARKLINE_BLOCKS[3] * len(recent)
    else:
        span = v_max - v_min
        bars = "".join(
            SPARKLINE_BLOCKS[min(7, max(0, int(round(((v - v_min) / span) * 7.0))))]
            for v in recent
        )
    return (" " * (width - len(bars))) + bars


def safe_addstr(
    stdscr: curses.window, y: int, x: int, text: str, attr: int = 0
) -> None:
    """Write text safely inside terminal bounds, ignoring resize edge errors."""
    max_y, max_x = stdscr.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return

    # Reserve the bottom-right cell to avoid curses cursor-advance errors.
    usable_width = max_x - x - (1 if y == max_y - 1 else 0)
    if usable_width <= 0:
        return

    clipped = text[:usable_width]
    if not clipped:
        return
    try:
        stdscr.addstr(y, x, clipped, attr)
    except curses.error:
        pass


class MonitorState:
    """Thread-safe shared spectral and health telemetry state for the TUI."""

    def __init__(
        self,
        fft_size: int,
        ema_alpha: float,
        remove_dc: bool,
    ) -> None:
        self.fft_size = fft_size
        self.ema_alpha = ema_alpha
        self.lock = threading.Lock()

        self.mode = "LIVE"
        self.remove_dc = remove_dc
        self.paused = False

        self.ema_psd_unshifted: np.ndarray | None = None
        self.acum_psd_sum = np.zeros(fft_size, dtype=np.float64)
        self.acum_frame_count = 0
        self.total_frames = 0
        self.samples_processed = 0

        self.recent_clip_fraction = 0.0
        self.acum_clipped = 0
        self.acum_u8 = 0

        self.power_history: deque[float] = deque(maxlen=256)
        self.waterfall_history: deque[np.ndarray] = deque(maxlen=64)
        self.waterfall_timestamps: deque[str] = deque(maxlen=64)
        self.started_monotonic = time.monotonic()
        self.last_batch_monotonic = self.started_monotonic
        self.revision = 0

        self.stderr_lines: deque[str] = deque(maxlen=10)
        self.stream_error: str | None = None
        self.stream_ended = False
        self.reconnecting = False
        self.reconnect_attempt = 0

    def update_batch(
        self,
        batch_psd_sum: np.ndarray,
        batch_power_sum: float,
        n_frames: int,
        clipped: int,
        total_u8: int,
        num_samples: int,
    ) -> None:
        """Merge a newly computed PSD batch into LIVE, INTEGRATE, and waterfall buffers."""
        batch_psd_mean = batch_psd_sum / float(n_frames)
        batch_power_mean = batch_power_sum / float(n_frames)
        batch_clip = float(clipped) / float(total_u8) if total_u8 > 0 else 0.0
        wf_row = np.fft.fftshift(batch_psd_mean).astype(np.float32)
        wf_ts = utc_now_iso()

        with self.lock:
            self.total_frames += n_frames
            self.samples_processed += num_samples
            self.last_batch_monotonic = time.monotonic()
            self.reconnecting = False
            self.reconnect_attempt = 0
            self.stream_error = None
            self.stream_ended = False
            if self.paused:
                self.revision += 1
                return

            if self.ema_psd_unshifted is None:
                self.ema_psd_unshifted = batch_psd_mean.copy()
            else:
                alpha = self.ema_alpha
                self.ema_psd_unshifted = (
                    alpha * batch_psd_mean + (1.0 - alpha) * self.ema_psd_unshifted
                )

            self.acum_psd_sum += batch_psd_sum
            self.acum_frame_count += n_frames
            self.acum_clipped += clipped
            self.acum_u8 += total_u8
            self.recent_clip_fraction = batch_clip
            self.power_history.append(batch_power_mean)
            self.waterfall_history.append(wf_row)
            self.waterfall_timestamps.append(wf_ts)
            self.revision += 1

    def reset_integration(self) -> None:
        """Clear cumulative, live, and waterfall accumulators."""
        with self.lock:
            self.ema_psd_unshifted = None
            self.acum_psd_sum.fill(0.0)
            self.acum_frame_count = 0
            self.acum_clipped = 0
            self.acum_u8 = 0
            self.recent_clip_fraction = 0.0
            self.power_history.clear()
            self.waterfall_history.clear()
            self.waterfall_timestamps.clear()
            self.revision += 1

    def reconfigure(self, fft_size: int) -> None:
        """Reset all spectral buffers and telemetry for a new FFT/stream config."""
        with self.lock:
            self.fft_size = fft_size
            self.ema_psd_unshifted = None
            self.acum_psd_sum = np.zeros(fft_size, dtype=np.float64)
            self.acum_frame_count = 0
            self.total_frames = 0
            self.samples_processed = 0
            self.recent_clip_fraction = 0.0
            self.acum_clipped = 0
            self.acum_u8 = 0
            self.power_history.clear()
            self.waterfall_history.clear()
            self.waterfall_timestamps.clear()
            self.started_monotonic = time.monotonic()
            self.last_batch_monotonic = self.started_monotonic
            self.stderr_lines.clear()
            self.stream_error = None
            self.stream_ended = False
            self.reconnecting = False
            self.reconnect_attempt = 0
            self.revision += 1

    def toggle_mode(self) -> str:
        """Switch between LIVE (EMA) and INTEGRATE (cumulative average) views."""
        with self.lock:
            self.mode = "INTEGRATE" if self.mode == "LIVE" else "LIVE"
            self.revision += 1
            return self.mode

    def toggle_dc(self) -> bool:
        """Toggle per-frame complex DC offset removal."""
        with self.lock:
            self.remove_dc = not self.remove_dc
            self.revision += 1
            return self.remove_dc

    def toggle_pause(self) -> bool:
        """Pause or resume display accumulation while keeping the pipe drained."""
        with self.lock:
            self.paused = not self.paused
            self.revision += 1
            return self.paused

    def is_remove_dc(self) -> bool:
        """Read current DC removal flag safely."""
        with self.lock:
            return self.remove_dc

    def get_revision(self) -> int:
        """Return monotonically increasing state revision for dirty-checked redraws."""
        with self.lock:
            return self.revision

    def is_stream_ended(self) -> bool:
        """Return True if the acquisition worker exited."""
        with self.lock:
            return self.stream_ended

    def is_reconnecting(self) -> bool:
        """Return True while the stream supervisor is retrying after a USB drop."""
        with self.lock:
            return self.reconnecting

    def last_stderr_line(self) -> str | None:
        """Return the most recent stderr line emitted by rtl_sdr, if any."""
        with self.lock:
            return self.stderr_lines[-1] if self.stderr_lines else None

    def push_stderr(self, line: str) -> None:
        """Record a line emitted on rtl_sdr stderr."""
        cleaned = line.strip()
        if not cleaned:
            return
        with self.lock:
            self.stderr_lines.append(cleaned)
            self.revision += 1

    def set_stream_ended(self, error_msg: str | None = None) -> None:
        """Mark acquisition stream as ended with optional diagnostic message."""
        with self.lock:
            self.stream_ended = True
            self.reconnecting = False
            if error_msg:
                self.stream_error = error_msg
            self.revision += 1

    def set_reconnecting(self, status_msg: str, attempt: int) -> None:
        """Record an active auto-reconnect backoff state after USB disconnect."""
        with self.lock:
            self.reconnecting = True
            self.reconnect_attempt = attempt
            self.stream_ended = False
            self.stream_error = status_msg
            self.revision += 1

    def get_total_frames(self) -> int:
        """Return total frames processed since last reconfigure."""
        with self.lock:
            return self.total_frames

    def snapshot_for_ui(self, max_wf_rows: int = 0) -> dict[str, object]:
        """Return a minimal thread-safe snapshot of state needed to draw one frame."""
        with self.lock:
            mode = self.mode
            acum_frames = self.acum_frame_count
            if mode == "INTEGRATE" and acum_frames > 0:
                active_psd_sum: np.ndarray | None = self.acum_psd_sum.copy()
                active_frames = acum_frames
            elif self.ema_psd_unshifted is not None:
                active_psd_sum = self.ema_psd_unshifted.copy()
                active_frames = 1
            else:
                active_psd_sum = None
                active_frames = 0

            if max_wf_rows > 0 and self.waterfall_history:
                wf_tail = list(self.waterfall_history)[-max_wf_rows:]
                waterfall_matrix = np.vstack(wf_tail)
            else:
                waterfall_matrix = np.empty((0, self.fft_size), dtype=np.float32)

            return {
                "revision": self.revision,
                "mode": mode,
                "paused": self.paused,
                "remove_dc": self.remove_dc,
                "active_psd_sum": active_psd_sum,
                "active_frames": active_frames,
                "acum_frames": acum_frames,
                "total_frames": self.total_frames,
                "recent_clip_fraction": self.recent_clip_fraction,
                "power_history": list(self.power_history),
                "waterfall_matrix": waterfall_matrix,
                "started_monotonic": self.started_monotonic,
                "stderr_lines": list(self.stderr_lines),
                "stream_error": self.stream_error,
                "stream_ended": self.stream_ended,
                "reconnecting": self.reconnecting,
                "reconnect_attempt": self.reconnect_attempt,
            }

    def snapshot_for_save(self) -> dict[str, object]:
        """Return a complete thread-safe snapshot including waterfall history for disk export."""
        with self.lock:
            ema_copy = (
                self.ema_psd_unshifted.copy()
                if self.ema_psd_unshifted is not None
                else None
            )
            acum_copy = self.acum_psd_sum.copy()
            acum_frames = self.acum_frame_count
            if self.mode == "INTEGRATE" and acum_frames > 0:
                active_psd_sum = acum_copy
                active_frames = acum_frames
            elif ema_copy is not None:
                active_psd_sum = ema_copy
                active_frames = 1
            else:
                active_psd_sum = None
                active_frames = 0

            if self.waterfall_history:
                waterfall_linear = np.vstack(list(self.waterfall_history)).astype(
                    np.float64
                )
                waterfall_timestamps = list(self.waterfall_timestamps)
            else:
                waterfall_linear = np.empty((0, self.fft_size), dtype=np.float64)
                waterfall_timestamps = []

            acum_clip_frac = (
                float(self.acum_clipped) / float(self.acum_u8)
                if self.acum_u8 > 0
                else 0.0
            )
            return {
                "remove_dc": self.remove_dc,
                "active_psd_sum": active_psd_sum,
                "active_frames": active_frames,
                "acum_psd_sum": acum_copy,
                "acum_frames": acum_frames,
                "samples_processed": self.samples_processed,
                "recent_clip_fraction": self.recent_clip_fraction,
                "acum_clip_fraction": acum_clip_frac,
                "power_history": list(self.power_history),
                "waterfall_linear": waterfall_linear,
                "waterfall_timestamps": waterfall_timestamps,
            }


def stderr_drain_worker(
    pipe, state: MonitorState, stop_event: threading.Event
) -> None:
    """Drain rtl_sdr stderr so messages never corrupt curses or stall the pipe."""
    try:
        while not stop_event.is_set():
            raw_line = pipe.readline()
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace")
            state.push_stderr(text)
    except Exception:
        pass


def acquisition_worker(
    state: MonitorState,
    stop_event: threading.Event,
    shutting_down: threading.Event,
    config: dict[str, object],
    proc: subprocess.Popen[bytes] | None,
) -> None:
    """Continuously read cu8 frames, compute FFT PSD batches, and update state."""
    center_freq_hz = int(config["center_freq_hz"])
    sample_rate_hz = int(config["sample_rate_hz"])
    fft_size = int(config["fft_size"])
    batch_frames = int(config["batch_frames"])
    simulate = bool(config["simulate"])

    window = make_window(str(config["window"]), fft_size)
    batch_samples = batch_frames * fft_size
    batch_bytes = batch_samples * 2
    rng = np.random.default_rng()
    leftover = np.empty(0, dtype=np.complex64)

    try:
        while not stop_event.is_set():
            if simulate:
                if shutting_down.is_set():
                    break
                raw_bytes = generate_synthetic_cu8(
                    num_samples=batch_samples,
                    sample_rate_hz=sample_rate_hz,
                    center_freq_hz=center_freq_hz,
                    rng=rng,
                    fft_size=fft_size,
                )
                # Pace simulation cleanly at ~12 FPS so the live UI stays smooth.
                time.sleep(0.08)
            else:
                if proc is None or proc.stdout is None:
                    state.set_stream_ended("Missing rtl_sdr stdout pipe.")
                    break
                raw_bytes = read_exact(proc.stdout, batch_bytes)
                if not raw_bytes:
                    if shutting_down.is_set() or stop_event.is_set():
                        break
                    rc = proc.poll()
                    last_err = state.last_stderr_line()
                    msg = (
                        f"rtl_sdr exited (code {rc}): {last_err}"
                        if last_err
                        else f"rtl_sdr stream closed (exit code {rc})."
                    )
                    state.set_stream_ended(msg)
                    break

            if shutting_down.is_set() or stop_event.is_set():
                # Keep draining stdout until rtl_sdr exits on SIGTERM, skipping DSP.
                continue

            samples, clipped, total_u8 = cu8_to_complex(raw_bytes)
            if leftover.size > 0:
                samples = np.concatenate((leftover, samples))

            n_complete = samples.size // fft_size
            usable = n_complete * fft_size
            leftover = samples[usable:]
            if n_complete == 0:
                continue

            batch_psd_sum, batch_power_sum, actual_frames = compute_batch_psd(
                samples[:usable],
                fft_size=fft_size,
                sample_rate_hz=sample_rate_hz,
                window=window,
                remove_dc=state.is_remove_dc(),
            )
            state.update_batch(
                batch_psd_sum=batch_psd_sum,
                batch_power_sum=batch_power_sum,
                n_frames=actual_frames,
                clipped=clipped,
                total_u8=total_u8,
                num_samples=usable,
            )
    except Exception as exc:
        if not (shutting_down.is_set() or stop_event.is_set()):
            state.set_stream_ended(f"Acquisition error: {exc}")


def load_baseline_psd(
    baseline_dir: Path, expected_fft_size: int
) -> tuple[np.ndarray, str]:
    """Load an OFF-source linear PSD array from a prior observation directory."""
    obs_path = baseline_dir / "observation.npz"
    if not obs_path.exists():
        raise FileNotFoundError(f"Baseline observation.npz not found: {obs_path}")
    with np.load(obs_path, allow_pickle=False) as data:
        psd_linear = data["psd_linear"].astype(np.float64)
    if psd_linear.ndim != 1 or psd_linear.shape[0] != expected_fft_size:
        raise ValueError(
            f"Baseline FFT size {psd_linear.shape} does not match expected ({expected_fft_size},)."
        )
    return psd_linear, baseline_dir.name


def save_snapshot(
    state: MonitorState,
    config: dict[str, object],
    preset: CapturePreset | None,
    args: argparse.Namespace,
    started_iso: str,
    cal_off_psd: np.ndarray | None = None,
    cal_enabled: bool = False,
) -> Path:
    """Save the current integrated/live spectrum and waterfall snapshot to disk."""
    snap = state.snapshot_for_save()
    acum_frames = int(snap["acum_frames"])
    active_psd_sum = snap["active_psd_sum"]
    active_frames = int(snap["active_frames"])

    # Prefer accumulated integrated spectrum if available; otherwise use current EMA.
    if acum_frames > 0:
        psd_linear, psd_db = finalize_psd(snap["acum_psd_sum"], acum_frames)
        frame_count = acum_frames
        clip_fraction = float(snap["acum_clip_fraction"])
    elif active_psd_sum is not None and active_frames > 0:
        psd_linear, psd_db = finalize_psd(active_psd_sum, active_frames)
        frame_count = active_frames
        clip_fraction = float(snap["recent_clip_fraction"])
    else:
        raise RuntimeError("No frames captured yet to save.")

    center_freq_hz = int(config["center_freq_hz"])
    sample_rate_hz = int(config["sample_rate_hz"])
    fft_size = int(config["fft_size"])
    freqs_hz = frequency_axis_hz(center_freq_hz, sample_rate_hz, fft_size)

    validate_storage(
        args.output_dir,
        estimated_bytes=2_000_000,
        require_mount=bool(args.require_mount),
    )

    now_dt = datetime.now(timezone.utc)
    if args.label:
        base_tag = sanitize_label(args.label)
    elif preset is not None:
        base_tag = preset.name
    else:
        base_tag = f"{center_freq_hz / 1e6:.3f}MHz".replace(".", "p")
    tag = f"{base_tag}{'_sim' if config['simulate'] else ''}_snap"

    run_dir = make_unique_run_dir(args.output_dir, tag=tag, started_utc=now_dt)
    power_series = np.asarray(snap["power_history"], dtype=np.float64)
    effective_s = float(frame_count * fft_size) / float(sample_rate_hz)

    result = {
        "freqs_hz": freqs_hz,
        "psd_linear": psd_linear,
        "psd_db": psd_db,
        "waterfall_linear": snap["waterfall_linear"],
        "waterfall_timestamps": snap["waterfall_timestamps"],
        "total_power_series": power_series,
        "frame_count": frame_count,
        "clip_fraction": clip_fraction,
        "effective_integration_s": effective_s,
        "radiometer_sigma_rel": 1.0 / math.sqrt(float(frame_count)),
    }

    snap_config = {
        **config,
        "duration_s": effective_s,
        "interval_s": 0.0,
        "save_iq": False,
        "remove_dc": bool(snap["remove_dc"]),
    }

    write_outputs(
        run_dir=run_dir,
        result=result,
        config=snap_config,
        preset=preset,
        args=args,
        started_iso=started_iso,
        ended_iso=utc_now_iso(),
        samples_processed=int(snap["samples_processed"]),
        aborted_early=False,
    )

    if cal_enabled and cal_off_psd is not None and cal_off_psd.shape == psd_linear.shape:
        cal = compute_on_off_calibration(psd_linear, cal_off_psd)
        cal_csv_path = run_dir / "calibrated_spectrum.csv"
        with cal_csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "freq_hz",
                    "freq_mhz",
                    "on_psd_linear",
                    "off_psd_linear",
                    "ratio_linear",
                    "calibrated_db",
                    "excess_linear",
                ]
            )
            ratio_arr = cal["ratio_linear"]
            cal_db_arr = cal["calibrated_db"]
            excess_arr = cal["excess_linear"]
            assert ratio_arr is not None and cal_db_arr is not None and excess_arr is not None
            for idx in range(fft_size):
                f_hz = float(freqs_hz[idx])
                writer.writerow(
                    [
                        f"{f_hz:.2f}",
                        f"{f_hz / 1e6:.6f}",
                        f"{float(psd_linear[idx]):.10e}",
                        f"{float(cal_off_psd[idx]):.10e}",
                        f"{float(ratio_arr[idx]):.10e}",
                        f"{float(cal_db_arr[idx]):.6f}",
                        f"{float(excess_arr[idx]):.10e}",
                    ]
                )

    return run_dir


HELP_SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "SINTONÍA SDR (aplicar con Enter)",
        (
            ("[↑] [↓]", "Subir / bajar ganancia (±5 dB)"),
            ("[←] [→]", "Mover frecuencia (½ banda)"),
            ("[F]", "Escribir frecuencia (MHz)"),
            ("[G]", "Escribir ganancia (dB o auto)"),
            ("[P]", "Cambiar preset de hardware"),
            ("[Enter]", "Aplicar cambios al SDR"),
            ("[Esc]", "Deshacer cambios pendientes"),
        ),
    ),
    (
        "CALIBRACIÓN ON/OFF",
        (
            ("[C]", "Capturar ref. OFF (cielo frío)"),
            ("[B]", "Alternar Calibrado vs. crudo"),
        ),
    ),
    (
        "VISTA Y GRÁFICO",
        (
            ("[W]", "Vista (Mixta / Cascada / Espectro)"),
            ("[M]", "Alternar En Vivo / Integrar"),
            ("[R]", "Reiniciar promedio y cascada"),
            ("[Espacio]", "Pausar / reanudar pantalla"),
            ("[S]", "Guardar captura (.csv / .npz)"),
        ),
    ),
    (
        "AVANZADO Y SISTEMA",
        (
            ("[T]", "Cambiar tasa de muestreo (MSPS)"),
            ("[X]", "Cambiar tamaño FFT (512..4096)"),
            ("[K]", "Corrección de cristal (PPM)"),
            ("[D]", "Activar / quitar filtro DC central"),
            ("[H]", "Mostrar / ocultar barra RPi"),
            ("[Q]", "Salir del monitor"),
        ),
    ),
)


def _help_section_height(
    sections: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
) -> int:
    """Return rendered row count for a group of help sections."""
    if not sections:
        return 0
    return sum(1 + len(items) for _, items in sections) + (len(sections) - 1)


def draw_help_column(
    stdscr: curses.window,
    start_y: int,
    start_x: int,
    max_rows: int,
    col_width: int,
    sections: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
    colors: dict[str, int],
    scroll_offset: int = 0,
) -> int:
    """Draw categorized one-key-per-line help entries and return max scroll offset."""
    if max_rows <= 0 or col_width <= 8:
        return 0

    rows: list[tuple[str, str, str]] = []
    for sec_idx, (sec_title, items) in enumerate(sections):
        if sec_idx > 0:
            rows.append(("blank", "", ""))
        rows.append(("header", sec_title, ""))
        for key, desc in items:
            rows.append(("item", key, desc))

    max_scroll = max(0, len(rows) - max_rows)
    offset = max(0, min(scroll_offset, max_scroll))
    visible = rows[offset : offset + max_rows]
    key_col = 10

    for row_i, (kind, first, second) in enumerate(visible):
        y = start_y + row_i
        if kind == "header":
            safe_addstr(
                stdscr,
                y,
                start_x,
                first[:col_width],
                colors["warn"] | curses.A_BOLD,
            )
        elif kind == "item":
            badge = f"{first:<{key_col}}"[:col_width]
            safe_addstr(
                stdscr,
                y,
                start_x,
                badge,
                colors["ok"] | curses.A_BOLD,
            )
            desc_avail = col_width - len(badge)
            if desc_avail > 0 and second:
                safe_addstr(stdscr, y, start_x + len(badge), second[:desc_avail], 0)

    return max_scroll


def render_help_overlay(
    stdscr: curses.window,
    max_y: int,
    max_x: int,
    help_scroll: int,
    colors: dict[str, int],
) -> int:
    """Draw the clean full-panel categorized help overlay and return clamped scroll."""
    stdscr.erase()
    safe_addstr(
        stdscr,
        0,
        0,
        " AYUDA — Controles de RAL-Station".ljust(max_x - 1),
        colors["header"],
    )

    body_start_y = 2
    body_rows = max(4, max_y - 4)
    needed_two_col = max(
        _help_section_height(HELP_SECTIONS[:2]),
        _help_section_height(HELP_SECTIONS[2:]),
    )

    if max_x >= 94 and body_rows >= needed_two_col:
        split_x = max_x // 2 - 1
        left_width = max(10, split_x - 2)
        right_width = max(10, max_x - (split_x + 3))
        draw_help_column(
            stdscr,
            start_y=body_start_y,
            start_x=2,
            max_rows=body_rows,
            col_width=left_width,
            sections=HELP_SECTIONS[:2],
            colors=colors,
            scroll_offset=0,
        )
        for sep_i in range(min(body_rows, needed_two_col)):
            safe_addstr(stdscr, body_start_y + sep_i, split_x, "│", colors["dim"])
        draw_help_column(
            stdscr,
            start_y=body_start_y,
            start_x=split_x + 2,
            max_rows=body_rows,
            col_width=right_width,
            sections=HELP_SECTIONS[2:],
            colors=colors,
            scroll_offset=0,
        )
        clamped_scroll = 0
        max_scroll = 0
    else:
        max_scroll = draw_help_column(
            stdscr,
            start_y=body_start_y,
            start_x=2,
            max_rows=body_rows,
            col_width=max(10, max_x - 4),
            sections=HELP_SECTIONS,
            colors=colors,
            scroll_offset=help_scroll,
        )
        clamped_scroll = max(0, min(help_scroll, max_scroll))

    safe_addstr(stdscr, max_y - 2, 0, "-" * (max_x - 1), colors["dim"])
    if max_scroll > 0:
        footer = (
            f" [↑↓] Desplazar ({clamped_scroll + 1}/{max_scroll + 1})   |   "
            "[?] o [Esc] Volver al gráfico   |   [Q] Salir"
        )
    else:
        footer = " Presioná [?] o [Esc] para volver al gráfico   |   [Q] Salir"
    safe_addstr(stdscr, max_y - 1, 0, footer, colors["accent"])
    return clamped_scroll


def draw_keybar(
    stdscr: curses.window,
    y: int,
    prefix: str,
    items: list[tuple[str, str]],
    colors: dict[str, int],
) -> None:
    """Render a bottom shortcut bar with highlighted key badges and white labels."""
    max_y, max_x = stdscr.getmaxyx()
    limit_x = max_x - (1 if y == max_y - 1 else 0)
    if y < 0 or y >= max_y or limit_x <= 0:
        return

    safe_addstr(stdscr, y, 0, prefix, colors["dim"])
    col = len(prefix)
    key_attr = colors["accent"] | curses.A_BOLD
    for idx, (key, label) in enumerate(items):
        if col >= limit_x:
            break
        safe_addstr(stdscr, y, col, key, key_attr)
        col += len(key)
        if col >= limit_x:
            break
        label_txt = f" {label}" + ("  " if idx + 1 < len(items) else "")
        safe_addstr(stdscr, y, col, label_txt, 0)
        col += len(label_txt)


def init_colors() -> tuple[dict[str, int], list[int]]:
    """Initialize optional UI and 5-tier waterfall colors with monochrome fallback."""
    wf_attrs = [
        curses.A_DIM,
        curses.A_NORMAL,
        curses.A_NORMAL,
        curses.A_BOLD,
        curses.A_BOLD,
    ]
    colors = {
        "header": curses.A_BOLD,
        "ok": curses.A_BOLD,
        "warn": curses.A_BOLD,
        "err": curses.A_BOLD,
        "dim": curses.A_DIM,
        "accent": curses.A_BOLD,
    }
    if not curses.has_colors():
        return colors, wf_attrs

    try:
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_GREEN, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        curses.init_pair(4, curses.COLOR_RED, -1)
        colors["header"] = curses.color_pair(1) | curses.A_BOLD
        colors["accent"] = curses.color_pair(1)
        colors["ok"] = curses.color_pair(2) | curses.A_BOLD
        colors["warn"] = curses.color_pair(3) | curses.A_BOLD
        colors["err"] = curses.color_pair(4) | curses.A_BOLD

        if curses.COLOR_PAIRS >= 10:
            curses.init_pair(5, curses.COLOR_BLUE, -1)
            curses.init_pair(6, curses.COLOR_CYAN, -1)
            curses.init_pair(7, curses.COLOR_GREEN, -1)
            curses.init_pair(8, curses.COLOR_YELLOW, -1)
            curses.init_pair(9, curses.COLOR_RED, -1)
            wf_attrs = [
                curses.color_pair(5) | curses.A_DIM,
                curses.color_pair(6),
                curses.color_pair(7),
                curses.color_pair(8) | curses.A_BOLD,
                curses.color_pair(9) | curses.A_BOLD,
            ]
    except curses.error:
        pass
    return colors, wf_attrs


class StreamController:
    """Lifecycle manager for restarting rtl_sdr or simulated workers with auto-reconnect."""

    def __init__(self, state: MonitorState, auto_reconnect: bool = True) -> None:
        self.state = state
        self.auto_reconnect = auto_reconnect
        self._proc_lock = threading.Lock()
        self._shutting_down = threading.Event()
        self._worker_stop_event = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._reader_thread: threading.Thread | None = None

    def _cleanup_proc(
        self,
        proc: subprocess.Popen[bytes] | None,
        stderr_thread: threading.Thread | None,
        local_stop: threading.Event | None = None,
    ) -> None:
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    if local_stop is not None:
                        local_stop.set()
                    proc.kill()
                    proc.wait(timeout=1.0)
        if local_stop is not None:
            local_stop.set()
        if stderr_thread is not None:
            stderr_thread.join(timeout=1.0)
        if proc is not None:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass

    def _supervisor_worker(self, config: dict[str, object]) -> None:
        """Keep rtl_sdr connected by retrying with exponential backoff on USB drops."""
        allow_reconnect = bool(config.get("auto_reconnect", self.auto_reconnect))
        attempt = 0

        while not self._shutting_down.is_set() and not self._worker_stop_event.is_set():
            proc: subprocess.Popen[bytes] | None = None
            stderr_thread: threading.Thread | None = None
            local_stop = threading.Event()
            frames_before = self.state.get_total_frames()

            try:
                cmd = build_rtl_sdr_command(
                    device=int(config["device"]),
                    center_freq_hz=int(config["center_freq_hz"]),
                    sample_rate_hz=int(config["sample_rate_hz"]),
                    gain_arg=str(config["gain_arg"]),
                    ppm=int(config["ppm"]),
                    bias_tee=bool(config["bias_tee"]),
                )
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=int(config["batch_frames"]) * int(config["fft_size"]) * 2,
                )
                with self._proc_lock:
                    self._proc = proc
                    self._stderr_thread = None

                if proc.stderr is not None:
                    stderr_thread = threading.Thread(
                        target=stderr_drain_worker,
                        args=(proc.stderr, self.state, local_stop),
                        daemon=True,
                    )
                    with self._proc_lock:
                        self._stderr_thread = stderr_thread
                    stderr_thread.start()

                acquisition_worker(
                    self.state,
                    self._worker_stop_event,
                    self._shutting_down,
                    config,
                    proc,
                )
            except OSError as exc:
                self.state.push_stderr(f"Failed to launch rtl_sdr: {exc}")
            finally:
                self._cleanup_proc(proc, stderr_thread, local_stop)
                with self._proc_lock:
                    self._proc = None
                    self._stderr_thread = None

            if self._shutting_down.is_set() or self._worker_stop_event.is_set():
                break

            if self.state.get_total_frames() > frames_before:
                attempt = 0

            if not allow_reconnect:
                break

            attempt += 1
            backoff_s = min(5.0, 1.0 * (2 ** min(attempt - 1, 3)))
            self.state.set_reconnecting(
                f"SDR desconectado. Reintentando en {backoff_s:.0f}s (intento #{attempt})...",
                attempt=attempt,
            )
            if self._worker_stop_event.wait(backoff_s):
                break

    def start(self, config: dict[str, object]) -> None:
        """Start acquisition (and auto-reconnecting rtl_sdr supervisor when live)."""
        self._shutting_down = threading.Event()
        self._worker_stop_event = threading.Event()
        cfg_copy = dict(config)

        if cfg_copy["simulate"]:
            reader_thread = threading.Thread(
                target=acquisition_worker,
                args=(
                    self.state,
                    self._worker_stop_event,
                    self._shutting_down,
                    cfg_copy,
                    None,
                ),
                daemon=True,
            )
        else:
            reader_thread = threading.Thread(
                target=self._supervisor_worker,
                args=(cfg_copy,),
                daemon=True,
            )

        with self._proc_lock:
            self._proc = None
            self._stderr_thread = None
            self._reader_thread = reader_thread
        reader_thread.start()

    def stop(self) -> None:
        """Stop active workers, reconnect backoff, and subprocess without deadlocks."""
        self._shutting_down.set()
        self._worker_stop_event.set()
        with self._proc_lock:
            proc = self._proc
            reader_thread = self._reader_thread
            stderr_thread = self._stderr_thread

        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)

        if reader_thread is not None:
            reader_thread.join(timeout=2.5)
        if stderr_thread is not None:
            stderr_thread.join(timeout=1.0)

        with self._proc_lock:
            self._proc = None
            self._reader_thread = None
            self._stderr_thread = None

    def restart(self, new_config: dict[str, object]) -> None:
        """Stop current stream, let USB settle, reconfigure state, and start."""
        self.stop()
        if not new_config["simulate"]:
            # Give libusb/usbfs time to release the DTV/RTL-SDR bulk endpoint cleanly.
            time.sleep(0.15)
        self.state.reconfigure(int(new_config["fft_size"]))
        self.start(new_config)


RPI_THROTTLE_BITS: tuple[tuple[int, str], ...] = (
    (0x1, "SUBTENSION_ACTIVA"),
    (0x2, "CPU_LIMITADA"),
    (0x4, "THROTTLING_ACTIVO"),
    (0x8, "TEMP_ALTA"),
    (0x10000, "SUBTENSION_PREVIA"),
    (0x20000, "CPU_LIM_PREVIA"),
    (0x40000, "THROT_PREVIO"),
    (0x80000, "TEMP_PREVIA"),
)


def decode_rpi_throttled(raw_value: int) -> dict[str, object]:
    """Decode Raspberry Pi firmware vcgencmd get_throttled bitmask."""
    flags = [label for bit, label in RPI_THROTTLE_BITS if raw_value & bit]
    undervolt_now = bool(raw_value & 0x1)
    undervolt_past = bool(raw_value & 0x10000)

    if undervolt_now:
        badge = "SUBTENSION!"
        severity = "err"
    elif raw_value & (0x2 | 0x4 | 0x8):
        badge = "THROT!"
        severity = "err"
    elif undervolt_past:
        badge = "SUBT. PREVIA"
        severity = "warn"
    elif raw_value & (0x20000 | 0x40000 | 0x80000):
        badge = "THROT. PREV."
        severity = "warn"
    else:
        badge = "OK"
        severity = "ok"

    return {
        "raw_hex": f"0x{raw_value:x}",
        "flags": flags,
        "badge": badge,
        "severity": severity,
        "undervolt_now": undervolt_now,
        "undervolt_past": undervolt_past,
    }


class RPiHealthMonitor:
    """Background Raspberry Pi undervoltage and SoC thermal telemetry poller."""

    def __init__(self, poll_interval_s: float = 2.0) -> None:
        self.poll_interval_s = poll_interval_s
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._vcgencmd_path = shutil.which("vcgencmd")
        self._last_signature: tuple[object, ...] | None = None

        self._available = False
        self._raw_hex = "0x0"
        self._flags: list[str] = []
        self._badge = "N/D"
        self._severity = "dim"
        self._undervolt_now = False
        self._undervolt_past = False
        self._temp_c: float | None = None
        self._revision = 0

    def _read_temp_c(self) -> float | None:
        thermal_path = Path("/sys/class/thermal/thermal_zone0/temp")
        try:
            if thermal_path.is_file():
                raw = thermal_path.read_text(encoding="utf-8").strip()
                return float(int(raw)) / 1000.0
        except (OSError, ValueError):
            pass
        return None

    def _read_throttled_raw(self) -> int | None:
        if self._vcgencmd_path:
            try:
                proc = subprocess.run(
                    [self._vcgencmd_path, "get_throttled"],
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                    check=False,
                )
                out = proc.stdout.strip()
                if proc.returncode == 0 and "=" in out:
                    hex_str = out.split("=", 1)[1].strip()
                    return int(hex_str, 16)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass

        hwmon_root = Path("/sys/devices/platform/soc/soc:firmware/raspberrypi-hwmon/hwmon")
        try:
            if hwmon_root.exists():
                for alarm_file in hwmon_root.glob("*/in0_lcrit_alarm"):
                    val = alarm_file.read_text(encoding="utf-8").strip()
                    return 0x1 if val == "1" else 0x0
        except OSError:
            pass
        return None

    def _poll_once(self) -> None:
        raw_val = self._read_throttled_raw()
        temp_c = self._read_temp_c()
        temp_rounded = round(temp_c, 1) if temp_c is not None else None

        if raw_val is not None:
            decoded = decode_rpi_throttled(raw_val)
            available = True
            raw_hex = str(decoded["raw_hex"])
            flags = list(decoded["flags"])
            badge = str(decoded["badge"])
            severity = str(decoded["severity"])
            uv_now = bool(decoded["undervolt_now"])
            uv_past = bool(decoded["undervolt_past"])
        else:
            available = False
            raw_hex = "N/D"
            flags = []
            badge = "N/D"
            severity = "dim"
            uv_now = False
            uv_past = False

        signature = (available, raw_hex, temp_rounded)
        with self._lock:
            self._available = available
            self._raw_hex = raw_hex
            self._flags = flags
            self._badge = badge
            self._severity = severity
            self._undervolt_now = uv_now
            self._undervolt_past = uv_past
            self._temp_c = temp_c
            if signature != self._last_signature:
                self._last_signature = signature
                self._revision += 1

    def _worker(self) -> None:
        while not self._stop_event.is_set():
            self._poll_once()
            if self._stop_event.wait(self.poll_interval_s):
                break

    def start(self) -> None:
        """Poll initial state and start background RPi health polling thread."""
        self._stop_event.clear()
        self._poll_once()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop background RPi health polling cleanly."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def get_revision(self) -> int:
        """Return revision counter incremented when RPi power/thermal state changes."""
        with self._lock:
            return self._revision

    def snapshot(self) -> dict[str, object]:
        """Return latest thread-safe Raspberry Pi power and temperature status."""
        with self._lock:
            return {
                "available": self._available,
                "raw_hex": self._raw_hex,
                "flags": list(self._flags),
                "badge": self._badge,
                "severity": self._severity,
                "undervolt_now": self._undervolt_now,
                "undervolt_past": self._undervolt_past,
                "temp_c": self._temp_c,
            }


def run_curses_ui(
    stdscr: curses.window,
    state: MonitorState,
    controller: StreamController,
    rpi_health: RPiHealthMonitor,
    stop_event: threading.Event,
    config: dict[str, object],
    preset: CapturePreset | None,
    args: argparse.Namespace,
    started_iso: str,
    baseline_psd: np.ndarray | None = None,
    baseline_label: str | None = None,
) -> None:
    """Main interactive curses render and keyboard event loop."""
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    stdscr.timeout(80)
    colors, wf_attrs = init_colors()

    active_config = dict(config)
    active_preset = preset
    draft_config = dict(config)
    draft_preset = preset

    center_freq_hz = int(active_config["center_freq_hz"])
    sample_rate_hz = int(active_config["sample_rate_hz"])
    fft_size = int(active_config["fft_size"])
    freqs_hz = frequency_axis_hz(center_freq_hz, sample_rate_hz, fft_size)
    freqs_mhz = freqs_hz / 1e6
    hi_mhz = HI_REST_FREQ_HZ / 1e6
    hi_in_band = float(freqs_mhz[0]) <= hi_mhz <= float(freqs_mhz[-1])

    view_mode = "SPLIT"
    show_rpi_bar = bool(getattr(args, "rpi_health", False))
    show_help = False
    help_scroll = 0
    edit_field: str | None = None
    edit_prompt = ""
    edit_buf: list[str] = []

    smooth_y_min: float | None = None
    smooth_y_max: float | None = None
    toast_msg = ""
    toast_until = 0.0

    cal_off_psd: np.ndarray | None = (
        np.array(baseline_psd, dtype=np.float64, copy=True)
        if baseline_psd is not None
        else None
    )
    cal_label: str | None = baseline_label if baseline_psd is not None else None
    cal_active: bool = cal_off_psd is not None
    if cal_active and cal_label:
        toast_msg = f"Base OFF cargada ({cal_label}) — ON/OFF calibrado activo"
        toast_until = time.monotonic() + 4.5

    last_rev = -1
    last_rpi_rev = -1
    last_dims = (0, 0)
    last_toast_active = False
    force_redraw = True
    last_draw_ms = 0.0

    def set_edit_mode(field: str | None, prompt: str = "") -> None:
        nonlocal edit_field, edit_prompt, edit_buf, force_redraw
        edit_field = field
        edit_prompt = prompt
        edit_buf = []
        try:
            curses.curs_set(1 if field is not None else 0)
        except curses.error:
            pass
        force_redraw = True

    def apply_draft() -> None:
        nonlocal active_config, active_preset, started_iso
        nonlocal center_freq_hz, sample_rate_hz, fft_size
        nonlocal freqs_hz, freqs_mhz, hi_in_band
        nonlocal smooth_y_min, smooth_y_max, toast_msg, toast_until, force_redraw
        nonlocal cal_off_psd, cal_label, cal_active

        diffs = format_pending_changes(
            active_config, draft_config, active_preset, draft_preset
        )
        if not diffs and not state.is_stream_ended() and not state.is_reconnecting():
            toast_msg = "No hay cambios pendientes para aplicar."
            toast_until = time.monotonic() + 2.5
            force_redraw = True
            return

        old_fft = fft_size
        old_rate = sample_rate_hz
        old_gain = str(active_config["gain_arg"])

        new_cfg = dict(draft_config)
        controller.restart(new_cfg)
        active_config = new_cfg
        active_preset = draft_preset
        started_iso = utc_now_iso()
        center_freq_hz = int(active_config["center_freq_hz"])
        sample_rate_hz = int(active_config["sample_rate_hz"])
        fft_size = int(active_config["fft_size"])
        freqs_hz = frequency_axis_hz(center_freq_hz, sample_rate_hz, fft_size)
        freqs_mhz = freqs_hz / 1e6
        hi_in_band = float(freqs_mhz[0]) <= hi_mhz <= float(freqs_mhz[-1])
        smooth_y_min = None
        smooth_y_max = None

        cal_note = ""
        if cal_off_psd is not None:
            if fft_size != old_fft or sample_rate_hz != old_rate:
                cal_off_psd = None
                cal_label = None
                cal_active = False
                cal_note = " (Ref. OFF limpiada: cambió FFT/tasa)"
            elif str(active_config["gain_arg"]) != old_gain:
                cal_note = " (¡OJO: ganancia distinta a OFF!)"

        toast_msg = (
            ("Aplicado: " + "  ".join(diffs) if diffs else "Flujo SDR reconectado.")
            + cal_note
        )
        toast_until = time.monotonic() + 4.5
        force_redraw = True

    def undo_draft() -> None:
        nonlocal draft_config, draft_preset, toast_msg, toast_until, force_redraw

        diffs = format_pending_changes(
            active_config, draft_config, active_preset, draft_preset
        )
        if not diffs:
            toast_msg = "No hay cambios pendientes para deshacer."
            toast_until = time.monotonic() + 2.0
            force_redraw = True
            return

        draft_config = dict(active_config)
        draft_preset = active_preset
        toast_msg = "Cambios pendientes descartados."
        toast_until = time.monotonic() + 3.0
        force_redraw = True

    try:
        while not stop_event.is_set():
            now = time.monotonic()
            cur_dims = stdscr.getmaxyx()
            max_y, max_x = cur_dims
            top_rows = 4 + (1 if show_rpi_bar else 0)
            min_y = top_rows + 12

            if max_y < min_y or max_x < 55:
                if force_redraw or cur_dims != last_dims:
                    stdscr.erase()
                    safe_addstr(
                        stdscr,
                        0,
                        0,
                        f"Ventana muy chica ({max_x}x{max_y}). Agrandá a >= 55x{min_y} o [Q] para salir.",
                        colors["warn"],
                    )
                    stdscr.refresh()
                    last_dims = cur_dims
                    force_redraw = False
                ch = stdscr.getch()
                if ch in (ord("q"), ord("Q")):
                    stop_event.set()
                    break
                continue

            cur_rev = state.get_revision()
            cur_rpi_rev = rpi_health.get_revision()
            toast_active = bool(toast_msg) and (now < toast_until)
            if toast_msg and not toast_active:
                toast_msg = ""

            needs_draw = (
                force_redraw
                or cur_rev != last_rev
                or cur_rpi_rev != last_rpi_rev
                or cur_dims != last_dims
                or toast_active != last_toast_active
            )

            avail_rows = max(4, max_y - (top_rows + 5))
            plot_start_y = top_rows
            x_axis_y = plot_start_y + avail_rows
            spark_y = x_axis_y + 1
            draft_bar_y = spark_y + 1
            rf_bar_y = draft_bar_y + 1
            ui_bar_y = rf_bar_y + 1

            if needs_draw and show_help:
                t_draw_start = time.perf_counter()
                help_scroll = render_help_overlay(
                    stdscr, max_y, max_x, help_scroll, colors
                )
                stdscr.refresh()
                last_draw_ms = (time.perf_counter() - t_draw_start) * 1000.0
                last_rev = cur_rev
                last_rpi_rev = cur_rpi_rev
                last_dims = cur_dims
                last_toast_active = toast_active
                force_redraw = False
            elif needs_draw:
                t_draw_start = time.perf_counter()

                if view_mode == "SPECTRUM":
                    spec_height = avail_rows
                    wf_height = 0
                elif view_mode == "WATERFALL":
                    spec_height = 0
                    wf_height = avail_rows
                else:
                    if avail_rows < 9:
                        spec_height = avail_rows
                        wf_height = 0
                    else:
                        wf_height = max(4, (avail_rows - 1) * 45 // 100)
                        spec_height = (avail_rows - 1) - wf_height

                snap = state.snapshot_for_ui(max_wf_rows=wf_height)
                rpi_snap = rpi_health.snapshot()
                stdscr.erase()

                preset_label = (
                    active_preset.name if active_preset is not None else "custom"
                )
                if active_config["simulate"]:
                    src_label = "SIMULADO"
                elif snap["reconnecting"] or snap["stream_ended"]:
                    src_label = "DESCONECTADO"
                else:
                    src_label = "EN VIVO"
                bias_label = "  |  BiasT: ON" if active_config["bias_tee"] else ""
                ppm_val = int(active_config["ppm"])
                ppm_str = f"  |  PPM: {ppm_val}" if ppm_val != 0 else ""
                header = (
                    f" RAL-Station  |  {preset_label} ({src_label})  |  "
                    f"{center_freq_hz / 1e6:.3f} MHz  |  {sample_rate_hz / 1e6:.3f} MSPS  |  "
                    f"Gan: {active_config['gain_arg']}{bias_label}{ppm_str}"
                )
                safe_addstr(stdscr, 0, 0, header.ljust(max_x - 1), colors["header"])

                clip_pct = float(snap["recent_clip_fraction"]) * 100.0
                if clip_pct > 0.1:
                    adc_tag = "SATURADO!"
                    adc_attr = colors["err"]
                elif clip_pct > 0.01:
                    adc_tag = "ALTO"
                    adc_attr = colors["warn"]
                else:
                    adc_tag = "OK"
                    adc_attr = colors["ok"]

                if snap["paused"]:
                    modo_str = "PAUSA"
                elif snap["mode"] == "INTEGRATE":
                    modo_str = "INTEGRAR"
                else:
                    modo_str = "EN VIVO"
                vista_str = VIEW_LABELS.get(view_mode, view_mode)
                cal_badge = (
                    " | CAL: ON/OFF"
                    if (cal_active and cal_off_psd is not None)
                    else (" | CAL: LISTA" if cal_off_psd is not None else "")
                )
                row1 = (
                    f" Modo: {modo_str:<8} | Vista: {vista_str:<8} | "
                    f"ADC: {adc_tag} ({clip_pct:.1f}%){cal_badge}"
                )
                safe_addstr(stdscr, 1, 0, row1, adc_attr if clip_pct > 0.01 else 0)

                if rpi_snap["available"]:
                    rpi_badge = str(rpi_snap["badge"])
                    rpi_sev = str(rpi_snap["severity"])
                    temp_c = rpi_snap["temp_c"]
                    temp_short = (
                        f" {float(temp_c):.0f}C"
                        if isinstance(temp_c, (int, float))
                        else ""
                    )
                    rpi_compact = f" | RPi: {rpi_badge}{temp_short}"
                    safe_addstr(
                        stdscr,
                        1,
                        len(row1),
                        rpi_compact,
                        colors.get(rpi_sev, colors["dim"]),
                    )
                    sdr_x = len(row1) + len(rpi_compact)
                else:
                    sdr_x = len(row1)

                if not active_config["simulate"]:
                    if snap["reconnecting"] or snap["stream_ended"]:
                        safe_addstr(
                            stdscr,
                            1,
                            sdr_x,
                            " | SDR: DESCONECTADO!",
                            colors["err"] | curses.A_REVERSE,
                        )
                    elif int(snap["total_frames"]) == 0:
                        safe_addstr(
                            stdscr,
                            1,
                            sdr_x,
                            " | SDR: CONECTANDO...",
                            colors["warn"],
                        )
                    else:
                        safe_addstr(stdscr, 1, sdr_x, " | SDR: OK", colors["ok"])

                active_psd_sum = snap["active_psd_sum"]
                active_frames = int(snap["active_frames"])
                is_calibrated_frame = False
                display_linear: np.ndarray | None = None
                if active_psd_sum is not None and active_frames > 0:
                    psd_linear, psd_db = finalize_psd(active_psd_sum, active_frames)
                    if (
                        cal_active
                        and cal_off_psd is not None
                        and cal_off_psd.shape == psd_linear.shape
                    ):
                        cal_data = compute_on_off_calibration(psd_linear, cal_off_psd)
                        ratio_arr = cal_data["ratio_linear"]
                        cal_db_arr = cal_data["calibrated_db"]
                        excess_arr = cal_data["excess_linear"]
                        assert (
                            ratio_arr is not None
                            and cal_db_arr is not None
                            and excess_arr is not None
                        )
                        display_linear = ratio_arr
                        display_db = cal_db_arr
                        excess_pct = float(np.max(excess_arr) * 100.0)
                        is_calibrated_frame = True
                    else:
                        display_linear = psd_linear
                        display_db = psd_db

                    peak_idx = int(np.argmax(display_db))
                    peak_db = float(display_db[peak_idx])
                    peak_mhz = float(freqs_mhz[peak_idx])
                    floor_db = float(np.median(display_db))
                    snr_db = peak_db - floor_db
                    if is_calibrated_frame:
                        row2 = (
                            f" Pico: {peak_db:+5.2f} dB ({peak_mhz:.2f} MHz) | "
                            f"Exc: {excess_pct:+5.1f}% | Base: {floor_db:+5.2f} dB"
                        )
                    else:
                        row2 = (
                            f" Pico: {peak_db:6.1f} dB ({peak_mhz:.2f} MHz) | "
                            f"Piso: {floor_db:6.1f} dB | SNR: {snr_db:4.1f} dB"
                        )
                    if snap["mode"] == "INTEGRATE" and int(snap["acum_frames"]) > 0:
                        t_eff = (
                            float(snap["acum_frames"]) * fft_size / float(sample_rate_hz)
                        )
                        row2 += f" | t={t_eff:.1f}s"
                    row2 += f" | {last_draw_ms:.1f} ms"
                    safe_addstr(stdscr, 2, 0, row2, colors["accent"])
                else:
                    psd_linear = None
                    display_linear = None
                    waiting_msg = " Esperando datos del SDR..."
                    if snap["stream_error"]:
                        waiting_msg = f" {snap['stream_error']}"
                    safe_addstr(stdscr, 2, 0, waiting_msg, colors["warn"])

                if show_rpi_bar:
                    temp_c = rpi_snap["temp_c"]
                    temp_full = (
                        f"{float(temp_c):.1f}C"
                        if isinstance(temp_c, (int, float))
                        else "N/D"
                    )
                    if rpi_snap["available"]:
                        flags_list = list(rpi_snap["flags"])
                        flags_txt = (
                            ",".join(flags_list) if flags_list else "OK (>4.63 V)"
                        )
                        rpi_line = (
                            f" Alimentación RPi: throttled={rpi_snap['raw_hex']} "
                            f"[{flags_txt}] | Temp: {temp_full}"
                        )
                        rpi_attr = colors.get(str(rpi_snap["severity"]), colors["ok"])
                    else:
                        rpi_line = (
                            f" Alimentación RPi: no detectada (equipo no es Raspberry Pi) | "
                            f"Temp: {temp_full}"
                        )
                        rpi_attr = colors["dim"]
                    safe_addstr(stdscr, 3, 0, rpi_line, rpi_attr)

                safe_addstr(stdscr, top_rows - 1, 0, "-" * (max_x - 1), colors["dim"])

                y_axis_width = 9
                plot_width = max(10, max_x - y_axis_width - 1)

                hi_col: int | None = None
                if hi_in_band:
                    hi_col = int(
                        round(
                            (hi_mhz - float(freqs_mhz[0]))
                            / max(1e-9, float(freqs_mhz[-1] - freqs_mhz[0]))
                            * float(plot_width - 1)
                        )
                    )
                    hi_col = max(0, min(plot_width - 1, hi_col))

                if spec_height > 0:
                    if display_linear is not None:
                        binned_lin = downsample_linear_psd(display_linear, plot_width)
                        binned_db = 10.0 * np.log10(np.maximum(binned_lin, 1e-30))
                        pad_db = 0.5 if is_calibrated_frame else 1.5
                        min_span_db = 2.5 if is_calibrated_frame else 6.0
                        target_min = float(np.floor(np.min(binned_db) - pad_db))
                        target_max = float(np.ceil(np.max(binned_db) + pad_db))
                        if target_max - target_min < min_span_db:
                            mid = 0.5 * (target_min + target_max)
                            target_min = mid - 0.5 * min_span_db
                            target_max = mid + 0.5 * min_span_db

                        if smooth_y_min is None or smooth_y_max is None:
                            smooth_y_min = target_min
                            smooth_y_max = target_max
                        else:
                            smooth_y_min = min(
                                target_min,
                                smooth_y_min + 0.15 * (target_min - smooth_y_min),
                            )
                            smooth_y_max = max(
                                target_max,
                                smooth_y_max + 0.15 * (target_max - smooth_y_max),
                            )

                        y_min = smooth_y_min
                        y_max = smooth_y_max
                        spec_rows = render_spectrum_rows(
                            binned_db,
                            y_min=y_min,
                            y_max=y_max,
                            height=spec_height,
                            hi_col=hi_col,
                        )
                        mid_row = spec_height // 2
                        y_mid = 0.5 * (y_min + y_max)
                        for idx, line in enumerate(spec_rows):
                            y_row = plot_start_y + idx
                            if idx == 0:
                                ylabel = f"{y_max:6.1f} |"
                            elif idx == mid_row:
                                ylabel = f"{y_mid:6.1f} |"
                            elif idx == spec_height - 1:
                                ylabel = f"{y_min:6.1f} |"
                            else:
                                ylabel = "       |"
                            safe_addstr(stdscr, y_row, 0, ylabel, colors["dim"])
                            safe_addstr(
                                stdscr, y_row, y_axis_width - 1, line, colors["ok"]
                            )
                    else:
                        stderr_tail = list(snap["stderr_lines"])
                        for idx, msg in enumerate(stderr_tail[:spec_height]):
                            safe_addstr(
                                stdscr, plot_start_y + idx, 2, msg, colors["dim"]
                            )

                if spec_height > 0 and wf_height > 0:
                    div_y = plot_start_y + spec_height
                    div_text = (
                        "       +-- Cascada (más reciente arriba) [·░▒▓█] "
                        + "-" * max(0, plot_width - 42)
                    )
                    safe_addstr(stdscr, div_y, 0, div_text, colors["dim"])

                if wf_height > 0:
                    wf_start_y = plot_start_y + (
                        spec_height + 1 if spec_height > 0 else 0
                    )
                    wf_matrix = np.asarray(snap["waterfall_matrix"])
                    if wf_matrix.ndim == 2 and wf_matrix.shape[0] > 0:
                        wf_recent = wf_matrix[-wf_height:]
                        if (
                            cal_active
                            and cal_off_psd is not None
                            and wf_recent.shape[1] == cal_off_psd.shape[0]
                        ):
                            wf_source = (
                                wf_recent
                                / np.maximum(cal_off_psd, 1e-30)[np.newaxis, :]
                            )
                        else:
                            wf_source = wf_recent
                        wf_binned_lin = downsample_linear_psd_2d(wf_source, plot_width)
                        wf_db = 10.0 * np.log10(np.maximum(wf_binned_lin, 1e-30))
                        if cal_active and cal_off_psd is not None:
                            wf_min = float(np.median(wf_db)) - 0.4
                            wf_max = max(
                                float(np.percentile(wf_db, 99.5)), wf_min + 2.0
                            )
                        else:
                            wf_min = float(np.median(wf_db)) - 1.5
                            wf_max = max(
                                float(np.percentile(wf_db, 99.5)), wf_min + 8.0
                            )
                        wf_display = wf_db[::-1]
                    else:
                        wf_display = np.empty((0, plot_width), dtype=np.float64)
                        wf_min = -100.0
                        wf_max = -90.0

                    for row_idx in range(wf_height):
                        y_row = wf_start_y + row_idx
                        if row_idx == 0:
                            ylabel = " ahora |"
                        elif row_idx == wf_height - 1:
                            ylabel = " antes |"
                        else:
                            ylabel = "       |"
                        safe_addstr(stdscr, y_row, 0, ylabel, colors["dim"])
                        if row_idx < wf_display.shape[0]:
                            draw_waterfall_row(
                                stdscr,
                                y_row,
                                y_axis_width - 1,
                                wf_display[row_idx],
                                wf_min,
                                wf_max,
                                wf_attrs,
                            )
                        elif spec_height == 0 and row_idx < len(snap["stderr_lines"]):
                            safe_addstr(
                                stdscr,
                                y_row,
                                y_axis_width,
                                str(snap["stderr_lines"][row_idx]),
                                colors["dim"],
                            )

                # Shared Frequency X-axis row
                left_lbl = f"{freqs_mhz[0]:.3f}M"
                right_lbl = f"{freqs_mhz[-1]:.3f}M"
                center_lbl = (
                    "^HI(1420.41)" if hi_in_band else f"{center_freq_hz / 1e6:.3f}M"
                )
                axis_chars = [" "] * plot_width
                for i, c in enumerate(left_lbl):
                    if i < plot_width:
                        axis_chars[i] = c
                c_pos = (
                    max(
                        0,
                        min(
                            plot_width - len(center_lbl),
                            (plot_width - len(center_lbl)) // 2,
                        ),
                    )
                    if not hi_in_band
                    else max(
                        0,
                        min(
                            plot_width - len(center_lbl),
                            (hi_col if hi_col is not None else plot_width // 2)
                            - len(center_lbl) // 2,
                        ),
                    )
                )
                if c_pos > len(left_lbl) + 1:
                    for i, c in enumerate(center_lbl):
                        if c_pos + i < plot_width:
                            axis_chars[c_pos + i] = c
                r_pos = plot_width - len(right_lbl)
                if r_pos > c_pos + len(center_lbl) + 1:
                    for i, c in enumerate(right_lbl):
                        if 0 <= r_pos + i < plot_width:
                            axis_chars[r_pos + i] = c
                safe_addstr(
                    stdscr,
                    x_axis_y,
                    0,
                    "  MHz  |" + "".join(axis_chars),
                    colors["dim"],
                )

                # Total power sparkline row
                pwr_hist = list(snap["power_history"])
                curr_pwr_str = f" {pwr_hist[-1]:.4f}" if pwr_hist else " ---"
                spark_width = max(8, max_x - 11 - len(curr_pwr_str))
                spark = render_sparkline(pwr_hist, spark_width)
                safe_addstr(
                    stdscr,
                    spark_y,
                    0,
                    f" Pot.  [{spark}]{curr_pwr_str}",
                    colors["accent"],
                )

                # Bottom APPLY bar + color-badged SDR / Menu bars
                pending_diffs = format_pending_changes(
                    active_config, draft_config, active_preset, draft_preset
                )
                apply_btn = " [ Enter: APLICAR ] "
                if pending_diffs:
                    safe_addstr(
                        stdscr,
                        draft_bar_y,
                        1,
                        apply_btn,
                        colors["ok"] | curses.A_REVERSE,
                    )
                    undo_lbl = "[Esc: Deshacer]"
                    undo_x = 1 + len(apply_btn) + 1
                    safe_addstr(stdscr, draft_bar_y, undo_x, undo_lbl, colors["warn"])
                    pend_x = undo_x + len(undo_lbl) + 2
                    pend_txt = "Pendiente: " + "  ".join(pending_diffs)
                    safe_addstr(stdscr, draft_bar_y, pend_x, pend_txt, colors["warn"])
                else:
                    safe_addstr(stdscr, draft_bar_y, 1, apply_btn, colors["dim"])
                    hint_x = 1 + len(apply_btn) + 1
                    safe_addstr(
                        stdscr,
                        draft_bar_y,
                        hint_x,
                        "Sin cambios (↑↓ Ganancia, ←→ Frecuencia)",
                        colors["dim"],
                    )

                draw_keybar(
                    stdscr,
                    rf_bar_y,
                    " SDR:  ",
                    [
                        ("[↑↓]", "Ganancia"),
                        ("[←→]", "Frec"),
                        ("[F]", "Frec"),
                        ("[G]", "Gan"),
                        ("[P]", "Preset"),
                    ],
                    colors,
                )

                edit_cursor_x: int | None = None
                if edit_field is not None:
                    footer_text = f" {edit_prompt}{''.join(edit_buf)}"
                    safe_addstr(stdscr, ui_bar_y, 0, footer_text, colors["warn"])
                    edit_cursor_x = min(max(0, max_x - 2), len(footer_text))
                elif snap["reconnecting"]:
                    footer_text = (
                        f" {snap['stream_error']}  |  [Enter] Reconectar ya  [Q] Salir"
                    )
                    safe_addstr(stdscr, ui_bar_y, 0, footer_text, colors["warn"])
                elif snap["stream_error"] and snap["stream_ended"]:
                    footer_text = (
                        f" ERROR: {snap['stream_error']}  |  [Enter] Reintentar  [Q] Salir"
                    )
                    safe_addstr(stdscr, ui_bar_y, 0, footer_text, colors["err"])
                elif toast_active:
                    safe_addstr(stdscr, ui_bar_y, 0, f" {toast_msg}", colors["warn"])
                else:
                    draw_keybar(
                        stdscr,
                        ui_bar_y,
                        " Menú: ",
                        [
                            ("[W]", "Vista"),
                            ("[M]", "Integrar"),
                            ("[C]", "Cal OFF"),
                            ("[S]", "Guardar"),
                            ("[?]", "Ayuda"),
                            ("[Q]", "Salir"),
                        ],
                        colors,
                    )

                if edit_cursor_x is not None:
                    try:
                        stdscr.move(ui_bar_y, edit_cursor_x)
                    except curses.error:
                        pass

                stdscr.refresh()
                last_draw_ms = (time.perf_counter() - t_draw_start) * 1000.0
                last_rev = int(snap["revision"])
                last_rpi_rev = cur_rpi_rev
                last_dims = cur_dims
                last_toast_active = toast_active
                force_redraw = False

            ch = stdscr.getch()
            if ch == -1:
                continue

            if edit_field is not None:
                if ch == 27:  # Escape cancels non-blocking edit
                    set_edit_mode(None)
                    toast_msg = "Edición cancelada."
                    toast_until = time.monotonic() + 2.0
                elif ch in (10, 13, curses.KEY_ENTER):
                    raw = "".join(edit_buf).strip()
                    submitted_field = edit_field
                    set_edit_mode(None)
                    try:
                        if submitted_field == "gain":
                            new_gain = parse_gain_input(raw)
                            draft_config["gain_arg"] = new_gain
                            toast_msg = (
                                f"Ganancia lista ({new_gain}) — Enter para APLICAR."
                            )
                        elif submitted_field == "freq":
                            new_freq = parse_freq_mhz_input(raw)
                            draft_config["center_freq_hz"] = new_freq
                            toast_msg = (
                                f"Frec. lista ({new_freq / 1e6:.4f} MHz) — "
                                "Enter para APLICAR."
                            )
                        elif submitted_field == "rate":
                            new_rate = parse_sample_rate_input(raw)
                            draft_config["sample_rate_hz"] = new_rate
                            toast_msg = (
                                f"Tasa lista ({new_rate:,} Hz) — Enter para APLICAR."
                            )
                        elif submitted_field == "ppm":
                            new_ppm = parse_ppm_input(raw)
                            draft_config["ppm"] = new_ppm
                            toast_msg = f"PPM listo ({new_ppm}) — Enter para APLICAR."
                        toast_until = time.monotonic() + 3.5
                    except Exception as exc:
                        toast_msg = f"Valor inválido ({submitted_field}): {exc}"
                        toast_until = time.monotonic() + 4.0
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    if edit_buf:
                        edit_buf.pop()
                        force_redraw = True
                elif 32 <= ch <= 126 and len(edit_buf) < 24:
                    edit_buf.append(chr(ch))
                    force_redraw = True
                continue

            if show_help:
                if ch in (ord("q"), ord("Q")):
                    stop_event.set()
                    break
                elif ch in (ord("?"), 27, 10, 13, curses.KEY_ENTER, ord(" ")):
                    show_help = False
                    help_scroll = 0
                    force_redraw = True
                elif ch in (curses.KEY_DOWN, ord("j"), ord("J")):
                    help_scroll += 1
                    force_redraw = True
                elif ch in (curses.KEY_UP, ord("k"), ord("K")):
                    help_scroll = max(0, help_scroll - 1)
                    force_redraw = True
                elif ch == curses.KEY_NPAGE:
                    help_scroll += 6
                    force_redraw = True
                elif ch == curses.KEY_PPAGE:
                    help_scroll = max(0, help_scroll - 6)
                    force_redraw = True
                continue

            if ch in (ord("q"), ord("Q")):
                stop_event.set()
                break
            elif ch in (10, 13, curses.KEY_ENTER, ord("a"), ord("A")):
                try:
                    apply_draft()
                except Exception as exc:
                    toast_msg = f"Error al aplicar: {exc}"
                    toast_until = time.monotonic() + 4.5
                    force_redraw = True
            elif ch in (27, ord("u"), ord("U")):
                undo_draft()
            elif ch == ord("?"):
                show_help = True
                help_scroll = 0
                force_redraw = True
            elif ch in (ord("w"), ord("W")):
                view_mode = VIEW_MODES[
                    (VIEW_MODES.index(view_mode) + 1) % len(VIEW_MODES)
                ]
                toast_msg = f"Vista -> {VIEW_LABELS[view_mode]}"
                toast_until = time.monotonic() + 2.5
                force_redraw = True
            elif ch in (ord("h"), ord("H")):
                show_rpi_bar = not show_rpi_bar
                toast_msg = (
                    f"Barra RPi {'visible' if show_rpi_bar else 'oculta'}."
                )
                toast_until = time.monotonic() + 2.5
                force_redraw = True
            elif ch in (ord("m"), ord("M")):
                new_mode = state.toggle_mode()
                modo_lbl = "INTEGRAR" if new_mode == "INTEGRATE" else "EN VIVO"
                toast_msg = f"Modo -> {modo_lbl}"
                toast_until = time.monotonic() + 3.0
                force_redraw = True
            elif ch in (ord("r"), ord("R")):
                state.reset_integration()
                started_iso = utc_now_iso()
                smooth_y_min = None
                smooth_y_max = None
                toast_msg = "Acumuladores y cascada reiniciados."
                toast_until = time.monotonic() + 3.0
                force_redraw = True
            elif ch in (ord("c"), ord("C")):
                snap_cal = state.snapshot_for_ui(max_wf_rows=0)
                act_sum = snap_cal["active_psd_sum"]
                act_f = int(snap_cal["active_frames"])
                if act_sum is not None and act_f > 0:
                    off_lin, _ = finalize_psd(act_sum, act_f)
                else:
                    off_lin = None
                if off_lin is None:
                    toast_msg = "Esperando datos antes de capturar referencia OFF."
                else:
                    cal_off_psd = off_lin
                    cal_label = f"{center_freq_hz / 1e6:.2f}MHz"
                    cal_active = True
                    state.reset_integration()
                    started_iso = utc_now_iso()
                    smooth_y_min = None
                    smooth_y_max = None
                    if str(active_config["gain_arg"]).lower() == "auto":
                        toast_msg = "Ref. OFF capturada (¡OJO: ganancia en 'auto', usá ganancia fija!)"
                    else:
                        toast_msg = f"Ref. OFF capturada ({cal_label}) — ON/OFF calibrado activo"
                toast_until = time.monotonic() + 4.5
                force_redraw = True
            elif ch in (ord("b"), ord("B")):
                if cal_off_psd is None:
                    toast_msg = "Sin referencia OFF: presioná [C] sobre cielo frío primero."
                else:
                    cal_active = not cal_active
                    smooth_y_min = None
                    smooth_y_max = None
                    toast_msg = (
                        "Calibración ON/OFF ACTIVADA."
                        if cal_active
                        else "Mostrando espectro crudo (ref. OFF guardada)."
                    )
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch in (ord("d"), ord("D")):
                dc_on = state.toggle_dc()
                toast_msg = (
                    f"Filtro DC {'ACTIVADO' if dc_on else 'DESACTIVADO'}."
                )
                toast_until = time.monotonic() + 3.0
                force_redraw = True
            elif ch == ord(" "):
                paused = state.toggle_pause()
                toast_msg = (
                    "Vista en PAUSA (lectura USB activa)." if paused else "Reanudado."
                )
                toast_until = time.monotonic() + 3.0
                force_redraw = True
            elif ch in (ord("s"), ord("S")):
                try:
                    saved_dir = save_snapshot(
                        state=state,
                        config=active_config,
                        preset=active_preset,
                        args=args,
                        started_iso=started_iso,
                        cal_off_psd=cal_off_psd,
                        cal_enabled=cal_active,
                    )
                    cal_saved_note = (
                        " (+ calibrated_spectrum.csv)"
                        if (cal_active and cal_off_psd is not None)
                        else ""
                    )
                    toast_msg = f"Captura guardada{cal_saved_note} -> {saved_dir}"
                except Exception as exc:
                    toast_msg = f"Error al guardar: {exc}"
                toast_until = time.monotonic() + 4.5
                force_redraw = True
            elif ch in (curses.KEY_UP, ord("+"), ord("=")):
                new_gain = step_gain_value(str(draft_config["gain_arg"]), +5.0)
                draft_config["gain_arg"] = new_gain
                toast_msg = f"Ganancia lista ({new_gain} dB) — Enter para APLICAR."
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch in (curses.KEY_DOWN, ord("-"), ord("_")):
                new_gain = step_gain_value(str(draft_config["gain_arg"]), -5.0)
                draft_config["gain_arg"] = new_gain
                toast_msg = f"Ganancia lista ({new_gain} dB) — Enter para APLICAR."
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch == curses.KEY_LEFT:
                step_hz = max(100_000, int(draft_config["sample_rate_hz"]) // 2)
                new_freq = max(100_000, int(draft_config["center_freq_hz"]) - step_hz)
                draft_config["center_freq_hz"] = new_freq
                toast_msg = (
                    f"Frec. lista ({new_freq / 1e6:.4f} MHz) — Enter para APLICAR."
                )
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch == curses.KEY_RIGHT:
                step_hz = max(100_000, int(draft_config["sample_rate_hz"]) // 2)
                new_freq = min(
                    2_500_000_000, int(draft_config["center_freq_hz"]) + step_hz
                )
                draft_config["center_freq_hz"] = new_freq
                toast_msg = (
                    f"Frec. lista ({new_freq / 1e6:.4f} MHz) — Enter para APLICAR."
                )
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch in (ord("f"), ord("F")):
                draft_fc_mhz = int(draft_config["center_freq_hz"]) / 1e6
                set_edit_mode(
                    "freq",
                    f"Nueva frec. MHz (actual {draft_fc_mhz:.4f}, Esc=cancelar): ",
                )
            elif ch in (ord("g"), ord("G")):
                set_edit_mode(
                    "gain", "Nueva ganancia dB o 'auto' (Esc=cancelar): "
                )
            elif ch in (ord("t"), ord("T")):
                draft_rate = int(draft_config["sample_rate_hz"])
                set_edit_mode(
                    "rate",
                    f"Nueva tasa Hz o ej. 2.048M (actual {draft_rate}, Esc=cancelar): ",
                )
            elif ch in (ord("k"), ord("K")):
                set_edit_mode(
                    "ppm",
                    f"Corrección PPM -500..500 (actual {draft_config['ppm']}, Esc=cancelar): ",
                )
            elif ch in (ord("x"), ord("X")):
                draft_fft = int(draft_config["fft_size"])
                if draft_fft in FFT_SIZE_CHOICES:
                    next_fft = FFT_SIZE_CHOICES[
                        (FFT_SIZE_CHOICES.index(draft_fft) + 1) % len(FFT_SIZE_CHOICES)
                    ]
                else:
                    next_fft = FFT_SIZE_CHOICES[0]
                draft_config["fft_size"] = next_fft
                toast_msg = f"FFT listo ({next_fft}) — Enter para APLICAR."
                toast_until = time.monotonic() + 3.5
                force_redraw = True
            elif ch in (ord("p"), ord("P")):
                preset_names = sorted(PRESETS)
                if draft_preset is not None and draft_preset.name in preset_names:
                    next_name = preset_names[
                        (preset_names.index(draft_preset.name) + 1) % len(preset_names)
                    ]
                else:
                    next_name = preset_names[0]
                next_p = PRESETS[next_name]
                next_gain = "auto" if next_p.gain_db is None else f"{next_p.gain_db:.1f}"
                next_bias = bool(draft_config["bias_tee"])
                bias_note = ""
                if next_bias and not next_p.allow_internal_bias_tee:
                    next_bias = False
                    bias_note = " (Bias-Tee OFF por seguridad)"
                draft_preset = next_p
                draft_config = {
                    **draft_config,
                    "center_freq_hz": next_p.center_freq_hz,
                    "sample_rate_hz": next_p.sample_rate_hz,
                    "fft_size": next_p.fft_size,
                    "gain_arg": next_gain,
                    "bias_tee": next_bias,
                }
                toast_msg = (
                    f"Preselección: {next_p.name}{bias_note} — Enter para APLICAR."
                )
                toast_until = time.monotonic() + 3.5
                force_redraw = True
    finally:
        try:
            curses.curs_set(0)
        except curses.error:
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the live console SDR monitor."""
    default_out = Path(os.environ.get("RAL_DATA_DIR", "captures"))
    parser = argparse.ArgumentParser(
        prog="python3 -m sdr_capture.monitor",
        description="Live console spectrum & RF health monitor for RTL-SDR Blog V4.",
    )
    parser.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default=None,
        help="Station hardware preset.",
    )
    parser.add_argument(
        "--list-presets",
        action="store_true",
        help="List all configured hardware presets and exit.",
    )
    parser.add_argument("--freq-mhz", type=float, default=None, help="Center frequency in MHz.")
    parser.add_argument("--sample-rate", type=int, default=None, help="Sample rate in Hz.")
    parser.add_argument("--fft-size", type=int, default=None, help="FFT size (power of 2 >= 64).")
    parser.add_argument(
        "--window",
        choices=SUPPORTED_WINDOWS,
        default="hann",
        help="Analysis window (default: hann).",
    )
    parser.add_argument("--gain", type=str, default=None, help="Tuner gain in dB or 'auto'.")
    parser.add_argument("--ppm", type=int, default=0, help="Oscillator PPM correction.")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index.")
    parser.add_argument(
        "--batch-frames",
        type=int,
        default=64,
        help="FFT frames per read batch (default: 64).",
    )
    parser.add_argument(
        "--ema-alpha",
        type=float,
        default=0.25,
        help="Exponential moving average factor in (0, 1] for LIVE mode (default: 0.25).",
    )
    parser.add_argument(
        "--bias-tee",
        action="store_true",
        help="Enable RTL-SDR Blog V4 internal ~4.5 V software bias-tee (-T).",
    )
    parser.add_argument(
        "--force-bias-tee",
        action="store_true",
        help="Override safety block when combining --bias-tee with external-bias-tee presets.",
    )
    parser.add_argument(
        "--no-remove-dc",
        action="store_true",
        help="Disable per-frame complex DC offset subtraction.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_out,
        help="Base directory for snapshots saved with [s] (default: $RAL_DATA_DIR or ./captures).",
    )
    parser.add_argument(
        "--require-mount",
        action="store_true",
        help="Require --output-dir to live on a mounted external filesystem.",
    )
    parser.add_argument("--label", type=str, default=None, help="Optional snapshot label.")
    parser.add_argument("--antenna", type=str, default=None, help="Antenna metadata note.")
    parser.add_argument("--lna", type=str, default=None, help="LNA/LNB metadata note.")
    parser.add_argument("--notes", type=str, default=None, help="Observation notes.")
    parser.add_argument(
        "--rpi-health",
        action="store_true",
        help="Start with the expanded Raspberry Pi undervoltage/thermal bar shown.",
    )
    parser.add_argument(
        "--baseline-dir",
        type=Path,
        default=None,
        help="Optional OFF-source observation directory containing observation.npz to pre-load bandpass calibration.",
    )
    parser.add_argument(
        "--no-reconnect",
        action="store_true",
        help="Disable automatic rtl_sdr reconnection after USB disconnects.",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Run with synthesized radiometer I/Q data without RTL-SDR hardware.",
    )
    return parser.parse_args(argv)


def resolve_monitor_config(
    args: argparse.Namespace,
) -> tuple[dict[str, object], CapturePreset | None]:
    """Validate and merge CLI options with optional preset defaults."""
    preset: CapturePreset | None = get_preset(args.preset) if args.preset else None

    if args.freq_mhz is not None:
        center_freq_hz = int(round(args.freq_mhz * 1e6))
    elif preset is not None:
        center_freq_hz = preset.center_freq_hz
    else:
        center_freq_hz = HI_REST_FREQ_HZ

    sample_rate_hz = (
        args.sample_rate
        if args.sample_rate is not None
        else (preset.sample_rate_hz if preset is not None else 2_048_000)
    )
    fft_size = (
        args.fft_size
        if args.fft_size is not None
        else (preset.fft_size if preset is not None else 2048)
    )
    if args.gain is not None:
        gain_arg = args.gain.strip()
    elif preset is not None:
        gain_arg = "auto" if preset.gain_db is None else f"{preset.gain_db:.1f}"
    else:
        gain_arg = "30.0"

    if gain_arg.lower() != "auto":
        try:
            float(gain_arg)
        except ValueError as exc:
            raise ValueError(f"Invalid --gain '{gain_arg}'; use a number or 'auto'.") from exc

    if center_freq_hz <= 0:
        raise ValueError(f"Center frequency must be positive, got {center_freq_hz} Hz.")
    if sample_rate_hz <= 0:
        raise ValueError(f"Sample rate must be positive, got {sample_rate_hz} Hz.")
    if fft_size < 64 or (fft_size & (fft_size - 1)) != 0:
        raise ValueError(f"--fft-size must be a power of 2 >= 64, got {fft_size}.")
    if args.batch_frames < 1:
        raise ValueError(f"--batch-frames must be >= 1, got {args.batch_frames}.")
    if not (0.0 < args.ema_alpha <= 1.0):
        raise ValueError(f"--ema-alpha must be in (0, 1], got {args.ema_alpha}.")

    if (
        preset is not None
        and not preset.allow_internal_bias_tee
        and args.bias_tee
        and not args.force_bias_tee
    ):
        reason = (
            preset.bias_tee_block_reason
            or "Internal bias-tee is disabled for this preset"
        )
        raise ValueError(
            f"Safety block for preset '{preset.name}': {reason} "
            f"({preset.hardware_chain}). Pass --force-bias-tee only if you are sure."
        )

    config = {
        "center_freq_hz": center_freq_hz,
        "sample_rate_hz": sample_rate_hz,
        "fft_size": fft_size,
        "window": args.window,
        "gain_arg": gain_arg,
        "ppm": args.ppm,
        "device": args.device,
        "batch_frames": args.batch_frames,
        "ema_alpha": float(args.ema_alpha),
        "bias_tee": bool(args.bias_tee),
        "remove_dc": not bool(args.no_remove_dc),
        "auto_reconnect": not bool(args.no_reconnect),
        "simulate": bool(args.simulate),
    }
    return config, preset


def main(argv: list[str] | None = None) -> int:
    """Launch the live console SDR spectrum and health monitor."""
    args = parse_args(argv)
    if args.list_presets:
        print_presets()
        return 0

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "Error: live monitor requires an interactive terminal (TTY).",
            file=sys.stderr,
        )
        return 1

    try:
        config, preset = resolve_monitor_config(args)
    except (KeyError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if not config["simulate"] and shutil.which("rtl_sdr") is None:
        print(
            "Error: 'rtl_sdr' was not found in PATH. Install RTL-SDR Blog V4 drivers "
            "or run with --simulate.",
            file=sys.stderr,
        )
        return 1

    if args.require_mount:
        try:
            validate_storage(args.output_dir, estimated_bytes=2_000_000, require_mount=True)
        except RuntimeError as exc:
            print(f"Storage error: {exc}", file=sys.stderr)
            return 1

    baseline_psd: np.ndarray | None = None
    baseline_label: str | None = None
    if args.baseline_dir is not None:
        try:
            baseline_psd, baseline_label = load_baseline_psd(
                args.baseline_dir, expected_fft_size=int(config["fft_size"])
            )
        except (OSError, KeyError, ValueError) as exc:
            print(f"Baseline error: {exc}", file=sys.stderr)
            return 2

    state = MonitorState(
        fft_size=int(config["fft_size"]),
        ema_alpha=float(config["ema_alpha"]),
        remove_dc=bool(config["remove_dc"]),
    )
    controller = StreamController(state=state)
    rpi_health = RPiHealthMonitor()
    stop_event = threading.Event()
    started_iso = utc_now_iso()

    try:
        os.environ.setdefault("ESCDELAY", "25")
        rpi_health.start()
        controller.start(config)
        curses.wrapper(
            run_curses_ui,
            state,
            controller,
            rpi_health,
            stop_event,
            config,
            preset,
            args,
            started_iso,
            baseline_psd,
            baseline_label,
        )
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        controller.stop()
        rpi_health.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
