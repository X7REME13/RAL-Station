"""Offline spectrum, bandpass-calibrated, and waterfall plotter for RAL-Station."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np

from sdr_capture.dsp import HI_REST_FREQ_HZ, compute_on_off_calibration


def load_observation(obs_dir: Path) -> tuple[dict[str, np.ndarray], dict[str, object]]:
    """Load observation.npz and optional metadata.json from an observation folder."""
    npz_path = obs_dir / "observation.npz"
    if not npz_path.is_file():
        raise FileNotFoundError(f"Missing observation archive: '{npz_path}'")

    with np.load(npz_path, allow_pickle=False) as archive:
        data = {key: archive[key] for key in archive.files}

    metadata: dict[str, object] = {}
    meta_path = obs_dir / "metadata.json"
    if meta_path.is_file():
        with meta_path.open("r", encoding="utf-8") as f:
            metadata = json.load(f)

    return data, metadata


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for offline spectrum plotting."""
    parser = argparse.ArgumentParser(
        prog="python3 -m sdr_capture.plot_spectrum",
        description="Plot integrated PSD, optional ON/OFF calibration, waterfall, and total power.",
    )
    parser.add_argument(
        "obs_dir",
        type=Path,
        help="Path to the target observation directory containing observation.npz.",
    )
    parser.add_argument(
        "--baseline-dir",
        type=Path,
        default=None,
        help="Optional OFF-source / cold-load directory for bandpass division calibration.",
    )
    parser.add_argument(
        "--freq-switched",
        action="store_true",
        help="Align baseline by IF bin index instead of absolute RF frequency (frequency switching).",
    )
    parser.add_argument(
        "--t-ref",
        type=float,
        default=None,
        help="Optional reference/system noise temperature in Kelvin to scale excess into T_ant [K].",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output PNG path (default: <obs_dir>/spectrum.png).",
    )
    parser.add_argument(
        "--title",
        type=str,
        default=None,
        help="Custom plot title.",
    )
    return parser.parse_args(argv)


def plot_observation(
    obs_dir: Path,
    baseline_dir: Path | None = None,
    output_path: Path | None = None,
    title: str | None = None,
    freq_switched: bool = False,
    t_ref_k: float | None = None,
) -> Path:
    """Render a multi-panel PNG diagnostic figure for an SDR observation."""
    obs_data, obs_meta = load_observation(obs_dir)
    freqs_hz = obs_data["freqs_hz"].astype(np.float64)
    freqs_mhz = freqs_hz / 1e6
    psd_linear = obs_data["psd_linear"].astype(np.float64)
    psd_db = obs_data["psd_db"].astype(np.float64)
    waterfall = obs_data.get("waterfall_linear", np.empty((0, freqs_hz.size)))
    total_power = obs_data.get("total_power_series", np.empty(0))

    calibrated_db: np.ndarray | None = None
    calibrated_excess: np.ndarray | None = None
    calibrated_t_ant_k: np.ndarray | None = None
    if baseline_dir is not None:
        base_data, _ = load_observation(baseline_dir)
        base_freqs_hz = base_data["freqs_hz"].astype(np.float64)
        if freqs_hz.shape != base_freqs_hz.shape:
            raise ValueError(
                "Target and baseline observations do not share the same FFT size."
            )
        if freq_switched:
            if freqs_hz.size >= 2:
                target_df = (freqs_hz[-1] - freqs_hz[0]) / float(freqs_hz.size - 1)
                base_df = (base_freqs_hz[-1] - base_freqs_hz[0]) / float(
                    base_freqs_hz.size - 1
                )
                if not np.isclose(target_df, base_df, rtol=1e-6, atol=1.0):
                    raise ValueError(
                        "Target and baseline observations do not share the same sample rate / bin spacing for frequency-switched calibration."
                    )
        elif not np.allclose(freqs_hz, base_freqs_hz, rtol=0.0, atol=1.0):
            raise ValueError(
                "Target and baseline observations do not share the same frequency grid (pass --freq-switched for IF-bin alignment)."
            )
        base_psd_linear = base_data["psd_linear"].astype(np.float64)
        cal = compute_on_off_calibration(
            psd_linear,
            base_psd_linear,
            t_ref_k=t_ref_k,
        )
        calibrated_db = cal["calibrated_db"]
        calibrated_excess = cal["excess_linear"]
        calibrated_t_ant_k = cal["t_ant_k"]

    has_excess = calibrated_excess is not None
    has_waterfall = waterfall.ndim == 2 and waterfall.shape[0] >= 2
    has_total_power = total_power.ndim == 1 and total_power.size >= 2
    n_panels = 1 + int(has_excess) + int(has_waterfall) + int(has_total_power)

    fig, axes = plt.subplots(
        n_panels,
        1,
        figsize=(11, 4.0 * n_panels),
        constrained_layout=True,
    )
    if n_panels == 1:
        axes_list = [axes]
    else:
        axes_list = list(axes)

    ax_spec = axes_list[0]
    if calibrated_db is not None:
        ax_spec.plot(freqs_mhz, calibrated_db, linewidth=1.1, color="#1f77b4")
        ax_spec.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
        ax_spec.set_ylabel("Calibrated ON / OFF [dB]")
    else:
        ax_spec.plot(freqs_mhz, psd_db, linewidth=1.1, color="#1f77b4")
        ax_spec.set_ylabel("Relative PSD [dB]")

    hi_mhz = HI_REST_FREQ_HZ / 1e6
    if freqs_mhz.min() <= hi_mhz <= freqs_mhz.max():
        ax_spec.axvline(
            hi_mhz,
            color="#d62728",
            linestyle="--",
            linewidth=1.1,
            label="H I rest (1420.406 MHz)",
        )
        ax_spec.legend(loc="upper right")

    ax_spec.set_xlabel("Frequency [MHz]")
    ax_spec.grid(True, alpha=0.3)

    if title:
        ax_spec.set_title(title)
    else:
        preset_name = obs_meta.get("preset") or "custom"
        results = obs_meta.get("results", {})
        t_eff = results.get("effective_integration_s")
        t_str = f" | t_eff={t_eff:.1f} s" if isinstance(t_eff, (int, float)) else ""
        cal_str = (
            " (ON/OFF freq-switched)"
            if calibrated_db is not None and freq_switched
            else (" (ON/OFF calibrated)" if calibrated_db is not None else "")
        )
        ax_spec.set_title(f"RAL-Station Spectrum [{preset_name}]{cal_str}{t_str}")

    panel_idx = 1
    if has_excess and calibrated_excess is not None:
        ax_ex = axes_list[panel_idx]
        panel_idx += 1
        if calibrated_t_ant_k is not None and t_ref_k is not None:
            ax_ex.plot(freqs_mhz, calibrated_t_ant_k, linewidth=1.1, color="#9467bd")
            ax_ex.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
            if freqs_mhz.min() <= hi_mhz <= freqs_mhz.max():
                ax_ex.axvline(hi_mhz, color="#d62728", linestyle="--", linewidth=1.0)
            ax_ex.set_xlabel("Frequency [MHz]")
            ax_ex.set_ylabel("Antenna Temp T_ant [K]")
            ax_ex.set_title(f"Calibrated Excess Temperature (T_ref = {t_ref_k:g} K)")
        else:
            ax_ex.plot(freqs_mhz, calibrated_excess, linewidth=1.1, color="#9467bd")
            ax_ex.axhline(0.0, color="#666666", linestyle=":", linewidth=0.9)
            if freqs_mhz.min() <= hi_mhz <= freqs_mhz.max():
                ax_ex.axvline(hi_mhz, color="#d62728", linestyle="--", linewidth=1.0)
            ax_ex.set_xlabel("Frequency [MHz]")
            ax_ex.set_ylabel("(ON - OFF) / OFF")
            ax_ex.set_title("Relative Spectral Excess")
        ax_ex.grid(True, alpha=0.3)

    if has_waterfall:
        ax_wf = axes_list[panel_idx]
        panel_idx += 1
        wf_db = 10.0 * np.log10(np.maximum(waterfall.astype(np.float64), 1e-30))
        extent = (
            float(freqs_mhz[0]),
            float(freqs_mhz[-1]),
            0.0,
            float(waterfall.shape[0]),
        )
        im = ax_wf.imshow(
            wf_db,
            aspect="auto",
            origin="lower",
            extent=extent,
            cmap="viridis",
        )
        if freqs_mhz.min() <= hi_mhz <= freqs_mhz.max():
            ax_wf.axvline(hi_mhz, color="#ff4d4d", linestyle="--", linewidth=0.9)
        ax_wf.set_xlabel("Frequency [MHz]")
        ax_wf.set_ylabel("Sub-integration #")
        ax_wf.set_title("Dynamic Spectrum (Waterfall)")
        fig.colorbar(im, ax=ax_wf, label="PSD [dB]")

    if has_total_power:
        ax_tp = axes_list[panel_idx]
        x_idx = np.arange(1, total_power.size + 1)
        ax_tp.plot(x_idx, total_power, marker="o", markersize=3.5, linewidth=1.1, color="#2ca02c")
        ax_tp.set_xlabel("Sub-integration #")
        ax_tp.set_ylabel("Mean Total Power [arb.]")
        ax_tp.set_title("Total Power Time Series")
        ax_tp.grid(True, alpha=0.3)

    resolved_output = output_path if output_path is not None else (obs_dir / "spectrum.png")
    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(resolved_output, dpi=150)
    plt.close(fig)
    return resolved_output


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for offline observation plotting."""
    args = parse_args(argv)
    try:
        saved = plot_observation(
            obs_dir=args.obs_dir,
            baseline_dir=args.baseline_dir,
            output_path=args.output,
            title=args.title,
            freq_switched=args.freq_switched,
            t_ref_k=args.t_ref,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Plot error: {exc}", file=sys.stderr)
        return 1

    print(f"Saved plot to {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
