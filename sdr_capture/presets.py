"""Station capture presets matched to RadioAstroLocuras (RAL) hardware."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CapturePreset:
    """Configuration preset tailored to a specific station RF chain."""

    name: str
    description: str
    center_freq_hz: int
    sample_rate_hz: int
    fft_size: int
    gain_db: float | None
    default_duration_s: float
    default_interval_s: float
    allow_internal_bias_tee: bool
    hardware_chain: str
    bias_tee_block_reason: str = ""


PRESETS: dict[str, CapturePreset] = {
    "bench_fm": CapturePreset(
        name="bench_fm",
        description="FM broadcast bench test for quick SDR and USB disk validation",
        center_freq_hz=100_000_000,
        sample_rate_hz=2_048_000,
        fft_size=2048,
        gain_db=20.0,
        default_duration_s=10.0,
        default_interval_s=2.0,
        allow_internal_bias_tee=True,
        hardware_chain="Telescopic monopole -> RTL-SDR Blog V4",
    ),
    "dtv_test": CapturePreset(
        name="dtv_test",
        description="Generic DVB-T/DTV USB dongle bench test (FM band, 1.024 MSPS, auto gain)",
        center_freq_hz=100_000_000,
        sample_rate_hz=1_024_000,
        fft_size=1024,
        gain_db=None,
        default_duration_s=15.0,
        default_interval_s=2.0,
        allow_internal_bias_tee=False,
        hardware_chain="Generic DVB-T/DTV USB dongle (RTL2832U) -> test antenna",
        bias_tee_block_reason="Generic DVB-T/DTV dongles lack an internal bias-tee circuit",
    ),
    "rfi_600": CapturePreset(
        name="rfi_600",
        description="RFI and feed verification at 610 MHz (608-614 MHz band) using the 10-turn helix",
        center_freq_hz=610_000_000,
        sample_rate_hz=2_048_000,
        fft_size=2048,
        gain_db=30.0,
        default_duration_s=60.0,
        default_interval_s=5.0,
        allow_internal_bias_tee=False,
        hardware_chain="10-turn ~600 MHz axial-mode helix -> RTL-SDR Blog V4 (no LNA)",
        bias_tee_block_reason="Passive axial-mode helix connected directly to the SDR without an LNA",
    ),
    "hi_1420": CapturePreset(
        name="hi_1420",
        description="21 cm neutral hydrogen (H I) spectral integration at 1420.406 MHz",
        center_freq_hz=1_420_405_751,
        sample_rate_hz=2_048_000,
        fft_size=2048,
        gain_db=40.0,
        default_duration_s=300.0,
        default_interval_s=10.0,
        allow_internal_bias_tee=True,
        hardware_chain="1420 MHz horn -> Nooelec SAWbird+ H1 -> RTL-SDR Blog V4",
    ),
    "ku_if": CapturePreset(
        name="ku_if",
        description="Ku-band IF survey (1200 MHz) via DirecTV LNB and external 13/18 V bias-tee",
        center_freq_hz=1_200_000_000,
        sample_rate_hz=2_048_000,
        fft_size=2048,
        gain_db=30.0,
        default_duration_s=60.0,
        default_interval_s=5.0,
        allow_internal_bias_tee=False,
        hardware_chain=(
            "DirecTV Ku dish -> Legacy Twin LNB -> External 13/18 V Bias-Tee -> RTL-SDR Blog V4"
        ),
        bias_tee_block_reason="External 13/18 V LNB bias-tee chain; do not energize SDR internal bias-tee",
    ),
}


def get_preset(name: str) -> CapturePreset:
    """Return a capture preset by name or raise KeyError with valid options."""
    if name not in PRESETS:
        available = ", ".join(sorted(PRESETS))
        raise KeyError(f"Unknown preset '{name}'. Available presets: {available}")
    return PRESETS[name]
