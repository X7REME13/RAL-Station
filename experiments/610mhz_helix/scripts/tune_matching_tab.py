#!/usr/bin/env python3
"""Interactive multi-pass capture loop for tuning the 610 MHz helix matching tab (chapita).

For each pass, prompts for a position label, records for X seconds using fixed
manual gain via './ral capture rfi_600', prints instant median/peak/delta dB feedback,
and automatically runs compare_matching_tab.py at the end to generate one summary
table and overlay plot of all passes.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent.parent
RAL_BIN = REPO_ROOT / "ral"
COMPARE_SCRIPT = SCRIPT_DIR / "compare_matching_tab.py"

sys.path.insert(0, str(SCRIPT_DIR))
from compare_matching_tab import load_measurement  # noqa: E402


def sanitize_label(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw.strip()).strip("_")
    return cleaned or "pass"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tune_matching_tab.py",
        description="Record multiple labeled matching-tab passes and plot them all together.",
    )
    parser.add_argument(
        "--freq-mhz",
        type=float,
        default=610.0,
        help="Center frequency in MHz (default: 610.0).",
    )
    parser.add_argument(
        "--gain",
        type=str,
        default="30",
        help="Fixed manual gain in dB across all passes (default: 30).",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=15.0,
        help="Capture duration in seconds per pass (default: 15).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=3.0,
        help="Waterfall slice interval in seconds (default: 3).",
    )
    parser.add_argument(
        "--device",
        type=int,
        default=0,
        help="RTL-SDR device index (default: 0).",
    )
    parser.add_argument(
        "--metric",
        choices=("median", "mean", "peak"),
        default="median",
        help="Metric used to rank passes (default: median).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "test_out",
        help="Base output directory (default: test_out/).",
    )
    parser.add_argument(
        "--require-mount",
        action="store_true",
        help="Require --output-dir to reside on a mounted external drive.",
    )
    parser.add_argument(
        "--save-iq",
        action="store_true",
        help="Also save raw_iq.cu8 inside each pass folder.",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Synthesize radiometer I/Q data without SDR hardware.",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Skip PNG generation at the end of the session.",
    )
    return parser.parse_args(argv)


def _metric_key(metric: str) -> str:
    return {"median": "median_db", "mean": "mean_db", "peak": "peak_db"}[metric]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.gain.strip().lower() == "auto":
        print(
            "WARNING: 'auto' AGC invalidates matching-tab comparisons. "
            "Use a fixed manual --gain (e.g. --gain 30).",
            file=sys.stderr,
        )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    sim_suffix = "_sim" if args.simulate else ""
    session_dir = args.output_dir / f"{stamp}_matching_tab_sweep{sim_suffix}"
    session_dir.mkdir(parents=True, exist_ok=True)

    print("=== 610 MHz Helix Matching-Tab Multi-Pass Session ===")
    print(f"  Frequency  : {args.freq_mhz:.3f} MHz")
    print(f"  Manual gain: {args.gain} dB")
    print(f"  Duration   : {args.duration:.1f} s per pass (interval {args.interval:.1f} s)")
    print(f"  Session dir: {session_dir}")
    print("  Tip        : Type a label for each position (e.g. sin_chapita, 5mm, 10mm).")
    print("               Press [Enter] on an empty line (or type 'done') to finish & plot.\n")

    recorded_dirs: list[Path] = []
    recorded_labels: list[str] = []
    baseline_val: float | None = None
    metric_key = _metric_key(args.metric)

    pass_num = 1
    while True:
        try:
            raw_label = input(
                f"Pass #{pass_num} label (Enter/done to finish & plot): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nStopping capture loop.")
            break

        if not raw_label or raw_label.lower() in ("done", "fin", "salir", "q", "quit"):
            break

        safe_label = f"{pass_num:02d}_{sanitize_label(raw_label)}"
        before_dirs = {p for p in session_dir.iterdir() if p.is_dir()}

        cmd = [
            sys.executable,
            str(RAL_BIN),
            "capture",
            "rfi_600",
            "--freq-mhz",
            str(args.freq_mhz),
            "--gain",
            str(args.gain),
            "--duration",
            str(args.duration),
            "--interval",
            str(args.interval),
            "--device",
            str(args.device),
            "--label",
            safe_label,
            "--antenna",
            f"10-turn axial helix (~600 MHz) | tab={raw_label}",
            "--output-dir",
            str(session_dir),
        ]
        if args.require_mount:
            cmd.append("--require-mount")
        if args.save_iq:
            cmd.append("--save-iq")
        if args.simulate:
            cmd.append("--simulate")

        print(f"  -> Recording '{raw_label}' for {args.duration:.1f} s...")
        proc = subprocess.run(cmd, check=False)
        after_dirs = {p for p in session_dir.iterdir() if p.is_dir()}
        new_dirs = sorted(after_dirs - before_dirs)

        if not new_dirs or not (new_dirs[-1] / "observation.npz").is_file():
            print(
                f"  WARNING: Pass '{raw_label}' did not produce observation.npz (exit={proc.returncode}).",
                file=sys.stderr,
            )
            continue

        run_dir = new_dirs[-1]
        recorded_dirs.append(run_dir)
        recorded_labels.append(raw_label)
        pass_num += 1

        try:
            info = load_measurement(run_dir, custom_label=raw_label)
            val = float(info[metric_key])
            if baseline_val is None:
                baseline_val = val
            delta = val - baseline_val
            print(
                f"  Saved '{raw_label}': median={float(info['median_db']):.2f} dB | "
                f"peak={float(info['peak_db']):.2f} dB | clip={float(info['clip_pct']):.3f}% | "
                f"Δ({args.metric})={delta:+.2f} dB\n"
            )
        except Exception as exc:
            print(f"  Saved '{raw_label}' -> {run_dir} (summary error: {exc})\n")

    if not recorded_dirs:
        print("No passes were recorded; nothing to plot.")
        return 0

    manifest = session_dir / "session_runs.txt"
    with manifest.open("w", encoding="utf-8") as handle:
        for lbl, rdir in zip(recorded_labels, recorded_dirs):
            handle.write(f"{lbl}\t{rdir}\n")

    plot_path = session_dir / "matching_tab_comparison.png"
    cmp_cmd = [
        sys.executable,
        str(COMPARE_SCRIPT),
        *[str(d) for d in recorded_dirs],
        "--labels",
        *recorded_labels,
        "--metric",
        args.metric,
        "--output",
        str(plot_path),
    ]
    if args.no_plot:
        cmp_cmd.append("--no-plot")

    rc = subprocess.run(cmp_cmd, check=False).returncode
    print(f"Session manifest: {manifest}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
