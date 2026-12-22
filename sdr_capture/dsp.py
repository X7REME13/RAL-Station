"""Digital signal processing utilities for RTL-SDR cu8 I/Q streams."""

from __future__ import annotations

import math

import numpy as np

HI_REST_FREQ_HZ = 1_420_405_751
SUPPORTED_WINDOWS = ("hann", "hamming", "blackman", "rect")


def make_window(name: str, fft_size: int) -> np.ndarray:
    """Build a 1D float64 analysis window normalized to its raw shape."""
    if fft_size < 1:
        raise ValueError(f"fft_size must be positive, got {fft_size}")

    if name == "hann":
        win = np.hanning(fft_size)
    elif name == "hamming":
        win = np.hamming(fft_size)
    elif name == "blackman":
        win = np.blackman(fft_size)
    elif name == "rect":
        win = np.ones(fft_size, dtype=np.float64)
    else:
        supported = ", ".join(SUPPORTED_WINDOWS)
        raise ValueError(f"Unsupported window '{name}'. Choose from: {supported}")

    return np.asarray(win, dtype=np.float64)


def frequency_axis_hz(
    center_freq_hz: int, sample_rate_hz: int, fft_size: int
) -> np.ndarray:
    """Return fftshifted RF bin center frequencies in Hz."""
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if fft_size < 1:
        raise ValueError(f"fft_size must be positive, got {fft_size}")

    baseband = np.fft.fftshift(np.fft.fftfreq(fft_size, d=1.0 / sample_rate_hz))
    return float(center_freq_hz) + baseband


def cu8_to_complex(raw_bytes: bytes) -> tuple[np.ndarray, int, int]:
    """Convert interleaved RTL-SDR uint8 I/Q bytes to normalized complex64 samples.

    Returns (samples, clipped_u8_count, total_u8_values).
    """
    usable_bytes = len(raw_bytes) - (len(raw_bytes) % 2)
    if usable_bytes == 0:
        return np.empty(0, dtype=np.complex64), 0, 0

    u8 = np.frombuffer(raw_bytes, dtype=np.uint8, count=usable_bytes)
    clipped_count = int(np.count_nonzero((u8 == 0) | (u8 == 255)))
    total_u8_values = int(u8.size)

    # Scale centered around 127.5 into [-1, 1] without widening to complex128.
    scaled = (u8.astype(np.float32) - np.float32(127.5)) * np.float32(1.0 / 127.5)
    samples = np.empty(total_u8_values // 2, dtype=np.complex64)
    samples.real = scaled[0::2]
    samples.imag = scaled[1::2]
    return samples, clipped_count, total_u8_values


def compute_batch_psd(
    samples: np.ndarray,
    fft_size: int,
    sample_rate_hz: int,
    window: np.ndarray,
    remove_dc: bool = True,
) -> tuple[np.ndarray, float, int]:
    """Accumulate unshifted linear PSD and time-domain power over a batch of FFT frames.

    Returns (psd_sum_unshifted, total_power_sum, n_frames).
    """
    if fft_size < 1:
        raise ValueError(f"fft_size must be positive, got {fft_size}")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if window.shape != (fft_size,):
        raise ValueError(f"window shape {window.shape} does not match fft_size {fft_size}")
    if samples.size < fft_size:
        raise ValueError(
            f"Need at least {fft_size} complex samples, got {samples.size}"
        )

    n_frames = samples.size // fft_size
    frames = samples[: n_frames * fft_size].reshape(n_frames, fft_size)

    if remove_dc:
        # Remove per-frame I/Q DC bias caused by ADC offset and LO leakage.
        frames = frames - np.mean(frames, axis=1, keepdims=True)

    power_sum = float(
        np.sum(
            frames.real * frames.real + frames.imag * frames.imag,
            dtype=np.float64,
        )
        / fft_size
    )

    # Keep complex64 FFT inputs single-precision when possible to halve memory bandwidth,
    # while still accumulating power and Parseval normalization strictly in float64.
    win_mul = (
        window.astype(np.float32, copy=False)
        if frames.dtype == np.complex64
        else window
    )
    windowed = frames * win_mul[np.newaxis, :]
    spec = np.fft.fft(windowed, axis=1)

    # Normalize by sample_rate * sum(w^2) so integrating across df recovers mean square power.
    win_norm = float(sample_rate_hz) * float(np.sum(window * window, dtype=np.float64))
    psd_sum = (
        np.sum(spec.real * spec.real + spec.imag * spec.imag, axis=0, dtype=np.float64)
        / win_norm
    )
    return psd_sum, power_sum, n_frames


def finalize_psd(
    psd_sum_unshifted: np.ndarray, frame_count: int
) -> tuple[np.ndarray, np.ndarray]:
    """Average accumulated PSD bins, apply fftshift, and compute dB values."""
    if frame_count < 1:
        raise ValueError(f"frame_count must be positive, got {frame_count}")

    psd_linear = np.fft.fftshift(psd_sum_unshifted / float(frame_count))
    psd_db = 10.0 * np.log10(np.maximum(psd_linear, 1e-30))
    return psd_linear, psd_db


def compute_on_off_calibration(
    on_psd_linear: np.ndarray,
    off_psd_linear: np.ndarray,
    t_ref_k: float | None = None,
) -> dict[str, np.ndarray | None]:
    """Compute ON/OFF bandpass-divided ratio, dB gain-flattened spectrum, excess, and optional Kelvin scale."""
    on_arr = np.asarray(on_psd_linear, dtype=np.float64)
    off_arr = np.asarray(off_psd_linear, dtype=np.float64)
    if on_arr.shape != off_arr.shape:
        raise ValueError(
            f"ON/OFF spectrum shape mismatch: {on_arr.shape} vs {off_arr.shape}"
        )

    if t_ref_k is not None:
        t_ref_val = float(t_ref_k)
        if not math.isfinite(t_ref_val) or t_ref_val <= 0.0:
            raise ValueError(f"t_ref_k must be finite and positive, got {t_ref_k}")
    else:
        t_ref_val = None

    denom = np.maximum(off_arr, 1e-30)
    ratio_linear = on_arr / denom
    calibrated_db = 10.0 * np.log10(np.maximum(ratio_linear, 1e-30))
    excess_linear = (on_arr - off_arr) / denom
    t_ant_k = t_ref_val * excess_linear if t_ref_val is not None else None
    return {
        "ratio_linear": ratio_linear,
        "calibrated_db": calibrated_db,
        "excess_linear": excess_linear,
        "t_ant_k": t_ant_k,
    }


class RunningSpectrumIntegrator:
    """Streaming linear PSD integrator with sub-integration waterfall tracking."""

    def __init__(
        self,
        center_freq_hz: int,
        sample_rate_hz: int,
        fft_size: int,
        window_name: str = "hann",
        remove_dc: bool = True,
        interval_frames: int = 1,
    ) -> None:
        if interval_frames < 1:
            raise ValueError(f"interval_frames must be >= 1, got {interval_frames}")

        self.center_freq_hz = center_freq_hz
        self.sample_rate_hz = sample_rate_hz
        self.fft_size = fft_size
        self.window_name = window_name
        self.remove_dc = remove_dc
        self.interval_frames = interval_frames

        self.window = make_window(window_name, fft_size)
        self.psd_sum = np.zeros(fft_size, dtype=np.float64)
        self.frame_count = 0
        self.clipped_values = 0
        self.total_u8_values = 0

        self._sub_psd_sum = np.zeros(fft_size, dtype=np.float64)
        self._sub_power_sum = 0.0
        self._sub_frame_count = 0
        self._leftover_samples = np.empty(0, dtype=np.complex64)

        self._waterfall_rows: list[np.ndarray] = []
        self._waterfall_timestamps: list[str] = []
        self._total_power_series: list[float] = []

    def _emit_sub_interval(self, timestamp_utc: str) -> None:
        row_linear = np.fft.fftshift(self._sub_psd_sum / float(self._sub_frame_count))
        self._waterfall_rows.append(row_linear)
        self._waterfall_timestamps.append(timestamp_utc)
        self._total_power_series.append(
            self._sub_power_sum / float(self._sub_frame_count)
        )
        self._sub_psd_sum.fill(0.0)
        self._sub_power_sum = 0.0
        self._sub_frame_count = 0

    def add_raw_cu8(self, raw_bytes: bytes, timestamp_utc: str) -> None:
        """Ingest raw cu8 bytes and advance global and sub-interval accumulators."""
        samples, clipped, total_u8 = cu8_to_complex(raw_bytes)
        self.clipped_values += clipped
        self.total_u8_values += total_u8

        if self._leftover_samples.size > 0:
            samples = np.concatenate((self._leftover_samples, samples))

        n_complete_frames = samples.size // self.fft_size
        usable_count = n_complete_frames * self.fft_size
        self._leftover_samples = samples[usable_count:]

        if n_complete_frames == 0:
            return

        usable_samples = samples[:usable_count]
        frame_cursor = 0
        while frame_cursor < n_complete_frames:
            frames_needed = self.interval_frames - self._sub_frame_count
            chunk_frames = min(frames_needed, n_complete_frames - frame_cursor)
            start_idx = frame_cursor * self.fft_size
            end_idx = (frame_cursor + chunk_frames) * self.fft_size

            batch_psd_sum, batch_power_sum, actual_frames = compute_batch_psd(
                usable_samples[start_idx:end_idx],
                fft_size=self.fft_size,
                sample_rate_hz=self.sample_rate_hz,
                window=self.window,
                remove_dc=self.remove_dc,
            )

            self.psd_sum += batch_psd_sum
            self.frame_count += actual_frames
            self._sub_psd_sum += batch_psd_sum
            self._sub_power_sum += batch_power_sum
            self._sub_frame_count += actual_frames

            if self._sub_frame_count >= self.interval_frames:
                self._emit_sub_interval(timestamp_utc)

            frame_cursor += chunk_frames

    def flush_partial_interval(self, timestamp_utc: str) -> None:
        """Commit any partial sub-integration remaining at end of capture."""
        if self._sub_frame_count > 0:
            self._emit_sub_interval(timestamp_utc)

    def finalize(self) -> dict[str, object]:
        """Compute final calibrated frequency grid, PSD arrays, and radiometer stats."""
        if self.frame_count < 1:
            raise RuntimeError("No complete FFT frames were captured.")

        freqs_hz = frequency_axis_hz(
            self.center_freq_hz, self.sample_rate_hz, self.fft_size
        )
        psd_linear, psd_db = finalize_psd(self.psd_sum, self.frame_count)

        if self._waterfall_rows:
            waterfall_linear = np.vstack(self._waterfall_rows).astype(np.float64)
        else:
            waterfall_linear = np.empty((0, self.fft_size), dtype=np.float64)

        total_power_series = np.asarray(self._total_power_series, dtype=np.float64)
        clip_fraction = (
            float(self.clipped_values) / float(self.total_u8_values)
            if self.total_u8_values > 0
            else 0.0
        )
        effective_integration_s = (
            float(self.frame_count * self.fft_size) / float(self.sample_rate_hz)
        )
        radiometer_sigma_rel = 1.0 / math.sqrt(float(self.frame_count))

        return {
            "freqs_hz": freqs_hz,
            "psd_linear": psd_linear,
            "psd_db": psd_db,
            "waterfall_linear": waterfall_linear,
            "waterfall_timestamps": list(self._waterfall_timestamps),
            "total_power_series": total_power_series,
            "frame_count": self.frame_count,
            "clip_fraction": clip_fraction,
            "effective_integration_s": effective_integration_s,
            "radiometer_sigma_rel": radiometer_sigma_rel,
        }


def generate_synthetic_cu8(
    num_samples: int,
    sample_rate_hz: int,
    center_freq_hz: int,
    rng: np.random.Generator,
    fft_size: int = 2048,
    include_signal: bool = True,
) -> bytes:
    """Synthesize realistic RTL-SDR cu8 radiometer noise plus optional H I or bench feature."""
    if num_samples < 1:
        return b""

    n_blocks = math.ceil(num_samples / fft_size)
    freq_offsets = np.fft.fftfreq(fft_size, d=1.0 / sample_rate_hz)

    # Gentle receiver bandpass roll-off across the Nyquist bandwidth.
    norm_freq = 2.0 * freq_offsets / float(sample_rate_hz)
    envelope = np.maximum(0.4, 1.0 - 0.25 * (norm_freq ** 2))

    # Inject a simulated H I line when 1420.406 MHz falls comfortably in passband;
    # otherwise inject a narrowband test feature at +150 kHz for non-L-band bench presets.
    if include_signal:
        hi_offset_hz = float(HI_REST_FREQ_HZ - center_freq_hz)
        if abs(hi_offset_hz) <= 0.45 * sample_rate_hz:
            line_sigma_hz = 45_000.0
            line_excess = 0.35
            envelope += line_excess * np.exp(
                -0.5 * ((freq_offsets - hi_offset_hz) / line_sigma_hz) ** 2
            )
        elif not (1_350_000_000 <= center_freq_hz <= 1_500_000_000):
            bench_sigma_hz = 8_000.0
            bench_excess = 2.5
            envelope += bench_excess * np.exp(
                -0.5 * ((freq_offsets - 150_000.0) / bench_sigma_hz) ** 2
            )

    amp = np.sqrt(envelope / 2.0)[np.newaxis, :]
    spec_noise = (
        rng.standard_normal((n_blocks, fft_size))
        + 1j * rng.standard_normal((n_blocks, fft_size))
    ) * amp

    # Scale ifft by sqrt(fft_size) so time-domain RMS stays independent of fft_size.
    time_blocks = np.fft.ifft(spec_noise, axis=1) * math.sqrt(float(fft_size))
    samples = time_blocks.reshape(-1)[:num_samples]

    # Set nominal RMS around ~0.18 full-scale plus tiny DC offset to exercise DC removal.
    samples = samples * 0.18 + (0.02 + 0.01j)

    interleaved = np.empty(num_samples * 2, dtype=np.float64)
    interleaved[0::2] = np.clip(samples.real, -0.99, 0.99)
    interleaved[1::2] = np.clip(samples.imag, -0.99, 0.99)
    u8 = np.rint(interleaved * 127.5 + 127.5).astype(np.uint8)
    return u8.tobytes()
