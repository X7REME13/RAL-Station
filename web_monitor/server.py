#!/usr/bin/env python3
"""Offline file-based web viewer for raw rtl_sdr .cu8 captures.

Never touches SDR hardware (zero USB contention). Browse saved .cu8 files in
one or more directories and inspect either:
  - Single observation over time (power trend, waterfall, average spectrum)
  - Two-observation comparison (overlay, B/A ratio, Y-factor, excess or Kelvin)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

import numpy as np

WEB_DIR = Path(__file__).resolve().parent
REPO_ROOT = WEB_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plotters.plot_compare import integrate_cu8  # noqa: E402
from plotters.plot_over_time import process_cu8_over_time  # noqa: E402
from sdr_capture.dsp import compute_on_off_calibration, frequency_axis_hz  # noqa: E402
from sdr_capture.monitor import downsample_linear_psd, downsample_linear_psd_2d  # noqa: E402

INDEX_HTML_PATH = WEB_DIR / "index.html"
DISPLAY_BINS = 256
MAX_WF_ROWS = 64


class FileViewerApp:
    """Serves saved .cu8 file listings and on-demand spectral analysis payloads."""

    def __init__(self, watch_dirs: list[Path]) -> None:
        self.watch_dirs = [d.resolve() for d in watch_dirs]
        self.index_html = INDEX_HTML_PATH.read_bytes()

    def _is_allowed_path(self, candidate: Path) -> bool:
        resolved = candidate.resolve()
        for root in self.watch_dirs:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def resolve_cu8(self, raw_path: str) -> Path:
        if not raw_path:
            raise ValueError("Missing file path.")
        path = Path(raw_path).resolve()
        if not self._is_allowed_path(path):
            raise ValueError("File path is outside allowed watch directories.")
        if not path.is_file() or path.suffix.lower() != ".cu8":
            raise FileNotFoundError(f".cu8 file not found: {raw_path}")
        return path

    def list_files(self, sample_rate_hz: int = 2_048_000) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        seen: set[Path] = set()
        bytes_per_s = float(sample_rate_hz * 2)
        for root in self.watch_dirs:
            if not root.is_dir():
                continue
            for p in root.rglob("*.cu8"):
                if not p.is_file():
                    continue
                rp = p.resolve()
                if rp in seen:
                    continue
                seen.add(rp)
                st = rp.stat()
                mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                )
                items.append(
                    {
                        "path": str(rp),
                        "name": rp.name,
                        "rel": str(rp.relative_to(root)),
                        "size_mb": round(st.st_size / (1024 * 1024), 2),
                        "est_duration_s": round(st.st_size / bytes_per_s, 1),
                        "mtime_utc": mtime_iso,
                        "mtime_ts": st.st_mtime,
                    }
                )
        items.sort(key=lambda x: float(x["mtime_ts"]), reverse=True)
        return items

    def analyze_single(
        self,
        raw_path: str,
        freq_mhz: float,
        sample_rate_hz: int,
        fft_size: int,
        interval_s: float,
    ) -> dict[str, object]:
        cu8_path = self.resolve_cu8(raw_path)
        res = process_cu8_over_time(
            cu8_path=cu8_path,
            center_freq_hz=int(round(freq_mhz * 1e6)),
            sample_rate_hz=sample_rate_hz,
            fft_size=fft_size,
            interval_s=interval_s,
            window_name="hann",
            remove_dc=True,
        )
        freqs_mhz = np.asarray(res["freqs_mhz"], dtype=np.float64)
        avg_lin = np.asarray(res["avg_linear"], dtype=np.float64)
        avg_db = np.asarray(res["avg_db"], dtype=np.float64)
        wf_mat = np.asarray(res["waterfall_linear"], dtype=np.float64)
        times_s = np.asarray(res["times_s"], dtype=np.float64)
        power_db = np.asarray(res["power_db"], dtype=np.float64)

        spec_bin_lin = downsample_linear_psd(avg_lin, DISPLAY_BINS)
        spec_bin_db = 10.0 * np.log10(np.maximum(spec_bin_lin, 1e-30))

        wf_rows_out: list[list[float]] = []
        if wf_mat.ndim == 2 and wf_mat.shape[0] > 0:
            if wf_mat.shape[0] > MAX_WF_ROWS:
                idx = np.linspace(0, wf_mat.shape[0] - 1, MAX_WF_ROWS, dtype=np.intp)
                wf_mat = wf_mat[idx]
            wf_binned = downsample_linear_psd_2d(wf_mat, DISPLAY_BINS)
            wf_db = 10.0 * np.log10(np.maximum(wf_binned, 1e-30))
            wf_rows_out = [[round(float(v), 1) for v in row] for row in wf_db]

        peak_i = int(np.argmax(avg_db))
        drift_db = float(power_db[-1] - power_db[0]) if power_db.size >= 2 else 0.0
        return {
            "mode": "single",
            "name": cu8_path.name,
            "freq_start_mhz": round(float(freqs_mhz[0]), 4),
            "freq_end_mhz": round(float(freqs_mhz[-1]), 4),
            "duration_s": round(float(res["duration_s"]), 2),
            "frames": int(res["frames"]),
            "clip_pct": round(float(res["clip_pct"]), 4),
            "floor_db": round(float(np.median(avg_db)), 2),
            "peak_db": round(float(avg_db[peak_i]), 2),
            "peak_mhz": round(float(freqs_mhz[peak_i]), 4),
            "drift_db": round(drift_db, 2),
            "psd_db": [round(float(v), 2) for v in spec_bin_db],
            "times_s": [round(float(v), 2) for v in times_s],
            "power_db": [round(float(v), 2) for v in power_db],
            "wf_rows": wf_rows_out,
        }

    def analyze_compare(
        self,
        raw_a: str,
        raw_b: str,
        freq_mhz: float,
        sample_rate_hz: int,
        fft_size: int,
        t_ref_k: float | None,
    ) -> dict[str, object]:
        path_a = self.resolve_cu8(raw_a)
        path_b = self.resolve_cu8(raw_b)
        lin_a, db_a, dur_a, clip_a, frm_a = integrate_cu8(path_a, sample_rate_hz, fft_size)
        lin_b, db_b, dur_b, clip_b, frm_b = integrate_cu8(path_b, sample_rate_hz, fft_size)

        freqs_mhz = frequency_axis_hz(int(round(freq_mhz * 1e6)), sample_rate_hz, fft_size) / 1e6
        cal = compute_on_off_calibration(lin_b, lin_a, t_ref_k=t_ref_k)
        ratio_lin = np.asarray(cal["ratio_linear"], dtype=np.float64)
        cal_db = np.asarray(cal["calibrated_db"], dtype=np.float64)
        excess_pct = np.asarray(cal["excess_linear"], dtype=np.float64) * 100.0
        t_ant_k = np.asarray(cal["t_ant_k"], dtype=np.float64) if cal["t_ant_k"] is not None else None

        bin_a_db = 10.0 * np.log10(np.maximum(downsample_linear_psd(lin_a, DISPLAY_BINS), 1e-30))
        bin_b_db = 10.0 * np.log10(np.maximum(downsample_linear_psd(lin_b, DISPLAY_BINS), 1e-30))
        bin_ratio = downsample_linear_psd(ratio_lin, DISPLAY_BINS)
        bin_ratio_db = 10.0 * np.log10(np.maximum(bin_ratio, 1e-30))
        bin_excess_pct = (bin_ratio - 1.0) * 100.0
        bin_t_ant = (t_ref_k * (bin_ratio - 1.0)) if t_ref_k is not None else None

        y_med = float(np.median(ratio_lin))
        med_delta_db = 10.0 * np.log10(max(y_med, 1e-30))
        peak_i = int(np.argmax(cal_db))

        est_t_rx = None
        est_t_sys = None
        if y_med > 1.01 and t_ref_k is None:
            est_t_rx = round((290.0 - y_med * 15.0) / (y_med - 1.0), 0)
            est_t_sys = round(est_t_rx + 15.0, 0)

        return {
            "mode": "compare",
            "name_a": path_a.name,
            "name_b": path_b.name,
            "dur_a": round(dur_a, 2),
            "dur_b": round(dur_b, 2),
            "frm_a": frm_a,
            "frm_b": frm_b,
            "clip_a": round(clip_a, 4),
            "clip_b": round(clip_b, 4),
            "freq_start_mhz": round(float(freqs_mhz[0]), 4),
            "freq_end_mhz": round(float(freqs_mhz[-1]), 4),
            "y_factor": round(y_med, 4),
            "med_delta_db": round(med_delta_db, 2),
            "med_excess_pct": round(float(np.median(excess_pct)), 2),
            "peak_delta_db": round(float(cal_db[peak_i]), 2),
            "peak_mhz": round(float(freqs_mhz[peak_i]), 4),
            "est_t_rx_k": est_t_rx,
            "est_t_sys_k": est_t_sys,
            "t_ref_k": t_ref_k,
            "db_a": [round(float(v), 2) for v in bin_a_db],
            "db_b": [round(float(v), 2) for v in bin_b_db],
            "ratio_db": [round(float(v), 2) for v in bin_ratio_db],
            "excess_vals": [
                round(float(v), 2) for v in (bin_t_ant if bin_t_ant is not None else bin_excess_pct)
            ],
            "excess_unit": "K" if bin_t_ant is not None else "%",
        }


def make_handler(app: FileViewerApp) -> type[BaseHTTPRequestHandler]:
    class ViewerHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_json(self, code: int, data: dict[str, object]) -> None:
            body = json.dumps(data, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path in ("/", "/index.html"):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(app.index_html)))
                self.end_headers()
                self.wfile.write(app.index_html)
                return

            if parsed.path == "/api/files":
                sr = int(qs.get("sample_rate", ["2048000"])[0])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "dirs": [str(d) for d in app.watch_dirs],
                        "files": app.list_files(sample_rate_hz=sr),
                    },
                )
                return

            try:
                if parsed.path == "/api/single":
                    raw_path = qs.get("path", [""])[0]
                    freq_mhz = float(qs.get("freq_mhz", ["610"])[0])
                    sr = int(qs.get("sample_rate", ["2048000"])[0])
                    fft_size = int(qs.get("fft_size", ["2048"])[0])
                    interval_s = float(qs.get("interval", ["1.0"])[0])
                    payload = app.analyze_single(raw_path, freq_mhz, sr, fft_size, interval_s)
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if parsed.path == "/api/compare":
                    raw_a = qs.get("a", [""])[0]
                    raw_b = qs.get("b", [""])[0]
                    freq_mhz = float(qs.get("freq_mhz", ["610"])[0])
                    sr = int(qs.get("sample_rate", ["2048000"])[0])
                    fft_size = int(qs.get("fft_size", ["2048"])[0])
                    t_ref_raw = qs.get("t_ref", [""])[0].strip()
                    t_ref_k = float(t_ref_raw) if t_ref_raw else None
                    payload = app.analyze_compare(raw_a, raw_b, freq_mhz, sr, fft_size, t_ref_k)
                    self._send_json(HTTPStatus.OK, payload)
                    return
            except (FileNotFoundError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return ViewerHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="web_monitor/server.py",
        description="File-based web viewer for saved rtl_sdr .cu8 captures (no SDR contention).",
    )
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Bind address (default: 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080).")
    parser.add_argument(
        "--dir",
        dest="dirs",
        action="append",
        type=Path,
        default=None,
        help="Directory to scan for .cu8 files (repeatable; defaults to ., captures, test_out).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.dirs:
        watch_dirs = args.dirs
    else:
        watch_dirs = [REPO_ROOT, REPO_ROOT / "captures", REPO_ROOT / "test_out"]

    app = FileViewerApp(watch_dirs)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"RAL-Station File Viewer running at http://{args.host}:{args.port}/")
    print(f"  Watching .cu8 files in: {', '.join(str(d) for d in app.watch_dirs)}")
    print("  Does NOT touch the SDR dongle — safe to run alongside plain rtl_sdr captures.")
    print("  Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping web viewer...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
