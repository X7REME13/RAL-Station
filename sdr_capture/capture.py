"""Command-line RTL-SDR capture and real-time spectral integrator for RAL-Station."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import BinaryIO

import numpy as np

from sdr_capture.dsp import (
    HI_REST_FREQ_HZ,
    RunningSpectrumIntegrator,
    SUPPORTED_WINDOWS,
    generate_synthetic_cu8,
)
from sdr_capture.presets import PRESETS, CapturePreset, get_preset


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sanitize_label(raw_label: str) -> str:
    """Sanitize a user-provided run label for filesystem directory names."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_label.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "capture"


def resolve_existing_ancestor(path: Path) -> Path:
    """Walk up from a target path until an existing directory or mount is found."""
    candidate = path.expanduser().resolve(strict=False)
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    return candidate


def validate_storage(
    output_dir: Path, estimated_bytes: int, require_mount: bool
) -> None:
    """Verify external mount presence (when required) and sufficient free disk space."""
    ancestor = resolve_existing_ancestor(output_dir)
    if require_mount:
        root_dev = os.stat("/").st_dev
        target_dev = os.stat(ancestor).st_dev
        if target_dev == root_dev:
            raise RuntimeError(
                f"Output path '{output_dir}' resolves to the root filesystem ('/') "
                f"via '{ancestor}'. Mount your external drive or omit --require-mount."
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(output_dir)
    required_with_headroom = int(estimated_bytes * 1.10)
    if usage.free < required_with_headroom:
        free_mb = usage.free / (1024 * 1024)
        need_mb = required_with_headroom / (1024 * 1024)
        raise RuntimeError(
            f"Insufficient free space in '{output_dir}': "
            f"{free_mb:.1f} MiB free, need at least {need_mb:.1f} MiB."
        )


def read_exact(stream: BinaryIO, num_bytes: int) -> bytes:
    """Read exactly num_bytes from a binary pipe unless EOF is reached first."""
    chunks: list[bytes] = []
    remaining = num_bytes
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def build_rtl_sdr_command(
    device: int,
    center_freq_hz: int,
    sample_rate_hz: int,
    gain_arg: str,
    ppm: int,
    bias_tee: bool,
) -> list[str]:
    """Construct the rtl_sdr CLI command streaming raw cu8 samples to stdout.

    Deliberately omits '-n' so long integrations never hit rtl_sdr's 32-bit
    sample counter overflow limit.
    """
    cmd = [
        "rtl_sdr",
        "-d",
        str(device),
        "-f",
        str(center_freq_hz),
        "-s",
        str(sample_rate_hz),
    ]
    if gain_arg.strip().lower() != "auto":
        gain_val = float(gain_arg)
        cmd.extend(["-g", f"{gain_val:.1f}"])
    if ppm != 0:
        cmd.extend(["-p", str(ppm)])
    if bias_tee:
        cmd.append("-T")
    cmd.append("-")
    return cmd


def make_unique_run_dir(
    output_dir: Path, tag: str, started_utc: datetime
) -> Path:
    """Create a collision-free observation directory under output_dir."""
    stamp = started_utc.strftime("%Y%m%d_%H%M%S")
    base_name = f"{stamp}_{tag}"
    candidate = output_dir / base_name
    suffix = 1
    while candidate.exists():
        candidate = output_dir / f"{base_name}_{suffix:02d}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def print_presets() -> None:
    """Print available station hardware presets to stdout."""
    print("Available RadioAstroLocuras (RAL) capture presets:\n")
    for name in sorted(PRESETS):
        p = PRESETS[name]
        gain_str = "auto" if p.gain_db is None else f"{p.gain_db:.1f} dB"
        bias_note = (
            "allowed"
            if p.allow_internal_bias_tee
            else f"BLOCKED ({p.bias_tee_block_reason or 'disabled for preset'})"
        )
        print(f"  {p.name}")
        print(f"    Description : {p.description}")
        print(f"    Hardware    : {p.hardware_chain}")
        print(
            f"    RF Setup    : {p.center_freq_hz / 1e6:.6f} MHz | "
            f"{p.sample_rate_hz:,} Hz | FFT {p.fft_size} | Gain {gain_str}"
        )
        print(
            f"    Timing      : duration {p.default_duration_s:.0f} s | "
            f"interval {p.default_interval_s:.1f} s | Internal bias-tee: {bias_note}\n"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for SDR capture."""
    default_out = Path(os.environ.get("RAL_DATA_DIR", "captures"))
    parser = argparse.ArgumentParser(
        prog="python3 -m sdr_capture.capture",
        description="Capture and integrate RTL-SDR Blog V4 spectra for RAL-Station.",
    )
    parser.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default=None,
        help="Station hardware preset (sets default frequency, rate, FFT, gain, duration).",
    )
    parser.add_argument(
        "--list-presets",
        action="store_true",
        help="List all configured hardware presets and exit.",
    )
    parser.add_argument(
        "--freq-mhz",
        type=float,
        default=None,
        help="Center frequency in MHz (overrides preset).",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=None,
        help="SDR sample rate in Hz (default: preset or 2048000).",
    )
    parser.add_argument(
        "--fft-size",
        type=int,
        default=None,
        help="FFT size, power of 2 >= 64 (default: preset or 2048).",
    )
    parser.add_argument(
        "--window",
        choices=SUPPORTED_WINDOWS,
        default="hann",
        help="Analysis window function (default: hann).",
    )
    parser.add_argument(
        "--gain",
        type=str,
        default=None,
        help="Tuner gain in dB or 'auto' (default: preset or 30.0).",
    )
    parser.add_argument(
        "--ppm",
        type=int,
        default=0,
        help="Frequency oscillator correction in ppm (default: 0).",
    )
    parser.add_argument(
        "--device",
        type=int,
        default=0,
        help="RTL-SDR device index (default: 0).",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Total capture duration in seconds (default: preset or 30.0).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Sub-integration interval in seconds for waterfall/total-power (default: preset or 5.0).",
    )
    parser.add_argument(
        "--batch-frames",
        type=int,
        default=64,
        help="Number of FFT frames read per pipe chunk (default: 64).",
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
        help="Fail unless --output-dir resides on a non-root mounted filesystem (e.g. USB drive).",
    )
    parser.add_argument(
        "--label",
        type=str,
        default=None,
        help="Optional run label appended to the observation folder name.",
    )
    parser.add_argument("--antenna", type=str, default=None, help="Antenna metadata note.")
    parser.add_argument("--lna", type=str, default=None, help="LNA/LNB metadata note.")
    parser.add_argument("--notes", type=str, default=None, help="Freeform observation notes.")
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
        help="Also save raw interleaved uint8 I/Q bytes to raw_iq.cu8.",
    )
    parser.add_argument(
        "--max-reconnects",
        type=int,
        default=5,
        help="Maximum automatic rtl_sdr reconnect attempts after USB drops (default: 5; 0 disables).",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Synthesize realistic cu8 radiometer data offline without RTL-SDR hardware.",
    )
    return parser.parse_args(argv)


def resolve_config(args: argparse.Namespace) -> tuple[dict[str, object], CapturePreset | None]:
    """Merge CLI flags with an optional preset and validate parameters."""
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
    duration_s = (
        args.duration
        if args.duration is not None
        else (preset.default_duration_s if preset is not None else 30.0)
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
            raise ValueError(f"Invalid --gain '{gain_arg}'; use a number or 'auto'.") from exc

    if center_freq_hz <= 0:
        raise ValueError(f"Center frequency must be positive, got {center_freq_hz} Hz.")
    if sample_rate_hz <= 0:
        raise ValueError(f"Sample rate must be positive, got {sample_rate_hz} Hz.")
    if fft_size < 64 or (fft_size & (fft_size - 1)) != 0:
        raise ValueError(f"--fft-size must be a power of 2 >= 64, got {fft_size}.")
    if duration_s <= 0:
        raise ValueError(f"--duration must be positive, got {duration_s}.")
    if interval_s <= 0:
        raise ValueError(f"--interval must be positive, got {interval_s}.")
    if args.batch_frames < 1:
        raise ValueError(f"--batch-frames must be >= 1, got {args.batch_frames}.")
    if args.max_reconnects < 0:
        raise ValueError(
            f"--max-reconnects must be >= 0, got {args.max_reconnects}."
        )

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
        "duration_s": duration_s,
        "interval_s": interval_s,
        "batch_frames": args.batch_frames,
        "bias_tee": bool(args.bias_tee),
        "remove_dc": not bool(args.no_remove_dc),
        "save_iq": bool(args.save_iq),
        "max_reconnects": int(args.max_reconnects),
        "simulate": bool(args.simulate),
    }
    return config, preset


def write_outputs(
    run_dir: Path,
    result: dict[str, object],
    config: dict[str, object],
    preset: CapturePreset | None,
    args: argparse.Namespace,
    started_iso: str,
    ended_iso: str,
    samples_processed: int,
    aborted_early: bool,
    reconnect_count: int = 0,
) -> None:
    """Persist CSV, NPZ, and JSON metadata artifacts into run_dir."""
    freqs_hz = np.asarray(result["freqs_hz"], dtype=np.float64)
    psd_linear = np.asarray(result["psd_linear"], dtype=np.float64)
    psd_db = np.asarray(result["psd_db"], dtype=np.float64)
    waterfall_linear = np.asarray(result["waterfall_linear"], dtype=np.float64)
    waterfall_timestamps = list(result["waterfall_timestamps"])
    total_power_series = np.asarray(result["total_power_series"], dtype=np.float64)

    csv_path = run_dir / "spectrum.csv"
    with csv_path.open("w", encoding="utf-8") as f:
        f.write("freq_mhz,psd_linear,psd_db\n")
        for f_hz, p_lin, p_db in zip(freqs_hz, psd_linear, psd_db):
            f.write(f"{f_hz / 1e6:.9f},{p_lin:.10e},{p_db:.6f}\n")

    npz_path = run_dir / "observation.npz"
    np.savez(
        npz_path,
        freqs_hz=freqs_hz,
        psd_linear=psd_linear,
        psd_db=psd_db,
        waterfall_linear=waterfall_linear,
        waterfall_timestamps=np.asarray(waterfall_timestamps, dtype=str),
        total_power_series=total_power_series,
    )

    metadata = {
        "station": "RadioAstroLocuras (RAL) / ASARAMAS",
        "created_utc": ended_iso,
        "started_utc": started_iso,
        "ended_utc": ended_iso,
        "simulated": bool(config["simulate"]),
        "aborted_early": aborted_early,
        "preset": preset.name if preset is not None else None,
        "hardware": {
            "antenna": args.antenna,
            "lna": args.lna,
            "preset_chain": preset.hardware_chain if preset is not None else None,
            "notes": args.notes,
        },
        "capture": {
            "device_index": config["device"],
            "center_freq_hz": config["center_freq_hz"],
            "sample_rate_hz": config["sample_rate_hz"],
            "fft_size": config["fft_size"],
            "window": config["window"],
            "gain": config["gain_arg"],
            "ppm": config["ppm"],
            "bias_tee_internal": config["bias_tee"],
            "remove_dc": config["remove_dc"],
            "requested_duration_s": config["duration_s"],
            "interval_s": config["interval_s"],
            "save_iq": config["save_iq"],
        },
        "results": {
            "frame_count": result["frame_count"],
            "samples_processed": samples_processed,
            "effective_integration_s": result["effective_integration_s"],
            "radiometer_sigma_rel": result["radiometer_sigma_rel"],
            "clip_fraction": result["clip_fraction"],
            "waterfall_rows": int(waterfall_linear.shape[0]),
            "reconnect_count": reconnect_count,
        },
        "files": {
            "csv": "spectrum.csv",
            "npz": "observation.npz",
            "raw_iq": "raw_iq.cu8" if config["save_iq"] else None,
        },
    }

    meta_path = run_dir / "metadata.json"
    with meta_path.open("w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)
        f.write("\n")


def main(argv: list[str] | None = None) -> int:
    """Execute the SDR capture and spectral integration pipeline."""
    args = parse_args(argv)
    if args.list_presets:
        print_presets()
        return 0

    try:
        config, preset = resolve_config(args)
    except (KeyError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    center_freq_hz = int(config["center_freq_hz"])
    sample_rate_hz = int(config["sample_rate_hz"])
    fft_size = int(config["fft_size"])
    duration_s = float(config["duration_s"])
    interval_s = float(config["interval_s"])
    batch_frames = int(config["batch_frames"])
    save_iq = bool(config["save_iq"])
    simulate = bool(config["simulate"])

    if not simulate and shutil.which("rtl_sdr") is None:
        print(
            "Error: 'rtl_sdr' was not found in PATH. Install RTL-SDR Blog V4 drivers "
            "or test offline with --simulate.",
            file=sys.stderr,
        )
        return 1

    # Estimate required storage before touching disk (10% headroom applied in validate_storage).
    n_intervals = max(1, int(round(duration_s / interval_s)))
    estimated_bytes = 2_000_000 + n_intervals * fft_size * 8
    if save_iq:
        estimated_bytes += int(sample_rate_hz * duration_s * 2)

    try:
        validate_storage(
            args.output_dir,
            estimated_bytes=estimated_bytes,
            require_mount=bool(args.require_mount),
        )
    except RuntimeError as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        return 1

    interval_frames = max(1, int(round((interval_s * sample_rate_hz) / fft_size)))
    integrator = RunningSpectrumIntegrator(
        center_freq_hz=center_freq_hz,
        sample_rate_hz=sample_rate_hz,
        fft_size=fft_size,
        window_name=str(config["window"]),
        remove_dc=bool(config["remove_dc"]),
        interval_frames=interval_frames,
    )

    started_dt = datetime.now(timezone.utc)
    started_iso = started_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    if args.label:
        tag = sanitize_label(args.label)
    elif preset is not None:
        tag = preset.name
    else:
        tag = f"{center_freq_hz / 1e6:.3f}MHz".replace(".", "p")
    if simulate and not tag.endswith("_sim"):
        tag = f"{tag}_sim"

    run_dir = make_unique_run_dir(args.output_dir, tag=tag, started_utc=started_dt)

    target_samples = max(fft_size, int(round(duration_s * sample_rate_hz)))
    batch_samples = batch_frames * fft_size
    samples_processed = 0
    stop_requested = False
    aborted_early = False

    def handle_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested, aborted_early
        stop_requested = True
        aborted_early = True
        print(
            f"\nSignal {signum} received; flushing current integration and saving...",
            file=sys.stderr,
        )

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    print(
        f"Starting {'simulated ' if simulate else ''}capture -> {run_dir}\n"
        f"  Center: {center_freq_hz / 1e6:.6f} MHz | Rate: {sample_rate_hz:,} Hz | "
        f"FFT: {fft_size} ({config['window']}) | Duration: {duration_s:.1f} s"
    )
    if config["bias_tee"]:
        print("  WARNING: Internal ~4.5 V RTL-SDR bias-tee ENABLED (-T).")

    proc: subprocess.Popen[bytes] | None = None
    rng = np.random.default_rng()
    last_progress_print = time.monotonic()
    max_reconnects = int(config.get("max_reconnects", 5))
    reconnect_count = 0

    def _stop_proc(active_proc: subprocess.Popen[bytes] | None) -> None:
        if active_proc is None:
            return
        if active_proc.stdout is not None:
            try:
                active_proc.stdout.close()
            except OSError:
                pass
        if active_proc.poll() is None:
            active_proc.terminate()
            try:
                active_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                active_proc.kill()
                active_proc.wait()

    def _spawn_rtl_sdr() -> subprocess.Popen[bytes]:
        cmd = build_rtl_sdr_command(
            device=int(config["device"]),
            center_freq_hz=center_freq_hz,
            sample_rate_hz=sample_rate_hz,
            gain_arg=str(config["gain_arg"]),
            ppm=int(config["ppm"]),
            bias_tee=bool(config["bias_tee"]),
        )
        new_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=batch_samples * 2,
        )
        if new_proc.stdout is None:
            _stop_proc(new_proc)
            raise RuntimeError("Failed to open stdout pipe from rtl_sdr.")
        return new_proc

    def _wait_interruptible(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not stop_requested and time.monotonic() < deadline:
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    try:
        with ExitStack() as stack:
            iq_file = (
                stack.enter_context((run_dir / "raw_iq.cu8").open("wb"))
                if save_iq
                else None
            )

            if not simulate:
                proc = _spawn_rtl_sdr()

            while samples_processed < target_samples and not stop_requested:
                remaining_samples = target_samples - samples_processed
                want_samples = min(batch_samples, remaining_samples)
                want_bytes = want_samples * 2

                if simulate:
                    raw_bytes = generate_synthetic_cu8(
                        num_samples=want_samples,
                        sample_rate_hz=sample_rate_hz,
                        center_freq_hz=center_freq_hz,
                        rng=rng,
                        fft_size=fft_size,
                    )
                else:
                    assert proc is not None and proc.stdout is not None
                    raw_bytes = read_exact(proc.stdout, want_bytes)
                    if not raw_bytes:
                        _stop_proc(proc)
                        proc = None
                        if stop_requested or samples_processed >= target_samples:
                            break
                        if reconnect_count >= max_reconnects:
                            aborted_early = True
                            print(
                                f"SDR stream lost after {reconnect_count} reconnect attempt(s); saving partial capture.",
                                file=sys.stderr,
                            )
                            break
                        reconnect_count += 1
                        backoff_s = min(5.0, 1.0 * (2 ** min(reconnect_count - 1, 3)))
                        print(
                            f"\nSDR disconnected unexpectedly; reconnecting in {backoff_s:.0f}s "
                            f"(attempt {reconnect_count}/{max_reconnects})...",
                            file=sys.stderr,
                        )
                        _wait_interruptible(backoff_s)
                        if stop_requested:
                            break
                        try:
                            proc = _spawn_rtl_sdr()
                        except OSError as exc:
                            print(f"Reconnect launch failed: {exc}", file=sys.stderr)
                            aborted_early = True
                            break
                        continue

                if iq_file is not None:
                    iq_file.write(raw_bytes)

                integrator.add_raw_cu8(raw_bytes, timestamp_utc=utc_now_iso())
                samples_processed += len(raw_bytes) // 2

                now = time.monotonic()
                if now - last_progress_print >= 5.0:
                    pct = 100.0 * float(samples_processed) / float(target_samples)
                    print(
                        f"  Progress: {pct:5.1f}% | Frames integrated: {integrator.frame_count:,}"
                    )
                    last_progress_print = now

    except KeyboardInterrupt:
        aborted_early = True
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        _stop_proc(proc)

    ended_iso = utc_now_iso()
    integrator.flush_partial_interval(timestamp_utc=ended_iso)

    try:
        result = integrator.finalize()
    except RuntimeError as exc:
        print(f"Capture failed: {exc}", file=sys.stderr)
        return 1

    write_outputs(
        run_dir=run_dir,
        result=result,
        config=config,
        preset=preset,
        args=args,
        started_iso=started_iso,
        ended_iso=ended_iso,
        samples_processed=samples_processed,
        aborted_early=aborted_early,
        reconnect_count=reconnect_count,
    )

    clip_fraction = float(result["clip_fraction"])
    reconnect_line = (
        f"\n  Reconnects  : {reconnect_count}" if reconnect_count > 0 else ""
    )
    print(
        "\nCapture complete:\n"
        f"  Directory   : {run_dir}\n"
        f"  Frames      : {result['frame_count']:,} "
        f"({float(result['effective_integration_s']):.2f} s effective integration)\n"
        f"  Radiometer  : relative sigma = {float(result['radiometer_sigma_rel']):.5f}\n"
        f"  ADC Clipping: {clip_fraction * 100.0:.4f}%\n"
        f"  Waterfall   : {result['waterfall_linear'].shape[0]} rows"
        f"{reconnect_line}"
    )
    if clip_fraction > 0.001:
        print(
            "  WARNING: Significant ADC clipping (>0.1%) detected! Lower --gain to avoid "
            "intermodulation and spectral distortion.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
