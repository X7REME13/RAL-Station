#!/usr/bin/env python3
"""Compare multiple 610 MHz helix measurements to find the best impedance-matching tab position.

Supports both:
  - Standard capture directories containing observation.npz (raw/integrated PSD)
  - Calibration session directories containing calibrated.npz (sky-vs-ground ON/OFF)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np


def _load_json_if_exists(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_measurement(folder: Path, custom_label: str | None = None) -> dict[str, object]:
    """Load one capture (observation.npz) or ON/OFF calibration (calibrated.npz) run."""
    cal_npz = folder / "calibrated.npz"
    obs_npz = folder / "observation.npz"

    if cal_npz.is_file():
        with np.load(cal_npz, allow_pickle=False) as arc:
            freqs_hz = arc["freqs_hz"].astype(np.float64)
            y_db = arc["calibrated_db"].astype(np.float64)
            ratio_lin = arc["ratio_linear"].astype(np.float64)
            excess_lin = arc["excess_linear"].astype(np.float64)
        meta = _load_json_if_exists(folder / "calibration_metadata.json")
        cap = meta.get("capture", {}) if isinstance(meta.get("capture"), dict) else {}
        phases = meta.get("phases", {}) if isinstance(meta.get("phases"), dict) else {}
        on_phase = phases.get("on", {}) if isinstance(phases.get("on"), dict) else {}
        off_phase = phases.get("off", {}) if isinstance(phases.get("off"), dict) else {}
        clip_frac = max(
            float(on_phase.get("clip_fraction", 0.0)),
            float(off_phase.get("clip_fraction", 0.0)),
        )
        median_db = float(10.0 * np.log10(np.maximum(np.median(ratio_lin), 1e-30)))
        mean_db = float(10.0 * np.log10(np.maximum(np.mean(ratio_lin), 1e-30)))
        peak_idx = int(np.argmax(y_db))
        return {
            "kind": "calibrated",
            "folder": folder,
            "label": custom_label or folder.name,
            "freqs_mhz": freqs_hz / 1e6,
            "y_db": y_db,
            "median_db": median_db,
            "mean_db": mean_db,
            "median_excess_pct": float(np.median(excess_lin) * 100.0),
            "peak_db": float(y_db[peak_idx]),
            "peak_mhz": float(freqs_hz[peak_idx] / 1e6),
            "gain": str(cap.get("gain", "?")),
            "center_freq_hz": int(cap.get("on_center_freq_hz", 0)),
            "clip_pct": clip_frac * 100.0,
            "t_eff_s": float(on_phase.get("effective_integration_s", 0.0)),
        }

    if obs_npz.is_file():
        with np.load(obs_npz, allow_pickle=False) as arc:
            freqs_hz = arc["freqs_hz"].astype(np.float64)
            psd_lin = arc["psd_linear"].astype(np.float64)
            y_db = arc["psd_db"].astype(np.float64)
        meta = _load_json_if_exists(folder / "metadata.json")
        cap = meta.get("capture", {}) if isinstance(meta.get("capture"), dict) else {}
        res = meta.get("results", {}) if isinstance(meta.get("results"), dict) else {}
        peak_idx = int(np.argmax(y_db))
        return {
            "kind": "capture",
            "folder": folder,
            "label": custom_label or folder.name,
            "freqs_mhz": freqs_hz / 1e6,
            "y_db": y_db,
            "median_db": float(10.0 * np.log10(np.maximum(np.median(psd_lin), 1e-30))),
            "mean_db": float(10.0 * np.log10(np.maximum(np.mean(psd_lin), 1e-30))),
            "median_excess_pct": None,
            "peak_db": float(y_db[peak_idx]),
            "peak_mhz": float(freqs_hz[peak_idx] / 1e6),
            "gain": str(cap.get("gain", "?")),
            "center_freq_hz": int(cap.get("center_freq_hz", 0)),
            "clip_pct": float(res.get("clip_fraction", 0.0)) * 100.0,
            "t_eff_s": float(res.get("effective_integration_s", 0.0)),
        }

    raise FileNotFoundError(
        f"'{folder}' does not contain observation.npz or calibrated.npz."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="compare_matching_tab.py",
        description=(
            "Compare multiple SDR captures or ON/OFF sessions to pick the best "
            "helix impedance-matching tab (chapita) position."
        ),
    )
    parser.add_argument(
        "dirs",
        nargs="+",
        type=Path,
        help="Two or more capture or calibration session directories to compare.",
    )
    parser.add_argument(
        "--labels",
        nargs="+",
        default=None,
        help="Optional short labels matching the order of dirs (e.g. no_tab 5mm 10mm).",
    )
    parser.add_argument(
        "--metric",
        choices=("median", "mean", "peak"),
        default="median",
        help=(
            "Ranking metric: 'median' (default, robust to narrowband RFI), "
            "'mean' (total broadband power), or 'peak' (steady beacon/carrier test)."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("test_out/matching_tab_comparison.png"),
        help="Output PNG path (default: test_out/matching_tab_comparison.png).",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Print the comparison table only without saving a PNG plot.",
    )
    return parser.parse_args(argv)


def _metric_key(metric: str) -> str:
    return {"median": "median_db", "mean": "mean_db", "peak": "peak_db"}[metric]


def save_comparison_plot(
    ranked: list[dict[str, object]],
    metric: str,
    baseline_val: float,
    output_path: Path,
) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    kind = str(ranked[0]["kind"])
    y_label = "Calibrated ON / OFF [dB]" if kind == "calibrated" else "Relative PSD [dB]"
    metric_key = _metric_key(metric)

    fig, (ax_spec, ax_bar) = plt.subplots(
        2, 1, figsize=(11, 7.5), constrained_layout=True
    )

    for idx, entry in enumerate(ranked):
        lbl = str(entry["label"])
        val = float(entry[metric_key])
        delta = val - baseline_val
        lw = 1.6 if idx == 0 else 1.0
        alpha = 1.0 if idx == 0 else 0.78
        tag = " [BEST]" if idx == 0 else ""
        ax_spec.plot(
            entry["freqs_mhz"],
            entry["y_db"],
            linewidth=lw,
            alpha=alpha,
            label=f"{lbl}{tag} ({metric}={val:+.2f} dB, Δ={delta:+.2f} dB)",
        )

    if kind == "calibrated":
        ax_spec.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
    ax_spec.set_xlabel("Frequency [MHz]")
    ax_spec.set_ylabel(y_label)
    ax_spec.set_title(f"Matching Tab Position Comparison (ranked by {metric} power)")
    ax_spec.grid(True, alpha=0.3)
    ax_spec.legend(loc="best", fontsize=8.5)

    bar_labels = [str(e["label"]) for e in ranked]
    bar_deltas = [float(e[metric_key]) - baseline_val for e in ranked]
    colors = ["#2ca02c" if i == 0 else "#1f77b4" for i in range(len(ranked))]
    ax_bar.barh(bar_labels[::-1], bar_deltas[::-1], color=colors[::-1])
    ax_bar.axvline(0.0, color="#666666", linestyle=":", linewidth=0.9)
    ax_bar.set_xlabel(f"Δ {metric.capitalize()} Power vs. First Input [dB]")
    ax_bar.set_title("Relative Matching Gain (higher = better power transfer)")
    ax_bar.grid(True, axis="x", alpha=0.3)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    return output_path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.labels is not None and len(args.labels) != len(args.dirs):
        print(
            f"Error: --labels count ({len(args.labels)}) must match dirs count ({len(args.dirs)}).",
            file=sys.stderr,
        )
        return 2

    entries: list[dict[str, object]] = []
    for idx, folder in enumerate(args.dirs):
        lbl = args.labels[idx] if args.labels is not None else None
        try:
            entries.append(load_measurement(folder, custom_label=lbl))
        except (FileNotFoundError, KeyError, ValueError) as exc:
            print(f"Error loading '{folder}': {exc}", file=sys.stderr)
            return 1

    kinds = {str(e["kind"]) for e in entries}
    if len(kinds) > 1:
        print(
            "Error: cannot mix raw capture folders (observation.npz) with "
            "ON/OFF calibration folders (calibrated.npz). Compare the same type.",
            file=sys.stderr,
        )
        return 2

    gains = {str(e["gain"]) for e in entries}
    freqs = {int(e["center_freq_hz"]) for e in entries if int(e["center_freq_hz"]) > 0}
    if len(gains) > 1:
        print(
            f"WARNING: Measurements use different gains ({', '.join(sorted(gains))})! "
            "Keep manual gain fixed across all tab positions for a valid comparison.",
            file=sys.stderr,
        )
    if len(freqs) > 1:
        print(
            "WARNING: Measurements use different center frequencies! "
            "Results may not be directly comparable.",
            file=sys.stderr,
        )
    for entry in entries:
        if float(entry["clip_pct"]) > 0.1:
            print(
                f"WARNING: '{entry['label']}' has ADC clipping ({float(entry['clip_pct']):.2f}% > 0.1%).",
                file=sys.stderr,
            )

    metric_key = _metric_key(args.metric)
    baseline_val = float(entries[0][metric_key])
    ranked = sorted(entries, key=lambda e: float(e[metric_key]), reverse=True)

    kind_label = "ON/OFF calibrated" if ranked[0]["kind"] == "calibrated" else "raw integrated PSD"
    print(f"\n=== Helix Matching Tab Comparison ({kind_label}, ranked by {args.metric}) ===")
    print(
        f"{'Rank':<5} {'Label':<32} {'Gain':>6} {'Median dB':>10} {'Mean dB':>9} "
        f"{'Peak dB':>9} {'Δ dB':>8} {'Clip %':>8}"
    )
    print("-" * 96)
    for rank_i, entry in enumerate(ranked, start=1):
        delta = float(entry[metric_key]) - baseline_val
        tag = "*" if rank_i == 1 else " "
        print(
            f"{rank_i:<2}{tag:<3} {str(entry['label'])[:32]:<32} {str(entry['gain']):>6} "
            f"{float(entry['median_db']):>10.2f} {float(entry['mean_db']):>9.2f} "
            f"{float(entry['peak_db']):>9.2f} {delta:>+8.2f} {float(entry['clip_pct']):>8.3f}"
        )

    best = ranked[0]
    best_delta = float(best[metric_key]) - baseline_val
    print(
        f"\nBest position: '{best['label']}' "
        f"({args.metric} = {float(best[metric_key]):.2f} dB, Δ = {best_delta:+.2f} dB vs. '{entries[0]['label']}')"
    )
    if best["median_excess_pct"] is not None:
        print(f"  Median broadband excess: {float(best['median_excess_pct']):+.1f}%")

    if not args.no_plot:
        try:
            saved = save_comparison_plot(ranked, args.metric, baseline_val, args.output)
            print(f"Plot saved   : {saved}")
        except ImportError as exc:
            print(
                f"Note: PNG plot skipped ({exc}). Install matplotlib to generate plots.",
                file=sys.stderr,
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
