#!/usr/bin/env python3
"""Plot a raw rtl_sdr .cu8 capture over time (total power, waterfall, and average spectrum).

Streams the file in chunks so multi-gigabyte captures run safely on a Raspberry Pi 4.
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
    cu8_to_complex,
    finalize_psd,
    frequency_axis_hz,
    make_window,
)


def process_cu8_over_time(
    cu8_path: Path,
    center_freq_hz: int,
    sample_rate_hz: int,
    fft_size: int,
    interval_s: float,
    window_name: str = "hann",
    remove_dc: bool = True,
) -> dict[str, object]:
    """Stream a raw .cu8 file and compute slice-by-slice waterfall, total power, and global PSD."""
    if not cu8_path.is_file():
        raise FileNotFoundError(f"File not found: {cu8_path}")

    window = make_window(window_name, fft_size)
    interval_frames = max(1, int(round((interval_s * sample_rate_hz) / fft_size)))
    chunk_frames = min(interval_frames, 256)
    chunk_bytes = chunk_frames * fft_size * 2

    global_psd_sum = np.zeros(fft_size, dtype=np.float64)
    global_frames = 0
    slice_psd_sum = np.zeros(fft_size, dtype=np.float64)
    slice_frames = 0
    clipped_total = 0
    u8_total = 0

    wf_rows: list[np.ndarray] = []
    slice_times_s: list[float] = []
    total_power_db: list[float] = []
    leftover = np.empty(0, dtype=np.complex64)

    def _flush_slice() -> None:
        nonlocal slice_psd_sum, slice_frames
        if slice_frames < 1:
            return
        psd_lin, _ = finalize_psd(slice_psd_sum, slice_frames)
        wf_rows.append(psd_lin)
        # Median linear power ignores narrowband RFI spikes for clean drift tracking.
        med_lin = max(float(np.median(psd_lin)), 1e-30)
        total_power_db.append(10.0 * np.log10(med_lin))
        slice_times_s.append((global_frames * fft_size) / float(sample_rate_hz))
        slice_psd_sum.fill(0.0)
        slice_frames = 0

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

            usable = samples[: n_comp * fft_size]
            cursor = 0
            while cursor < n_comp:
                take = min(interval_frames - slice_frames, n_comp - cursor)
                s_idx = cursor * fft_size
                e_idx = (cursor + take) * fft_size
                b_sum, _b_pwr, actual = compute_batch_psd(
                    usable[s_idx:e_idx],
                    fft_size=fft_size,
                    sample_rate_hz=sample_rate_hz,
                    window=window,
                    remove_dc=remove_dc,
                )
                global_psd_sum += b_sum
                global_frames += actual
                slice_psd_sum += b_sum
                slice_frames += actual
                if slice_frames >= interval_frames:
                    _flush_slice()
                cursor += take

    _flush_slice()
    if global_frames < 1:
        raise ValueError(f"Not enough samples in '{cu8_path}' for one FFT frame.")

    freqs_mhz = frequency_axis_hz(center_freq_hz, sample_rate_hz, fft_size) / 1e6
    avg_lin, avg_db = finalize_psd(global_psd_sum, global_frames)
    wf_mat = np.vstack(wf_rows) if wf_rows else np.empty((0, fft_size), dtype=np.float64)
    clip_pct = (100.0 * float(clipped_total) / float(u8_total)) if u8_total > 0 else 0.0
    duration_s = (global_frames * fft_size) / float(sample_rate_hz)

    return {
        "freqs_mhz": freqs_mhz,
        "avg_linear": avg_lin,
        "avg_db": avg_db,
        "waterfall_linear": wf_mat,
        "times_s": np.asarray(slice_times_s, dtype=np.float64),
        "power_db": np.asarray(total_power_db, dtype=np.float64),
        "frames": global_frames,
        "duration_s": duration_s,
        "clip_pct": clip_pct,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="plot_over_time.py",
        description="Plot a raw rtl_sdr .cu8 file over time (power trend, waterfall, average spectrum).",
    )
    parser.add_argument("cu8_file", type=Path, help="Path to raw .cu8 file from rtl_sdr.")
    parser.add_argument("--freq-mhz", type=float, default=610.0, help="Center frequency in MHz (default: 610).")
    parser.add_argument("--sample-rate", type=int, default=2_048_000, help="Sample rate in Hz (default: 2048000).")
    parser.add_argument("--fft-size", type=int, default=2048, help="FFT size (default: 2048).")
    parser.add_argument("--interval", type=float, default=1.0, help="Time slice in seconds (default: 1.0).")
    parser.add_argument("--window", type=str, default="hann", help="FFT window (default: hann).")
    parser.add_argument("--no-remove-dc", action="store_true", help="Disable DC offset removal.")
    parser.add_argument("--output", type=Path, default=None, help="Output PNG path (default: <cu8_file>.png).")
    parser.add_argument("--title", type=str, default=None, help="Custom plot title.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    center_freq_hz = int(round(args.freq_mhz * 1e6))

    try:
        res = process_cu8_over_time(
            cu8_path=args.cu8_file,
            center_freq_hz=center_freq_hz,
            sample_rate_hz=args.sample_rate,
            fft_size=args.fft_size,
            interval_s=args.interval,
            window_name=args.window,
            remove_dc=not args.no_remove_dc,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    freqs_mhz = np.asarray(res["freqs_mhz"])
    avg_db = np.asarray(res["avg_db"])
    wf_lin = np.asarray(res["waterfall_linear"])
    times_s = np.asarray(res["times_s"])
    power_db = np.asarray(res["power_db"])
    duration_s = float(res["duration_s"])
    clip_pct = float(res["clip_pct"])

    fig, (ax_pwr, ax_wf, ax_spec) = plt.subplots(
        3, 1, figsize=(11, 10.5), constrained_layout=True
    )

    ax_pwr.plot(times_s, power_db, marker="o", markersize=2.8, linewidth=1.2, color="#2ca02c")
    ax_pwr.set_xlabel("Time [s]")
    ax_pwr.set_ylabel("Median Power [dB]")
    ax_pwr.set_title(
        args.title
        or f"{args.cu8_file.name}  |  {args.freq_mhz:.3f} MHz  |  "
        f"{duration_s:.1f} s  |  clip={clip_pct:.3f}%"
    )
    ax_pwr.grid(True, alpha=0.3)

    if wf_lin.ndim == 2 and wf_lin.shape[0] >= 1:
        wf_db = 10.0 * np.log10(np.maximum(wf_lin, 1e-30))
        im = ax_wf.imshow(
            wf_db,
            aspect="auto",
            origin="lower",
            extent=(float(freqs_mhz[0]), float(freqs_mhz[-1]), 0.0, duration_s),
            cmap="viridis",
        )
        fig.colorbar(im, ax=ax_wf, label="PSD [dB]")
    ax_wf.set_xlabel("Frequency [MHz]")
    ax_wf.set_ylabel("Time [s]")
    ax_wf.set_title(f"Waterfall ({args.interval:g} s slices)")

    ax_spec.plot(freqs_mhz, avg_db, linewidth=1.0, color="#1f77b4")
    ax_spec.set_xlabel("Frequency [MHz]")
    ax_spec.set_ylabel("Average PSD [dB]")
    ax_spec.set_title("Time-Averaged Spectrum")
    ax_spec.grid(True, alpha=0.3)

    out_path = args.output if args.output is not None else args.cu8_file.with_suffix(".png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=150)
    plt.close(fig)

    floor_db = float(np.median(avg_db))
    peak_i = int(np.argmax(avg_db))
    drift_db = float(power_db[-1] - power_db[0]) if power_db.size >= 2 else 0.0
    print(f"File       : {args.cu8_file}")
    print(f"Duration   : {duration_s:.2f} s ({int(res['frames']):,} frames, {len(times_s)} slices)")
    print(f"ADC Clip   : {clip_pct:.4f}%")
    print(f"Floor/Peak : {floor_db:.2f} dB / {float(avg_db[peak_i]):.2f} dB @ {float(freqs_mhz[peak_i]):.4f} MHz")
    print(f"Power drift: {drift_db:+.2f} dB (start -> end)")
    print(f"Plot saved : {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
