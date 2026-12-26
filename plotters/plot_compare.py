#!/usr/bin/env python3
"""Compare two raw rtl_sdr .cu8 observations (e.g. cold sky OFF vs. ground/Sun ON).

Streams both files in chunks so large captures run safely on a Raspberry Pi 4.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sdr_capture.dsp import (  # noqa: E402
    compute_batch_psd,
    compute_on_off_calibration,
    cu8_to_complex,
    finalize_psd,
    frequency_axis_hz,
    make_window,
)


def integrate_cu8(
    cu8_path: Path,
    sample_rate_hz: int,
    fft_size: int,
    window_name: str = "hann",
    remove_dc: bool = True,
) -> tuple[np.ndarray, np.ndarray, float, float, int]:
    """Stream one .cu8 file and return (psd_linear, psd_db, duration_s, clip_pct, frames)."""
    if not cu8_path.is_file():
        raise FileNotFoundError(f"File not found: {cu8_path}")

    window = make_window(window_name, fft_size)
    chunk_bytes = 256 * fft_size * 2
    psd_sum = np.zeros(fft_size, dtype=np.float64)
    total_frames = 0
    clipped_total = 0
    u8_total = 0
    leftover = np.empty(0, dtype=np.complex64)

    with cu8_path.open("rb") as handle:
        while True:
            raw = handle.read(chunk_bytes)
            if not raw:
                break
            samples, clipped, total_u8 = cu8_to_complex(raw)
            clipped_total += clipped
            u8_total += total_u8
            if leftover.size > 0:
                samples = np.concatenate((leftover, samples))
            n_comp = samples.size // fft_size
            leftover = samples[n_comp * fft_size :]
            if n_comp == 0:
                continue
            b_sum, _b_pwr, actual = compute_batch_psd(
                samples[: n_comp * fft_size],
                fft_size=fft_size,
                sample_rate_hz=sample_rate_hz,
                window=window,
                remove_dc=remove_dc,
            )
            psd_sum += b_sum
            total_frames += actual

    if total_frames < 1:
        raise ValueError(f"Not enough samples in '{cu8_path}' for one FFT frame.")

    psd_lin, psd_db = finalize_psd(psd_sum, total_frames)
    duration_s = (total_frames * fft_size) / float(sample_rate_hz)
    clip_pct = (100.0 * float(clipped_total) / float(u8_total)) if u8_total > 0 else 0.0
    return psd_lin, psd_db, duration_s, clip_pct, total_frames


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="plot_compare.py",
        description="Compare two raw rtl_sdr .cu8 files (A = baseline/OFF, B = target/ON).",
    )
    parser.add_argument("obs_a", type=Path, help="First .cu8 file (reference / OFF / baseline).")
    parser.add_argument("obs_b", type=Path, help="Second .cu8 file (target / ON).")
    parser.add_argument("--label-a", type=str, default=None, help="Label for obs_a (default: filename).")
    parser.add_argument("--label-b", type=str, default=None, help="Label for obs_b (default: filename).")
    parser.add_argument("--freq-mhz", type=float, default=610.0, help="Center frequency in MHz (default: 610).")
    parser.add_argument("--sample-rate", type=int, default=2_048_000, help="Sample rate in Hz (default: 2048000).")
    parser.add_argument("--fft-size", type=int, default=2048, help="FFT size (default: 2048).")
    parser.add_argument("--window", type=str, default="hann", help="FFT window (default: hann).")
    parser.add_argument("--no-remove-dc", action="store_true", help="Disable DC offset removal.")
    parser.add_argument(
        "--t-ref",
        type=float,
        default=None,
        help="Optional T_sys / reference temperature [K] to plot antenna temperature T_ant [K].",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("comparison.png"),
        help="Output PNG path (default: comparison.png).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    lbl_a = args.label_a or args.obs_a.stem
    lbl_b = args.label_b or args.obs_b.stem
    center_freq_hz = int(round(args.freq_mhz * 1e6))

    try:
        lin_a, db_a, dur_a, clip_a, frm_a = integrate_cu8(
            args.obs_a, args.sample_rate, args.fft_size, args.window, not args.no_remove_dc
        )
        lin_b, db_b, dur_b, clip_b, frm_b = integrate_cu8(
            args.obs_b, args.sample_rate, args.fft_size, args.window, not args.no_remove_dc
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    freqs_mhz = frequency_axis_hz(center_freq_hz, args.sample_rate, args.fft_size) / 1e6
    cal = compute_on_off_calibration(lin_b, lin_a, t_ref_k=args.t_ref)
    ratio_lin = np.asarray(cal["ratio_linear"], dtype=np.float64)
    cal_db = np.asarray(cal["calibrated_db"], dtype=np.float64)
    excess_pct = np.asarray(cal["excess_linear"], dtype=np.float64) * 100.0
    t_ant_k = np.asarray(cal["t_ant_k"], dtype=np.float64) if cal["t_ant_k"] is not None else None

    y_med = float(np.median(ratio_lin))
    med_delta_db = 10.0 * np.log10(max(y_med, 1e-30))
    peak_i = int(np.argmax(cal_db))

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax_ov, ax_ratio, ax_ex) = plt.subplots(
        3, 1, figsize=(11, 10.5), constrained_layout=True
    )

    ax_ov.plot(freqs_mhz, db_a, linewidth=1.0, label=f"A: {lbl_a} ({dur_a:.1f} s)", color="#1f77b4")
    ax_ov.plot(freqs_mhz, db_b, linewidth=1.0, alpha=0.85, label=f"B: {lbl_b} ({dur_b:.1f} s)", color="#ff7f0e")
    ax_ov.set_xlabel("Frequency [MHz]")
    ax_ov.set_ylabel("PSD [dB]")
    ax_ov.set_title(f"Overlaid Spectra: {lbl_a} vs. {lbl_b} ({args.freq_mhz:.3f} MHz)")
    ax_ov.grid(True, alpha=0.3)
    ax_ov.legend(loc="best", fontsize=9)

    ax_ratio.plot(freqs_mhz, cal_db, linewidth=1.0, color="#2ca02c")
    ax_ratio.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
    ax_ratio.axhline(
        med_delta_db,
        color="#d62728",
        linestyle="--",
        linewidth=0.9,
        label=f"Median Δ = {med_delta_db:+.2f} dB (Y = {y_med:.4f})",
    )
    ax_ratio.set_xlabel("Frequency [MHz]")
    ax_ratio.set_ylabel("B / A [dB]")
    ax_ratio.set_title(f"Calibrated Ratio: {lbl_b} / {lbl_a}")
    ax_ratio.grid(True, alpha=0.3)
    ax_ratio.legend(loc="best", fontsize=9)

    if t_ant_k is not None and args.t_ref is not None:
        ax_ex.plot(freqs_mhz, t_ant_k, linewidth=1.0, color="#9467bd")
        ax_ex.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
        ax_ex.set_ylabel("ΔT_ant [K]")
        ax_ex.set_title(f"Antenna Temperature Excess (T_ref = {args.t_ref:g} K)")
    else:
        ax_ex.plot(freqs_mhz, excess_pct, linewidth=1.0, color="#9467bd")
        ax_ex.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
        ax_ex.set_ylabel("Excess (B - A) / A [%]")
        ax_ex.set_title("Relative Spectral Excess")
    ax_ex.set_xlabel("Frequency [MHz]")
    ax_ex.grid(True, alpha=0.3)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output, dpi=150)
    plt.close(fig)

    print(f"A ({lbl_a}): {dur_a:.2f} s ({frm_a:,} frames) | clip={clip_a:.4f}% | median={float(np.median(db_a)):.2f} dB")
    print(f"B ({lbl_b}): {dur_b:.2f} s ({frm_b:,} frames) | clip={clip_b:.4f}% | median={float(np.median(db_b)):.2f} dB")
    print(f"Y-factor (median B/A): {y_med:.4f} ({med_delta_db:+.2f} dB, {float(np.median(excess_pct)):+.1f}%)")
    print(f"Peak B/A             : {float(cal_db[peak_i]):+.2f} dB @ {float(freqs_mhz[peak_i]):.4f} MHz")
    if y_med > 1.01 and args.t_ref is None:
        t_rx = (290.0 - y_med * 15.0) / (y_med - 1.0)
        print(f"If A=sky(15K), B=ground(290K) -> est. T_rx={t_rx:.0f} K, T_sys={t_rx + 15.0:.0f} K")
    elif t_ant_k is not None:
        print(f"Median ΔT_ant        : {float(np.median(t_ant_k)):+.1f} K (T_ref={args.t_ref:g} K)")
    print(f"Plot saved           : {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
