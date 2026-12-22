"""Guided ON/OFF bandpass calibration workflow for RTL-SDR Blog V4 / RAL-Station."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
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
    RunningSpectrumIntegrator,
    compute_on_off_calibration,
    generate_synthetic_cu8,
)
from sdr_capture.presets import PRESETS, CapturePreset, get_preset


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the guided ON/OFF calibration pipeline."""
    default_out = Path(os.environ.get("RAL_DATA_DIR", "captures"))
    parser = argparse.ArgumentParser(
        prog="python3 -m sdr_capture.calibrate",
        description="Guided ON/OFF bandpass calibration capture for RTL-SDR Blog V4.",
    )
    parser.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default=None,
        help="Station hardware preset (e.g. hi_1420, ku_if, rfi_600, bench_fm).",
    )
    parser.add_argument(
        "--list-presets",
        action="store_true",
        help="Print all configured hardware presets and exit.",
    )
    parser.add_argument("--freq-mhz", type=float, default=None, help="Target ON center frequency in MHz.")
    parser.add_argument("--sample-rate", type=int, default=None, help="Sample rate in Hz.")
    parser.add_argument("--fft-size", type=int, default=None, help="FFT size (power of 2 >= 64).")
    parser.add_argument(
        "--window",
        choices=SUPPORTED_WINDOWS,
        default="hann",
        help="Analysis window (default: hann).",
    )
    parser.add_argument(
        "--gain",
        type=str,
        default=None,
        help="Fixed manual tuner gain in dB (strongly recommended; 'auto' breaks bandpass stability).",
    )
    parser.add_argument("--ppm", type=int, default=0, help="Oscillator PPM frequency correction.")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index.")
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Integration duration in seconds for both OFF and ON unless overridden.",
    )
    parser.add_argument(
        "--off-duration",
        type=float,
        default=None,
        help="OFF reference integration duration in seconds.",
    )
    parser.add_argument(
        "--on-duration",
        type=float,
        default=None,
        help="ON target integration duration in seconds.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Waterfall sub-integration slice duration in seconds.",
    )
    parser.add_argument(
        "--batch-frames",
        type=int,
        default=64,
        help="FFT frames processed per read batch (default: 64).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_out,
        help="Base output directory (default: $RAL_DATA_DIR or ./captures).",
    )
    parser.add_argument(
        "--require-mount",
        action="store_true",
        help="Fail unless --output-dir resides on a mounted external filesystem.",
    )
    parser.add_argument("--label", type=str, default=None, help="Optional session label.")
    parser.add_argument("--antenna", type=str, default=None, help="Antenna metadata note.")
    parser.add_argument("--lna", type=str, default=None, help="LNA/LNB metadata note.")
    parser.add_argument("--notes", type=str, default=None, help="Observation notes.")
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
        "--save-iq",
        action="store_true",
        help="Save raw interleaved uint8 I/Q bytes in each phase directory.",
    )
    parser.add_argument(
        "--freq-switch-mhz",
        type=float,
        default=None,
        help="Frequency offset in MHz applied to the OFF phase (e.g. +2.0); omit for position switching.",
    )
    parser.add_argument(
        "--t-ref",
        type=float,
        default=None,
        help="Optional reference/system noise temperature in Kelvin to scale (ON - OFF)/OFF into T_ant [K].",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Run OFF and ON phases immediately without interactive Enter prompts.",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Skip generating the summary calibrated.png plot.",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Synthesize clean OFF baseline noise and ON signal offline without hardware.",
    )
    return parser.parse_args(argv)


def resolve_calibration_config(
    args: argparse.Namespace,
) -> tuple[dict[str, object], CapturePreset | None]:
    """Merge CLI options with preset defaults and enforce safety/range checks."""
    preset: CapturePreset | None = get_preset(args.preset) if args.preset else None

    if args.freq_mhz is not None:
        on_center_freq_hz = int(round(args.freq_mhz * 1e6))
    elif preset is not None:
        on_center_freq_hz = preset.center_freq_hz
    else:
        on_center_freq_hz = HI_REST_FREQ_HZ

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
    base_duration_s = (
        args.duration
        if args.duration is not None
        else (preset.default_duration_s if preset is not None else 30.0)
    )
    off_duration_s = (
        args.off_duration if args.off_duration is not None else base_duration_s
    )
    on_duration_s = (
        args.on_duration if args.on_duration is not None else base_duration_s
    )
    interval_s = (
        args.interval
        if args.interval is not None
        else (preset.default_interval_s if preset is not None else 5.0)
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
            raise ValueError(
                f"Invalid --gain '{gain_arg}'; use a numeric dB value or 'auto'."
            ) from exc

    if on_center_freq_hz <= 0:
        raise ValueError(
            f"ON center frequency must be positive, got {on_center_freq_hz} Hz."
        )
    if sample_rate_hz <= 0:
        raise ValueError(f"Sample rate must be positive, got {sample_rate_hz} Hz.")
    if fft_size < 64 or (fft_size & (fft_size - 1)) != 0:
        raise ValueError(f"--fft-size must be a power of 2 >= 64, got {fft_size}.")
    if off_duration_s <= 0 or not math.isfinite(off_duration_s):
        raise ValueError(f"OFF duration must be positive, got {off_duration_s}.")
    if on_duration_s <= 0 or not math.isfinite(on_duration_s):
        raise ValueError(f"ON duration must be positive, got {on_duration_s}.")
    if interval_s <= 0 or not math.isfinite(interval_s):
        raise ValueError(f"--interval must be positive, got {interval_s}.")
    if args.batch_frames < 1:
        raise ValueError(f"--batch-frames must be >= 1, got {args.batch_frames}.")

    t_ref_k: float | None = None
    if args.t_ref is not None:
        t_ref_k = float(args.t_ref)
        if not math.isfinite(t_ref_k) or t_ref_k <= 0.0:
            raise ValueError(f"--t-ref must be finite and positive, got {args.t_ref}.")

    freq_switch_mhz = (
        float(args.freq_switch_mhz) if args.freq_switch_mhz is not None else None
    )
    if freq_switch_mhz is not None:
        if not math.isfinite(freq_switch_mhz):
            raise ValueError(
                f"--freq-switch-mhz must be finite, got {args.freq_switch_mhz}."
            )
        switch_hz = int(round(freq_switch_mhz * 1e6))
        if switch_hz == 0:
            raise ValueError("--freq-switch-mhz must be non-zero.")
        off_center_freq_hz = on_center_freq_hz + switch_hz
        if off_center_freq_hz <= 0:
            raise ValueError(
                f"OFF center frequency {off_center_freq_hz} Hz must stay positive."
            )
        cal_mode = "freq_switched"
    else:
        off_center_freq_hz = on_center_freq_hz
        cal_mode = "position_switched"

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

    config: dict[str, object] = {
        "calibration_mode": cal_mode,
        "on_center_freq_hz": on_center_freq_hz,
        "off_center_freq_hz": off_center_freq_hz,
        "freq_switch_mhz": freq_switch_mhz,
        "sample_rate_hz": sample_rate_hz,
        "fft_size": fft_size,
        "window": args.window,
        "gain_arg": gain_arg,
        "ppm": args.ppm,
        "device": args.device,
        "off_duration_s": off_duration_s,
        "on_duration_s": on_duration_s,
        "interval_s": interval_s,
        "batch_frames": args.batch_frames,
        "bias_tee": bool(args.bias_tee),
        "remove_dc": not bool(args.no_remove_dc),
        "save_iq": bool(args.save_iq),
        "simulate": bool(args.simulate),
        "t_ref_k": t_ref_k,
    }
    return config, preset


def capture_phase(
    phase: str,
    phase_dir: Path,
    center_freq_hz: int,
    duration_s: float,
    config: dict[str, object],
    preset: CapturePreset | None,
    args: argparse.Namespace,
    stop_state: dict[str, bool],
) -> dict[str, object]:
    """Run one integrated phase ('off' or 'on') and persist standard observation artifacts."""
    sample_rate_hz = int(config["sample_rate_hz"])
    fft_size = int(config["fft_size"])
    interval_s = float(config["interval_s"])
    batch_frames = int(config["batch_frames"])
    save_iq = bool(config["save_iq"])
    simulate = bool(config["simulate"])

    phase_dir.mkdir(parents=True, exist_ok=True)
    interval_frames = max(1, int(round((interval_s * sample_rate_hz) / fft_size)))
    integrator = RunningSpectrumIntegrator(
        center_freq_hz=center_freq_hz,
        sample_rate_hz=sample_rate_hz,
        fft_size=fft_size,
        window_name=str(config["window"]),
        remove_dc=bool(config["remove_dc"]),
        interval_frames=interval_frames,
    )

    target_samples = max(fft_size, int(round(duration_s * sample_rate_hz)))
    batch_samples = batch_frames * fft_size
    samples_processed = 0
    aborted_early = False
    started_iso = utc_now_iso()
    proc: subprocess.Popen[bytes] | None = None
    rng = np.random.default_rng()
    last_progress = time.monotonic()

    print(
        f"[{phase.upper()}] Capturing {duration_s:.1f} s at "
        f"{center_freq_hz / 1e6:.6f} MHz -> {phase_dir}"
    )

    try:
        with ExitStack() as stack:
            iq_file = (
                stack.enter_context((phase_dir / "raw_iq.cu8").open("wb"))
                if save_iq
                else None
            )

            if not simulate:
                cmd = build_rtl_sdr_command(
                    device=int(config["device"]),
                    center_freq_hz=center_freq_hz,
                    sample_rate_hz=sample_rate_hz,
                    gain_arg=str(config["gain_arg"]),
                    ppm=int(config["ppm"]),
                    bias_tee=bool(config["bias_tee"]),
                )
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=None,
                    bufsize=batch_samples * 2,
                )
                if proc.stdout is None:
                    raise RuntimeError("Failed to open stdout pipe from rtl_sdr.")

            while samples_processed < target_samples and not stop_state["requested"]:
                remaining = target_samples - samples_processed
                want_samples = min(batch_samples, remaining)
                want_bytes = want_samples * 2

                if simulate:
                    raw_bytes = generate_synthetic_cu8(
                        num_samples=want_samples,
                        sample_rate_hz=sample_rate_hz,
                        center_freq_hz=center_freq_hz,
                        rng=rng,
                        fft_size=fft_size,
                        include_signal=(phase == "on"),
                    )
                else:
                    assert proc is not None and proc.stdout is not None
                    raw_bytes = read_exact(proc.stdout, want_bytes)
                    if not raw_bytes:
                        aborted_early = samples_processed < target_samples
                        break

                if iq_file is not None:
                    iq_file.write(raw_bytes)

                integrator.add_raw_cu8(raw_bytes, timestamp_utc=utc_now_iso())
                samples_processed += len(raw_bytes) // 2

                now = time.monotonic()
                if now - last_progress >= 5.0:
                    pct = 100.0 * float(samples_processed) / float(target_samples)
                    print(
                        f"  [{phase.upper()}] Progress: {pct:5.1f}% | "
                        f"Frames: {integrator.frame_count:,}"
                    )
                    last_progress = now

    except KeyboardInterrupt:
        stop_state["requested"] = True
        stop_state["aborted"] = True
        aborted_early = True
    finally:
        if proc is not None:
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if not simulate:
            time.sleep(0.2)

    if stop_state["requested"]:
        aborted_early = True

    if integrator.frame_count < 1:
        raise RuntimeError(
            f"Phase '{phase.upper()}' stopped before completing a single FFT frame."
        )

    ended_iso = utc_now_iso()
    integrator.flush_partial_interval(timestamp_utc=ended_iso)
    result = integrator.finalize()
    clip_fraction = float(result["clip_fraction"])
    if clip_fraction > 0.001:
        print(
            f"  [{phase.upper()}] WARNING: ADC clipping = {clip_fraction * 100.0:.3f}% (>0.1%); "
            "lower --gain and restart to preserve bandpass linearity.",
            file=sys.stderr,
        )
    phase_config = {
        **config,
        "center_freq_hz": center_freq_hz,
        "duration_s": duration_s,
    }
    write_outputs(
        run_dir=phase_dir,
        result=result,
        config=phase_config,
        preset=preset,
        args=args,
        started_iso=started_iso,
        ended_iso=ended_iso,
        samples_processed=samples_processed,
        aborted_early=aborted_early,
    )
    return {
        "result": result,
        "started_iso": started_iso,
        "ended_iso": ended_iso,
        "samples_processed": samples_processed,
        "aborted_early": aborted_early,
        "center_freq_hz": center_freq_hz,
        "duration_s": duration_s,
    }


def write_calibration_outputs(
    session_dir: Path,
    off_phase: dict[str, object],
    on_phase: dict[str, object],
    cal: dict[str, np.ndarray | None],
    config: dict[str, object],
    preset: CapturePreset | None,
    args: argparse.Namespace,
    auto_gain_warning: bool,
) -> dict[str, object]:
    """Persist combined CSV, NPZ, and JSON metadata for the ON/OFF session."""
    on_res = dict(on_phase["result"])  # type: ignore[arg-type]
    off_res = dict(off_phase["result"])  # type: ignore[arg-type]

    freqs_hz = np.asarray(on_res["freqs_hz"], dtype=np.float64)
    on_psd = np.asarray(on_res["psd_linear"], dtype=np.float64)
    off_psd = np.asarray(off_res["psd_linear"], dtype=np.float64)
    ratio_linear = np.asarray(cal["ratio_linear"], dtype=np.float64)
    calibrated_db = np.asarray(cal["calibrated_db"], dtype=np.float64)
    excess_linear = np.asarray(cal["excess_linear"], dtype=np.float64)
    t_ant_k = (
        np.asarray(cal["t_ant_k"], dtype=np.float64)
        if cal["t_ant_k"] is not None
        else None
    )

    csv_path = session_dir / "calibrated_spectrum.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        header = [
            "freq_hz",
            "freq_mhz",
            "on_psd_linear",
            "off_psd_linear",
            "ratio_linear",
            "calibrated_db",
            "excess_linear",
        ]
        if t_ant_k is not None:
            header.append("t_ant_k")
        writer.writerow(header)

        for idx in range(freqs_hz.size):
            f_hz = float(freqs_hz[idx])
            row = [
                f"{f_hz:.2f}",
                f"{f_hz / 1e6:.6f}",
                f"{float(on_psd[idx]):.10e}",
                f"{float(off_psd[idx]):.10e}",
                f"{float(ratio_linear[idx]):.10e}",
                f"{float(calibrated_db[idx]):.6f}",
                f"{float(excess_linear[idx]):.10e}",
            ]
            if t_ant_k is not None:
                row.append(f"{float(t_ant_k[idx]):.4f}")
            writer.writerow(row)

    npz_path = session_dir / "calibrated.npz"
    npz_payload: dict[str, np.ndarray] = {
        "freqs_hz": freqs_hz,
        "on_psd_linear": on_psd,
        "off_psd_linear": off_psd,
        "ratio_linear": ratio_linear,
        "calibrated_db": calibrated_db,
        "excess_linear": excess_linear,
    }
    if t_ant_k is not None:
        npz_payload["t_ant_k"] = t_ant_k
    np.savez(npz_path, **npz_payload)

    peak_idx = int(np.argmax(calibrated_db))
    peak_db = float(calibrated_db[peak_idx])
    peak_freq_hz = float(freqs_hz[peak_idx])
    max_excess_pct = float(np.max(excess_linear) * 100.0)
    mean_baseline_db = float(np.median(calibrated_db))
    peak_t_ant_k = float(t_ant_k[peak_idx]) if t_ant_k is not None else None

    summary: dict[str, object] = {
        "peak_calibrated_db": peak_db,
        "peak_freq_hz": peak_freq_hz,
        "peak_freq_mhz": peak_freq_hz / 1e6,
        "max_excess_pct": max_excess_pct,
        "mean_baseline_db": mean_baseline_db,
        "peak_t_ant_k": peak_t_ant_k,
    }

    metadata = {
        "station": "RadioAstroLocuras (RAL) / ASARAMAS",
        "created_utc": utc_now_iso(),
        "calibration_mode": config["calibration_mode"],
        "simulated": bool(config["simulate"]),
        "aborted_early": bool(off_phase["aborted_early"] or on_phase["aborted_early"]),
        "preset": preset.name if preset is not None else None,
        "hardware": {
            "antenna": args.antenna,
            "lna": args.lna,
            "preset_chain": preset.hardware_chain if preset is not None else None,
            "notes": args.notes,
        },
        "capture": {
            "device_index": config["device"],
            "sample_rate_hz": config["sample_rate_hz"],
            "fft_size": config["fft_size"],
            "window": config["window"],
            "gain": config["gain_arg"],
            "auto_gain_warning": auto_gain_warning,
            "ppm": config["ppm"],
            "bias_tee_internal": config["bias_tee"],
            "remove_dc": config["remove_dc"],
            "on_center_freq_hz": config["on_center_freq_hz"],
            "off_center_freq_hz": config["off_center_freq_hz"],
            "freq_switch_mhz": config["freq_switch_mhz"],
            "t_ref_k": config["t_ref_k"],
        },
        "phases": {
            "off": {
                "subdir": "off",
                "center_freq_hz": off_phase["center_freq_hz"],
                "requested_duration_s": off_phase["duration_s"],
                "frame_count": off_res["frame_count"],
                "effective_integration_s": off_res["effective_integration_s"],
                "clip_fraction": off_res["clip_fraction"],
            },
            "on": {
                "subdir": "on",
                "center_freq_hz": on_phase["center_freq_hz"],
                "requested_duration_s": on_phase["duration_s"],
                "frame_count": on_res["frame_count"],
                "effective_integration_s": on_res["effective_integration_s"],
                "clip_fraction": on_res["clip_fraction"],
            },
        },
        "summary": summary,
        "files": {
            "calibrated_csv": "calibrated_spectrum.csv",
            "calibrated_npz": "calibrated.npz",
            "off_dir": "off",
            "on_dir": "on",
        },
    }

    meta_path = session_dir / "calibration_metadata.json"
    with meta_path.open("w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, ensure_ascii=False)
        handle.write("\n")

    return summary


def main(argv: list[str] | None = None) -> int:
    """Execute the guided ON/OFF bandpass calibration workflow."""
    args = parse_args(argv)
    if args.list_presets:
        print_presets()
        return 0

    try:
        config, preset = resolve_calibration_config(args)
    except (KeyError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    simulate = bool(config["simulate"])
    if not simulate and shutil.which("rtl_sdr") is None:
        print(
            "Error: 'rtl_sdr' was not found in PATH. Install RTL-SDR Blog V4 drivers "
            "or test offline with --simulate.",
            file=sys.stderr,
        )
        return 1

    sample_rate_hz = int(config["sample_rate_hz"])
    fft_size = int(config["fft_size"])
    off_duration_s = float(config["off_duration_s"])
    on_duration_s = float(config["on_duration_s"])
    interval_s = float(config["interval_s"])
    n_intervals = max(
        1, int(round((off_duration_s + on_duration_s) / max(interval_s, 1e-6)))
    )
    estimated_bytes = 4_000_000 + n_intervals * fft_size * 8
    if config["save_iq"]:
        estimated_bytes += int(sample_rate_hz * (off_duration_s + on_duration_s) * 2)

    try:
        validate_storage(
            args.output_dir,
            estimated_bytes=estimated_bytes,
            require_mount=bool(args.require_mount),
        )
    except RuntimeError as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        return 1

    on_freq_hz = int(config["on_center_freq_hz"])
    off_freq_hz = int(config["off_center_freq_hz"])
    cal_mode = str(config["calibration_mode"])
    auto_gain_warning = str(config["gain_arg"]).lower() == "auto"

    started_dt = datetime.now(timezone.utc)
    if args.label:
        base_tag = sanitize_label(args.label)
    elif preset is not None:
        base_tag = preset.name
    else:
        base_tag = f"{on_freq_hz / 1e6:.3f}MHz".replace(".", "p")
    tag = f"{base_tag}_onoff{'_sim' if simulate else ''}"

    session_dir = make_unique_run_dir(args.output_dir, tag=tag, started_utc=started_dt)
    off_dir = session_dir / "off"
    on_dir = session_dir / "on"

    print(
        f"=== RAL-Station Calibrated ON/OFF ({cal_mode}) -> {session_dir} ===\n"
        f"  Rate: {sample_rate_hz:,} Hz | FFT: {fft_size} ({config['window']}) | "
        f"Gain: {config['gain_arg']} | ON: {on_freq_hz / 1e6:.4f} MHz | OFF: {off_freq_hz / 1e6:.4f} MHz"
    )
    if config["bias_tee"]:
        print("  WARNING: Internal ~4.5 V RTL-SDR bias-tee ENABLED (-T).")
    if auto_gain_warning:
        print(
            "  WARNING: Manual fixed gain is strongly recommended for ON/OFF calibration; "
            "'auto' AGC can alter gain between OFF and ON and distort the baseline."
        )

    stop_state = {"requested": False, "aborted": False}

    def handle_signal(signum: int, _frame: object) -> None:
        stop_state["requested"] = True
        stop_state["aborted"] = True
        print(
            f"\nSignal {signum} received; stopping phase cleanly...",
            file=sys.stderr,
        )

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        if not args.auto:
            try:
                if cal_mode == "freq_switched":
                    input(
                        f"\nStep 1/2 (OFF freq-switched at {off_freq_hz / 1e6:.4f} MHz): "
                        "Keep antenna pointed at target and press [Enter] to start OFF capture..."
                    )
                else:
                    input(
                        f"\nStep 1/2 (OFF / cold sky at {off_freq_hz / 1e6:.4f} MHz): "
                        "Point antenna at cold empty sky and press [Enter] to start OFF capture..."
                    )
            except (EOFError, KeyboardInterrupt):
                print("\nCalibration cancelled before OFF phase.", file=sys.stderr)
                return 130

        off_phase = capture_phase(
            phase="off",
            phase_dir=off_dir,
            center_freq_hz=off_freq_hz,
            duration_s=off_duration_s,
            config=config,
            preset=preset,
            args=args,
            stop_state=stop_state,
        )

        if stop_state["requested"]:
            print("Calibration aborted after OFF phase.", file=sys.stderr)
            return 130

        if not args.auto:
            try:
                if cal_mode == "freq_switched":
                    input(
                        f"\nStep 2/2 (ON target at {on_freq_hz / 1e6:.4f} MHz): "
                        "Press [Enter] to retune and start ON capture..."
                    )
                else:
                    input(
                        f"\nStep 2/2 (ON source at {on_freq_hz / 1e6:.4f} MHz): "
                        "Slew antenna onto target source and press [Enter] to start ON capture..."
                    )
            except (EOFError, KeyboardInterrupt):
                print("\nCalibration cancelled before ON phase.", file=sys.stderr)
                return 130

        on_phase = capture_phase(
            phase="on",
            phase_dir=on_dir,
            center_freq_hz=on_freq_hz,
            duration_s=on_duration_s,
            config=config,
            preset=preset,
            args=args,
            stop_state=stop_state,
        )
    except RuntimeError as exc:
        print(f"Calibration error: {exc}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)

    off_res = dict(off_phase["result"])  # type: ignore[arg-type]
    on_res = dict(on_phase["result"])  # type: ignore[arg-type]
    t_ref_k = float(config["t_ref_k"]) if config["t_ref_k"] is not None else None

    cal = compute_on_off_calibration(
        on_psd_linear=np.asarray(on_res["psd_linear"], dtype=np.float64),
        off_psd_linear=np.asarray(off_res["psd_linear"], dtype=np.float64),
        t_ref_k=t_ref_k,
    )
    summary = write_calibration_outputs(
        session_dir=session_dir,
        off_phase=off_phase,
        on_phase=on_phase,
        cal=cal,
        config=config,
        preset=preset,
        args=args,
        auto_gain_warning=auto_gain_warning,
    )

    png_path: Path | None = None
    if not args.no_plot:
        try:
            from sdr_capture.plot_spectrum import plot_observation

            png_path = plot_observation(
                obs_dir=on_dir,
                baseline_dir=off_dir,
                output_path=session_dir / "calibrated.png",
                freq_switched=(cal_mode == "freq_switched"),
                t_ref_k=t_ref_k,
            )
        except ImportError as exc:
            print(
                f"Note: PNG plot skipped ({exc}). CSV/NPZ saved; plot later with ./ral plot.",
                file=sys.stderr,
            )
        except Exception as exc:
            print(f"Warning: Failed to generate PNG plot: {exc}", file=sys.stderr)

    print("\n=== ON/OFF Calibration Complete ===")
    print(f"  Session dir   : {session_dir}")
    print(
        f"  Peak excess   : {summary['peak_calibrated_db']:+.2f} dB "
        f"({summary['max_excess_pct']:+.1f}%) at {summary['peak_freq_mhz']:.4f} MHz"
    )
    print(f"  Median base   : {summary['mean_baseline_db']:+.2f} dB")
    if summary["peak_t_ant_k"] is not None:
        print(
            f"  Peak T_ant    : {summary['peak_t_ant_k']:+.1f} K (T_ref = {t_ref_k:g} K)"
        )
    if png_path is not None:
        print(f"  Plot saved    : {png_path}")
    print(
        f"  Re-inspect    : ./ral monitor {preset.name if preset else ''} --baseline-dir {off_dir}"
        if not simulate
        else f"  Live view tip : ./ral sim {preset.name if preset else 'hi_1420'} --baseline-dir {off_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
