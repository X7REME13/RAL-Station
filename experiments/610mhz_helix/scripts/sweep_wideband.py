#!/usr/bin/env python3
"""Continuous wideband frequency-hopping sweep with live curses console plot.

Works around the RTL-SDR's ~2.4 MHz instantaneous bandwidth limit by stepping
across an arbitrary span (e.g., 595-625 MHz), cropping rolled-off filter edges
on each hop, and stitching the flat centers into one continuous wideband spectrum
and waterfall in real time.
"""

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

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sdr_capture.capture import build_rtl_sdr_command, read_exact, utc_now_iso
from sdr_capture.dsp import (
    compute_batch_psd,
    cu8_to_complex,
    frequency_axis_hz,
    generate_synthetic_cu8,
    make_window,
)
from sdr_capture.monitor import (
    RPiHealthMonitor,
    downsample_linear_psd,
    downsample_linear_psd_2d,
    draw_keybar,
    draw_waterfall_row,
    init_colors,
    render_spectrum_rows,
    safe_addstr,
    step_gain_value,
)

RA_610_START_MHZ = 608.0
RA_610_END_MHZ = 614.0
TRACE_MODES = ("LIVE", "MAX_HOLD", "AVG")
TRACE_LABELS = {"LIVE": "EN VIVO", "MAX_HOLD": "PICO MÁX", "AVG": "PROMEDIO"}
VIEW_MODES = ("SPLIT", "SPECTRUM", "WATERFALL")
VIEW_LABELS = {"SPLIT": "Mixta", "SPECTRUM": "Espectro", "WATERFALL": "Cascada"}


def _build_freq_ruler(f_start_mhz: float, f_end_mhz: float, width: int) -> str:
    """Build evenly spaced MHz tick labels aligned across the plot width."""
    if width < 10 or f_end_mhz <= f_start_mhz:
        return " " * max(0, width)

    span = f_end_mhz - f_start_mhz
    target_ticks = max(3, min(8, width // 11))
    raw_step = span / float(target_ticks)
    step = 1.0
    for cand in (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0):
        step = cand
        if cand >= raw_step:
            break

    chars = [" "] * width
    first_tick = math.ceil(f_start_mhz / step) * step
    last_placed_end = -2
    tick = first_tick
    while tick <= f_end_mhz + 1e-6:
        col = int(round((tick - f_start_mhz) / span * float(width - 1)))
        lbl = f"{tick:.1f}" if step < 1.0 or (abs(tick - round(tick)) > 0.05) else f"{tick:.0f}"
        pos = max(0, min(width - len(lbl), col - len(lbl) // 2))
        if pos >= last_placed_end + 2:
            for i, ch in enumerate(lbl):
                chars[pos + i] = ch
            last_placed_end = pos + len(lbl)
        tick += step

    return "".join(chars)


def build_sweep_plan(
    start_mhz: float,
    end_mhz: float,
    sample_rate_hz: int,
    fft_size: int,
    trim_frac: float,
) -> tuple[list[int], int, int, np.ndarray]:
    """Compute hop center frequencies, edge trim indices, and stitched MHz axis."""
    if not (0.0 <= trim_frac < 0.45):
        raise ValueError(f"--trim-frac must be in [0.0, 0.45), got {trim_frac}.")
    if end_mhz <= start_mhz:
        raise ValueError("--end-mhz must be greater than --start-mhz.")

    trim_bins = int(round(fft_size * trim_frac))
    keep_start = trim_bins
    keep_end = fft_size - trim_bins
    keep_count = keep_end - keep_start
    if keep_count < 8:
        raise ValueError("Too few usable FFT bins left after edge trimming.")

    bin_hz = float(sample_rate_hz) / float(fft_size)
    usable_bw_hz = keep_count * bin_hz
    span_hz = (end_mhz - start_mhz) * 1e6
    n_hops = max(1, math.ceil(span_hz / usable_bw_hz))

    start_hz = start_mhz * 1e6
    centers_hz: list[int] = []
    freq_segments: list[np.ndarray] = []
    for k in range(n_hops):
        center_hz = int(round(start_hz + (k + 0.5) * usable_bw_hz))
        centers_hz.append(center_hz)
        hop_freqs = frequency_axis_hz(center_hz, sample_rate_hz, fft_size)
        freq_segments.append(hop_freqs[keep_start:keep_end] / 1e6)

    stitched_freqs_mhz = np.concatenate(freq_segments)
    return centers_hz, keep_start, keep_end, stitched_freqs_mhz


def _capture_hop_psd(
    center_freq_hz: int,
    sample_rate_hz: int,
    fft_size: int,
    window: np.ndarray,
    dwell_s: float,
    gain_arg: str,
    ppm: int,
    device: int,
    simulate: bool,
    rng: np.random.Generator,
    stop_event: threading.Event,
) -> tuple[np.ndarray | None, float]:
    """Capture one hop for dwell_s seconds and return (fftshifted_linear_psd, clip_fraction)."""
    target_frames = max(4, int(round((dwell_s * sample_rate_hz) / fft_size)))
    batch_frames = min(32, target_frames)
    batch_samples = batch_frames * fft_size
    batch_bytes = batch_samples * 2

    psd_sum = np.zeros(fft_size, dtype=np.float64)
    total_frames = 0
    clipped_total = 0
    u8_total = 0
    proc: subprocess.Popen[bytes] | None = None

    try:
        if not simulate:
            cmd = build_rtl_sdr_command(
                device=device,
                center_freq_hz=center_freq_hz,
                sample_rate_hz=sample_rate_hz,
                gain_arg=gain_arg,
                ppm=ppm,
                bias_tee=False,
            )
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=batch_bytes,
            )
            if proc.stdout is None:
                return None, 0.0

        while total_frames < target_frames and not stop_event.is_set():
            if simulate:
                raw_bytes = generate_synthetic_cu8(
                    num_samples=batch_samples,
                    sample_rate_hz=sample_rate_hz,
                    center_freq_hz=center_freq_hz,
                    rng=rng,
                    fft_size=fft_size,
                    include_signal=False,
                )
                time.sleep(0.02)
            else:
                assert proc is not None and proc.stdout is not None
                raw_bytes = read_exact(proc.stdout, batch_bytes)
                if not raw_bytes:
                    break

            samples, clipped, total_u8 = cu8_to_complex(raw_bytes)
            clipped_total += clipped
            u8_total += total_u8
            n_comp = samples.size // fft_size
            if n_comp < 1:
                continue
            batch_psd_sum, _pwr, actual = compute_batch_psd(
                samples[: n_comp * fft_size],
                fft_size=fft_size,
                sample_rate_hz=sample_rate_hz,
                window=window,
                remove_dc=True,
            )
            psd_sum += batch_psd_sum
            total_frames += actual
    finally:
        if proc is not None:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        if not simulate:
            time.sleep(0.05)

    if total_frames < 1:
        return None, 0.0

    psd_linear = np.fft.fftshift(psd_sum / float(total_frames))

    # Add two deterministic test carriers in simulate mode so the sweep plot shows structure.
    if simulate:
        hop_mhz = frequency_axis_hz(center_freq_hz, sample_rate_hz, fft_size) / 1e6
        for carrier_mhz, strength, sigma_mhz in (
            (603.5, 6.0, 0.12),
            (611.2, 2.5, 0.08),
            (618.4, 8.0, 0.15),
        ):
            bump = strength * np.exp(-0.5 * ((hop_mhz - carrier_mhz) / sigma_mhz) ** 2)
            psd_linear *= 1.0 + bump

    clip_frac = float(clipped_total) / float(u8_total) if u8_total > 0 else 0.0
    return psd_linear, clip_frac


class SweepState:
    """Thread-safe shared state for continuous wideband sweep acquisition and UI."""

    def __init__(self, freqs_mhz: np.ndarray, gain_arg: str) -> None:
        self.lock = threading.Lock()
        self.freqs_mhz = freqs_mhz
        n_bins = freqs_mhz.size
        self.gain_arg = gain_arg

        self.live_linear = np.full(n_bins, np.nan, dtype=np.float64)
        self.avg_sum = np.zeros(n_bins, dtype=np.float64)
        self.avg_counts = np.zeros(n_bins, dtype=np.int64)
        self.max_linear = np.zeros(n_bins, dtype=np.float64)
        self.waterfall: deque[np.ndarray] = deque(maxlen=64)

        self.sweep_count = 0
        self.hop_idx = 0
        self.hop_total = 1
        self.hop_freq_mhz = float(freqs_mhz[0])
        self.last_clip_pct = 0.0
        self.last_error = ""
        self.consecutive_fails = 0
        self.has_any_data = False
        self.sweep_duration_s = 0.0
        self.revision = 0

    def set_gain(self, new_gain: str) -> None:
        with self.lock:
            self.gain_arg = new_gain
            self.revision += 1

    def get_gain(self) -> str:
        with self.lock:
            return self.gain_arg

    def reset_stats(self) -> None:
        with self.lock:
            self.avg_sum.fill(0.0)
            self.avg_counts.fill(0)
            self.max_linear.fill(0.0)
            self.waterfall.clear()
            self.sweep_count = 0
            self.revision += 1

    def update_hop(
        self,
        hop_idx: int,
        hop_total: int,
        hop_freq_mhz: float,
        start_bin: int,
        segment: np.ndarray | None,
        clip_frac: float,
    ) -> None:
        with self.lock:
            self.hop_idx = hop_idx
            self.hop_total = hop_total
            self.hop_freq_mhz = hop_freq_mhz
            if segment is None:
                self.consecutive_fails += 1
                self.last_error = f"Hop {hop_freq_mhz:.2f} MHz sin datos (reintentando)"
                self.revision += 1
                return
            end_bin = start_bin + segment.size
            self.live_linear[start_bin:end_bin] = segment
            self.avg_sum[start_bin:end_bin] += segment
            self.avg_counts[start_bin:end_bin] += 1
            self.max_linear[start_bin:end_bin] = np.maximum(
                self.max_linear[start_bin:end_bin], segment
            )
            self.last_clip_pct = clip_frac * 100.0
            self.consecutive_fails = 0
            self.has_any_data = True
            self.last_error = ""
            self.revision += 1

    def finish_sweep(self, elapsed_s: float) -> None:
        with self.lock:
            self.sweep_count += 1
            self.sweep_duration_s = elapsed_s
            row = np.where(
                np.isfinite(self.live_linear), self.live_linear, 0.0
            ).astype(np.float32)
            self.waterfall.append(row)
            self.revision += 1

    def get_revision(self) -> int:
        with self.lock:
            return self.revision

    def snapshot(self, max_wf_rows: int = 0) -> dict[str, object]:
        with self.lock:
            avg_linear = np.where(
                self.avg_counts > 0,
                self.avg_sum / np.maximum(self.avg_counts, 1),
                np.nan,
            )
            if max_wf_rows > 0 and self.waterfall:
                wf_mat = np.vstack(list(self.waterfall)[-max_wf_rows:])
            else:
                wf_mat = np.empty((0, self.freqs_mhz.size), dtype=np.float32)
            return {
                "gain_arg": self.gain_arg,
                "live_linear": self.live_linear.copy(),
                "avg_linear": avg_linear,
                "max_linear": np.where(self.max_linear > 0, self.max_linear, np.nan),
                "waterfall": wf_mat,
                "sweep_count": self.sweep_count,
                "hop_idx": self.hop_idx,
                "hop_total": self.hop_total,
                "hop_freq_mhz": self.hop_freq_mhz,
                "last_clip_pct": self.last_clip_pct,
                "last_error": self.last_error,
                "consecutive_fails": self.consecutive_fails,
                "has_any_data": self.has_any_data,
                "sweep_duration_s": self.sweep_duration_s,
                "revision": self.revision,
            }


def save_sweep_snapshot(
    state: SweepState, output_dir: Path, start_mhz: float, end_mhz: float, simulate: bool
) -> tuple[Path, Path | None]:
    """Save stitched CSV, NPZ, and optional PNG plot of the wideband sweep."""
    snap = state.snapshot(max_wf_rows=64)
    freqs_mhz = state.freqs_mhz
    live_lin = np.asarray(snap["live_linear"], dtype=np.float64)
    avg_lin = np.asarray(snap["avg_linear"], dtype=np.float64)
    max_lin = np.asarray(snap["max_linear"], dtype=np.float64)
    wf_mat = np.asarray(snap["waterfall"], dtype=np.float64)

    use_avg = np.any(np.isfinite(avg_lin))
    chosen_lin = np.where(np.isfinite(avg_lin), avg_lin, live_lin) if use_avg else live_lin
    valid_lin = np.where(np.isfinite(chosen_lin) & (chosen_lin > 0), chosen_lin, np.nan)
    avg_db = 10.0 * np.log10(np.maximum(valid_lin, 1e-30))
    max_db = 10.0 * np.log10(np.maximum(np.where(np.isfinite(max_lin), max_lin, np.nan), 1e-30))

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tag = f"sweep_{start_mhz:.0f}_{end_mhz:.0f}MHz{'_sim' if simulate else ''}"
    run_dir = output_dir / f"{stamp}_{tag}"
    run_dir.mkdir(parents=True, exist_ok=True)

    csv_path = run_dir / "wideband_sweep.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["freq_mhz", "avg_psd_linear", "avg_psd_db", "max_hold_db"])
        for f_mhz, p_lin, p_db, m_db in zip(freqs_mhz, valid_lin, avg_db, max_db):
            writer.writerow(
                [f"{f_mhz:.6f}", f"{p_lin:.10e}", f"{p_db:.4f}", f"{m_db:.4f}"]
            )

    np.savez(
        run_dir / "wideband_sweep.npz",
        freqs_mhz=freqs_mhz,
        live_linear=live_lin,
        avg_linear=avg_lin,
        max_linear=max_lin,
        waterfall_linear=wf_mat,
        saved_utc=np.asarray(utc_now_iso()),
    )

    png_path: Path | None = None
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        has_wf = wf_mat.ndim == 2 and wf_mat.shape[0] >= 2
        fig, axes = plt.subplots(
            2 if has_wf else 1,
            1,
            figsize=(11, 7.0 if has_wf else 4.2),
            constrained_layout=True,
        )
        ax_spec = axes[0] if has_wf else axes
        ax_spec.plot(freqs_mhz, avg_db, linewidth=1.0, label="Average", color="#1f77b4")
        if np.any(np.isfinite(max_db)):
            ax_spec.plot(
                freqs_mhz, max_db, linewidth=0.8, alpha=0.65, label="Max-Hold", color="#ff7f0e"
            )
        if freqs_mhz[0] <= RA_610_END_MHZ and freqs_mhz[-1] >= RA_610_START_MHZ:
            ax_spec.axvspan(
                RA_610_START_MHZ,
                RA_610_END_MHZ,
                color="#2ca02c",
                alpha=0.14,
                label="RA 608-614 MHz",
            )
        ax_spec.set_xlabel("Frequency [MHz]")
        ax_spec.set_ylabel("Relative PSD [dB]")
        ax_spec.set_title(
            f"RAL-Station Wideband Sweep {freqs_mhz[0]:.2f}-{freqs_mhz[-1]:.2f} MHz "
            f"(sweeps={snap['sweep_count']}, gain={snap['gain_arg']} dB)"
        )
        ax_spec.grid(True, alpha=0.3)
        ax_spec.legend(loc="upper right", fontsize=8.5)

        if has_wf:
            ax_wf = axes[1]
            wf_db = 10.0 * np.log10(np.maximum(wf_mat, 1e-30))
            im = ax_wf.imshow(
                wf_db,
                aspect="auto",
                origin="lower",
                extent=(float(freqs_mhz[0]), float(freqs_mhz[-1]), 0.0, float(wf_mat.shape[0])),
                cmap="viridis",
            )
            ax_wf.set_xlabel("Frequency [MHz]")
            ax_wf.set_ylabel("Sweep #")
            ax_wf.set_title("Wideband Waterfall")
            fig.colorbar(im, ax=ax_wf, label="PSD [dB]")

        png_path = run_dir / "wideband_sweep.png"
        fig.savefig(png_path, dpi=150)
        plt.close(fig)
    except ImportError:
        png_path = None

    return run_dir, png_path


def sweep_worker(
    state: SweepState,
    centers_hz: list[int],
    keep_start: int,
    keep_end: int,
    args: argparse.Namespace,
    stop_event: threading.Event,
) -> None:
    """Continuously step across all hop frequencies and stitch each sweep into state."""
    keep_count = keep_end - keep_start
    window = make_window("hann", args.fft_size)
    rng = np.random.default_rng()
    sweeps_done = 0

    while not stop_event.is_set():
        t_start = time.monotonic()
        for hop_idx, fc_hz in enumerate(centers_hz):
            if stop_event.is_set():
                break
            psd_lin, clip_frac = _capture_hop_psd(
                center_freq_hz=fc_hz,
                sample_rate_hz=args.sample_rate,
                fft_size=args.fft_size,
                window=window,
                dwell_s=args.dwell_s,
                gain_arg=state.get_gain(),
                ppm=args.ppm,
                device=args.device,
                simulate=args.simulate,
                rng=rng,
                stop_event=stop_event,
            )
            segment = psd_lin[keep_start:keep_end] if psd_lin is not None else None
            state.update_hop(
                hop_idx=hop_idx + 1,
                hop_total=len(centers_hz),
                hop_freq_mhz=fc_hz / 1e6,
                start_bin=hop_idx * keep_count,
                segment=segment,
                clip_frac=clip_frac,
            )

        if stop_event.is_set():
            break

        state.finish_sweep(time.monotonic() - t_start)
        sweeps_done += 1
        if args.sweeps > 0 and sweeps_done >= args.sweeps:
            stop_event.set()
            break


def run_curses_sweep(
    stdscr: curses.window,
    state: SweepState,
    rpi_health: RPiHealthMonitor,
    args: argparse.Namespace,
    stop_event: threading.Event,
) -> None:
    """Interactive curses display for the continuous stitched wideband sweep."""
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    stdscr.timeout(80)
    colors, wf_attrs = init_colors()

    freqs_mhz = state.freqs_mhz
    trace_mode = "LIVE"
    view_mode = "SPLIT"
    smooth_min: float | None = None
    smooth_max: float | None = None
    toast_msg = ""
    toast_until = 0.0
    last_rev = -1
    last_rpi_rev = -1
    last_dims = (0, 0)
    force_redraw = True

    while not stop_event.is_set():
        now = time.monotonic()
        cur_dims = stdscr.getmaxyx()
        max_y, max_x = cur_dims
        if max_y < 14 or max_x < 55:
            stdscr.erase()
            safe_addstr(
                stdscr, 0, 0, f"Ventana muy chica ({max_x}x{max_y}). [Q] para salir.", colors["warn"]
            )
            stdscr.refresh()
            if stdscr.getch() in (ord("q"), ord("Q")):
                stop_event.set()
                break
            continue

        cur_rev = state.get_revision()
        cur_rpi_rev = rpi_health.get_revision()
        toast_active = bool(toast_msg) and now < toast_until
        if toast_msg and not toast_active:
            toast_msg = ""

        if force_redraw or cur_rev != last_rev or cur_rpi_rev != last_rpi_rev or cur_dims != last_dims:
            top_rows = 4
            avail_rows = max(4, max_y - (top_rows + 3))
            if view_mode == "SPECTRUM" or avail_rows < 9:
                spec_h, wf_h = avail_rows, 0
            elif view_mode == "WATERFALL":
                spec_h, wf_h = 0, avail_rows
            else:
                wf_h = max(4, (avail_rows - 1) * 45 // 100)
                spec_h = (avail_rows - 1) - wf_h

            snap = state.snapshot(max_wf_rows=wf_h)
            rpi_snap = rpi_health.snapshot()
            stdscr.erase()

            src = "SIM" if args.simulate else "EN VIVO"
            header = (
                f" RAL-Station Barrido ({src})  |  {freqs_mhz[0]:.1f}-{freqs_mhz[-1]:.1f} MHz  |  "
                f"Hop [{snap['hop_idx']}/{snap['hop_total']}] {snap['hop_freq_mhz']:.2f} MHz  |  "
                f"Gan: {snap['gain_arg']} dB"
            )
            safe_addstr(stdscr, 0, 0, header.ljust(max_x - 1), colors["header"])

            clip_pct = float(snap["last_clip_pct"])
            adc_tag = "SAT!" if clip_pct > 0.1 else ("ALTO" if clip_pct > 0.01 else "OK")
            adc_attr = colors["err"] if clip_pct > 0.1 else (colors["warn"] if clip_pct > 0.01 else colors["ok"])
            rpi_part = f" | RPi: {rpi_snap['badge']}" if rpi_snap["available"] else ""
            row1 = (
                f" Pasada #{snap['sweep_count']} ({snap['sweep_duration_s']:.1f}s) | "
                f"Traza: {TRACE_LABELS[trace_mode]:<8} | Vista: {VIEW_LABELS[view_mode]:<8} | "
                f"ADC: {adc_tag} ({clip_pct:.1f}%){rpi_part}"
            )
            safe_addstr(stdscr, 1, 0, row1, adc_attr if clip_pct > 0.01 else 0)
            fails = int(snap["consecutive_fails"])
            if fails > 0:
                sdr_badge = " | SDR: DESCONECTADO!"
                sdr_attr = colors["err"] | curses.A_REVERSE
            elif not snap["has_any_data"]:
                sdr_badge = " | SDR: CONECTANDO..."
                sdr_attr = colors["warn"]
            else:
                sdr_badge = " | SDR: OK"
                sdr_attr = colors["ok"]
            safe_addstr(stdscr, 1, len(row1), sdr_badge, sdr_attr)

            trace_arr = np.asarray(
                snap["max_linear"]
                if trace_mode == "MAX_HOLD"
                else (snap["avg_linear"] if trace_mode == "AVG" else snap["live_linear"]),
                dtype=np.float64,
            )
            finite_mask = np.isfinite(trace_arr) & (trace_arr > 0)
            if np.any(finite_mask):
                valid_db = 10.0 * np.log10(trace_arr[finite_mask])
                valid_mhz = freqs_mhz[finite_mask]
                peak_i = int(np.argmax(valid_db))
                row2 = (
                    f" Pico: {float(valid_db[peak_i]):6.1f} dB ({float(valid_mhz[peak_i]):.2f} MHz) | "
                    f"Piso: {float(np.median(valid_db)):6.1f} dB"
                )
                row2_attr = colors["err"] if fails > 0 else colors["accent"]
            elif fails > 0:
                row2 = f" SDR DESCONECTADO — Sin señal USB (fallos consecutivos: {fails}). Verificá el cable/puerto."
                row2_attr = colors["err"]
            else:
                row2 = " Iniciando primer barrido..."
                row2_attr = colors["warn"]
            if snap["last_error"] and np.any(finite_mask):
                row2 += f" | {snap['last_error']}"
            safe_addstr(stdscr, 2, 0, row2, row2_attr)
            safe_addstr(stdscr, 3, 0, "-" * (max_x - 1), colors["dim"])

            y_axis_w = 9
            plot_w = max(10, max_x - y_axis_w - 1)
            ra_col: int | None = None
            if freqs_mhz[0] <= RA_610_END_MHZ and freqs_mhz[-1] >= RA_610_START_MHZ:
                ra_mid = 0.5 * (RA_610_START_MHZ + RA_610_END_MHZ)
                ra_col = int(
                    round(
                        (ra_mid - float(freqs_mhz[0]))
                        / max(1e-6, float(freqs_mhz[-1] - freqs_mhz[0]))
                        * float(plot_w - 1)
                    )
                )
                ra_col = max(0, min(plot_w - 1, ra_col))

            hop_mhz_now = float(snap["hop_freq_mhz"])
            hop_col = int(
                round(
                    (hop_mhz_now - float(freqs_mhz[0]))
                    / max(1e-6, float(freqs_mhz[-1] - freqs_mhz[0]))
                    * float(plot_w - 1)
                )
            )
            hop_col = max(0, min(plot_w - 1, hop_col))
            hop_idx_now = int(snap["hop_idx"])
            hop_total_now = max(1, int(snap["hop_total"]))
            hop_span_cols = max(2, int(round(plot_w / float(hop_total_now))))
            scan_start = max(0, hop_col - hop_span_cols // 2)
            scan_end = min(plot_w, scan_start + hop_span_cols)

            if spec_h > 0 and np.any(finite_mask):
                fill_val = float(np.nanmedian(trace_arr[finite_mask]))
                safe_lin = np.where(finite_mask, trace_arr, fill_val)
                binned_lin = downsample_linear_psd(safe_lin, plot_w)
                binned_db = 10.0 * np.log10(np.maximum(binned_lin, 1e-30))
                t_min = float(np.floor(np.min(binned_db) - 1.5))
                t_max = float(np.ceil(np.max(binned_db) + 1.5))
                if t_max - t_min < 6.0:
                    mid = 0.5 * (t_min + t_max)
                    t_min, t_max = mid - 3.0, mid + 3.0
                if smooth_min is None or smooth_max is None:
                    smooth_min, smooth_max = t_min, t_max
                else:
                    smooth_min = min(t_min, smooth_min + 0.15 * (t_min - smooth_min))
                    smooth_max = max(t_max, smooth_max + 0.15 * (t_max - smooth_max))
                rows = render_spectrum_rows(
                    binned_db, smooth_min, smooth_max, spec_h, hi_col=ra_col
                )
                mid_r = spec_h // 2
                y_mid = 0.5 * (smooth_min + smooth_max)
                cursor_attr = (
                    colors["err"] | curses.A_BOLD
                    if fails > 0
                    else (colors["warn"] | curses.A_BOLD)
                )
                for idx, line in enumerate(rows):
                    if idx == 0:
                        yl = f"{smooth_max:6.1f} |"
                    elif idx == mid_r:
                        yl = f"{y_mid:6.1f} |"
                    elif idx == spec_h - 1:
                        yl = f"{smooth_min:6.1f} |"
                    else:
                        yl = "       |"
                    safe_addstr(stdscr, top_rows + idx, 0, yl, colors["dim"])
                    safe_addstr(stdscr, top_rows + idx, y_axis_w - 1, line, colors["ok"])
                    if hop_col < len(line):
                        cursor_ch = "│" if line[hop_col] == " " else line[hop_col]
                        safe_addstr(
                            stdscr,
                            top_rows + idx,
                            y_axis_w - 1 + hop_col,
                            cursor_ch,
                            cursor_attr,
                        )

            if spec_h > 0 and wf_h > 0:
                div_y = top_rows + spec_h
                safe_addstr(stdscr, div_y, 0, "  Scan |", colors["dim"])
                safe_addstr(stdscr, div_y, y_axis_w - 1, "─" * plot_w, colors["dim"])
                bar_attr = (
                    colors["err"] | curses.A_REVERSE
                    if fails > 0
                    else (colors["accent"] | curses.A_BOLD)
                )
                safe_addstr(
                    stdscr,
                    div_y,
                    y_axis_w - 1 + scan_start,
                    "█" * max(1, scan_end - scan_start),
                    bar_attr,
                )
                if wf_h >= 5:
                    tick_y = div_y + 1
                    ruler = _build_freq_ruler(
                        float(freqs_mhz[0]), float(freqs_mhz[-1]), plot_w
                    )
                    safe_addstr(stdscr, tick_y, 0, "  MHz  |" + ruler, colors["dim"])
                    wf_start_y = tick_y + 1
                    wf_draw_h = wf_h - 1
                else:
                    wf_start_y = div_y + 1
                    wf_draw_h = wf_h
            else:
                wf_start_y = top_rows
                wf_draw_h = wf_h

            if wf_draw_h > 0:
                wf_mat = np.asarray(snap["waterfall"])
                if wf_mat.ndim == 2 and wf_mat.shape[0] > 0:
                    wf_bin = downsample_linear_psd_2d(wf_mat, plot_w)
                    wf_db = 10.0 * np.log10(np.maximum(wf_bin, 1e-30))
                    wf_min = float(np.median(wf_db)) - 1.5
                    wf_max = max(float(np.percentile(wf_db, 99.5)), wf_min + 8.0)
                    wf_disp = wf_db[::-1]
                else:
                    wf_disp = np.empty((0, plot_w), dtype=np.float64)
                    wf_min, wf_max = -100.0, -90.0
                for r_i in range(wf_draw_h):
                    yl = " ahora |" if r_i == 0 else (" antes |" if r_i == wf_draw_h - 1 else "       |")
                    safe_addstr(stdscr, wf_start_y + r_i, 0, yl, colors["dim"])
                    if r_i < wf_disp.shape[0]:
                        draw_waterfall_row(
                            stdscr, wf_start_y + r_i, y_axis_w - 1, wf_disp[r_i], wf_min, wf_max, wf_attrs
                        )

            axis_y = top_rows + avail_rows
            left_lbl = f"{freqs_mhz[0]:.1f}M"
            right_lbl = f"{freqs_mhz[-1]:.1f}M"
            mid_lbl = (
                "608-614(RA)"
                if ra_col is not None
                else f"{0.5 * (freqs_mhz[0] + freqs_mhz[-1]):.1f}M"
            )
            axis_chars = [" "] * plot_w
            for i, c in enumerate(left_lbl):
                if i < plot_w:
                    axis_chars[i] = c
            m_pos = (ra_col if ra_col is not None else plot_w // 2) - len(mid_lbl) // 2
            m_pos = max(len(left_lbl) + 1, min(plot_w - len(right_lbl) - len(mid_lbl) - 1, m_pos))
            for i, c in enumerate(mid_lbl):
                if 0 <= m_pos + i < plot_w:
                    axis_chars[m_pos + i] = c
            r_pos = plot_w - len(right_lbl)
            for i, c in enumerate(right_lbl):
                if 0 <= r_pos + i < plot_w:
                    axis_chars[r_pos + i] = c
            safe_addstr(stdscr, axis_y, 0, "  MHz  |" + "".join(axis_chars), colors["dim"])

            bar_y = axis_y + 1
            if toast_active:
                safe_addstr(stdscr, bar_y, 0, f" {toast_msg}", colors["warn"])
            else:
                draw_keybar(
                    stdscr,
                    bar_y,
                    " Teclas: ",
                    [
                        ("[↑↓]", "Ganancia"),
                        ("[H]", "Traza"),
                        ("[W]", "Vista"),
                        ("[R]", "Reset"),
                        ("[S]", "Guardar"),
                        ("[Q]", "Salir"),
                    ],
                    colors,
                )

            stdscr.refresh()
            last_rev = cur_rev
            last_rpi_rev = cur_rpi_rev
            last_dims = cur_dims
            force_redraw = False

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q")):
            stop_event.set()
            break
        elif ch in (ord("h"), ord("H")):
            trace_mode = TRACE_MODES[(TRACE_MODES.index(trace_mode) + 1) % len(TRACE_MODES)]
            smooth_min = None
            smooth_max = None
            toast_msg = f"Traza -> {TRACE_LABELS[trace_mode]}"
            toast_until = time.monotonic() + 2.5
            force_redraw = True
        elif ch in (ord("w"), ord("W")):
            view_mode = VIEW_MODES[(VIEW_MODES.index(view_mode) + 1) % len(VIEW_MODES)]
            toast_msg = f"Vista -> {VIEW_LABELS[view_mode]}"
            toast_until = time.monotonic() + 2.5
            force_redraw = True
        elif ch in (ord("r"), ord("R")):
            state.reset_stats()
            smooth_min = None
            smooth_max = None
            toast_msg = "Promedio, pico máximo y cascada reiniciados."
            toast_until = time.monotonic() + 2.5
            force_redraw = True
        elif ch in (curses.KEY_UP, ord("+")):
            new_g = step_gain_value(state.get_gain(), +5.0)
            state.set_gain(new_g)
            toast_msg = f"Ganancia -> {new_g} dB (aplica en el próximo salto)."
            toast_until = time.monotonic() + 3.0
            force_redraw = True
        elif ch in (curses.KEY_DOWN, ord("-")):
            new_g = step_gain_value(state.get_gain(), -5.0)
            state.set_gain(new_g)
            toast_msg = f"Ganancia -> {new_g} dB (aplica en el próximo salto)."
            toast_until = time.monotonic() + 3.0
            force_redraw = True
        elif ch in (ord("s"), ord("S")):
            try:
                rdir, png = save_sweep_snapshot(
                    state, args.output_dir, args.start_mhz, args.end_mhz, args.simulate
                )
                extra = " (+ wideband_sweep.png)" if png else ""
                toast_msg = f"Guardado{extra} -> {rdir}"
            except Exception as exc:
                toast_msg = f"Error al guardar: {exc}"
            toast_until = time.monotonic() + 4.0
            force_redraw = True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sweep_wideband.py",
        description="Continuous wideband stitched spectrum sweep with live console plot.",
    )
    parser.add_argument("--start-mhz", type=float, default=595.0, help="Sweep start MHz (default: 595).")
    parser.add_argument("--end-mhz", type=float, default=625.0, help="Sweep end MHz (default: 625).")
    parser.add_argument("--sample-rate", type=int, default=2_048_000, help="Sample rate Hz (default: 2048000).")
    parser.add_argument("--fft-size", type=int, default=1024, help="FFT size per hop (default: 1024).")
    parser.add_argument(
        "--trim-frac",
        type=float,
        default=0.15,
        help="Fraction trimmed from each passband edge (default: 0.15).",
    )
    parser.add_argument("--dwell-s", type=float, default=0.25, help="Seconds per hop (default: 0.25).")
    parser.add_argument("--gain", type=str, default="30", help="Fixed manual gain dB (default: 30).")
    parser.add_argument("--ppm", type=int, default=0, help="Oscillator PPM correction.")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index.")
    parser.add_argument(
        "--sweeps",
        type=int,
        default=0,
        help="Number of sweeps (0 = continuous until [Q]/Ctrl+C).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "test_out",
        help="Output folder for saved sweeps (default: test_out/).",
    )
    parser.add_argument("--no-ui", action="store_true", help="Headless mode; saves CSV/NPZ/PNG on exit.")
    parser.add_argument("--simulate", action="store_true", help="Synthesize wideband test spectrum offline.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.simulate and shutil.which("rtl_sdr") is None:
        print("Error: 'rtl_sdr' not found in PATH. Install librtlsdr or use --simulate.", file=sys.stderr)
        return 1

    try:
        centers_hz, keep_start, keep_end, freqs_mhz = build_sweep_plan(
            args.start_mhz, args.end_mhz, args.sample_rate, args.fft_size, args.trim_frac
        )
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    state = SweepState(freqs_mhz=freqs_mhz, gain_arg=args.gain.strip())
    rpi_health = RPiHealthMonitor()
    stop_event = threading.Event()
    worker = threading.Thread(
        target=sweep_worker,
        args=(state, centers_hz, keep_start, keep_end, args, stop_event),
        daemon=True,
    )

    try:
        if args.no_ui or not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(
                f"Headless sweep {freqs_mhz[0]:.2f}-{freqs_mhz[-1]:.2f} MHz "
                f"({len(centers_hz)} hops, dwell={args.dwell_s:.2f}s, sweeps={args.sweeps or 'continuous'})..."
            )
            worker.start()
            while not stop_event.is_set():
                time.sleep(0.2)
            worker.join(timeout=3.0)
            snap_end = state.snapshot()
            if not snap_end["has_any_data"]:
                print(
                    "ERROR: No valid data received from SDR (disconnected or USB error). "
                    "Check lsusb and rtl_test -t.",
                    file=sys.stderr,
                )
                return 1
            rdir, png = save_sweep_snapshot(
                state, args.output_dir, args.start_mhz, args.end_mhz, args.simulate
            )
            print(f"Saved sweep to {rdir}" + (f" ({png.name})" if png else ""))
            return 0

        os.environ.setdefault("ESCDELAY", "25")
        rpi_health.start()
        worker.start()
        curses.wrapper(run_curses_sweep, state, rpi_health, args, stop_event)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        worker.join(timeout=3.0)
        rpi_health.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
