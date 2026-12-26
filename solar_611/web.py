#!/usr/bin/env python3
"""Read-only local-network web dashboard for rtl_power CSV files (611 MHz solar).

Strictly GET-only: never touches the USB SDR and never writes to CSV files.
Monitors rtl_power liveness, CSV freshness, Raspberry Pi voltage/temperature,
and disk space so capture stays a single native `rtl_power` command.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import shutil
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlparse

import numpy as np

SOLAR_DIR = Path(__file__).resolve().parent
REPO_ROOT = SOLAR_DIR.parent
INDEX_HTML_PATH = SOLAR_DIR / "index.html"
DEFAULT_WF_ROWS = 60
MAX_WF_BINS = 256


def _remove_dc_spike(vals: np.ndarray, half_width: int = 1) -> np.ndarray:
    """Interpolate across the center DC bin (+/- half_width) of an rtl_power hop.

    With a Hamming window, the RTL2832U DC offset spreads into exactly 3 bins
    centered at N // 2. Replacing them with linear interpolation between the
    adjacent clean bins removes the +6 dB artifact without altering the CSV.
    """
    n = vals.size
    c = n // 2
    lo = c - half_width
    hi = c + half_width
    if n < 16 or lo <= 0 or hi >= n - 1:
        return vals
    out = vals.copy()
    left = float(out[lo - 1])
    right = float(out[hi + 1])
    span = (hi - lo) + 2
    for idx in range(lo, hi + 1):
        frac = (idx - (lo - 1)) / span
        out[idx] = left + frac * (right - left)
    return out


def _downsample_bins(arr: np.ndarray, max_bins: int = MAX_WF_BINS) -> np.ndarray:
    """Downsample 1D dB array to at most max_bins via block-mean for fast rendering."""
    n = arr.size
    if n <= max_bins:
        return arr
    edges = np.linspace(0, n, max_bins + 1, dtype=np.intp)
    out = np.empty(max_bins, dtype=np.float64)
    for i in range(max_bins):
        a, b = int(edges[i]), int(edges[i + 1])
        out[i] = float(np.mean(arr[a:b])) if b > a else float(arr[a])
    return out


def _parse_rtl_power_line(line: str) -> tuple[str, float, float, float, float, np.ndarray] | None:
    """Parse one rtl_power CSV line -> (ts_str, epoch, hz_low, hz_high, hz_step, db_vals)."""
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 7:
        return None
    date_s, time_s = parts[0], parts[1]
    if not date_s or date_s[0].isalpha():
        return None
    try:
        dt = datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M:%S")
        hz_low = float(parts[2])
        hz_high = float(parts[3])
        hz_step = float(parts[4])
        vals = np.array([float(x) for x in parts[6:] if x], dtype=np.float64)
    except ValueError:
        return None
    if vals.size == 0 or not np.all(np.isfinite(vals)):
        vals = vals[np.isfinite(vals)]
        if vals.size == 0:
            return None
    return (f"{date_s} {time_s}", dt.timestamp(), hz_low, hz_high, hz_step, vals)


def _summarize_spectrum(
    ts_str: str,
    epoch: float,
    t0_epoch: float,
    hz_low: float,
    hz_high: float,
    bins_db: np.ndarray,
) -> tuple[dict[str, object], list[float]]:
    """Compute continuum metrics (RFI-robust median, trimmed mean, linear mean, peak)."""
    med_db = float(np.median(bins_db))

    # Trimmed linear mean (10th-90th percentile) suppresses narrowband RFI spikes.
    p10, p90 = np.percentile(bins_db, [10.0, 90.0])
    mid = bins_db[(bins_db >= p10) & (bins_db <= p90)]
    if mid.size == 0:
        mid = bins_db
    trim_lin = float(np.mean(np.power(10.0, mid / 10.0)))
    trim_db = 10.0 * math.log10(max(trim_lin, 1e-30))

    raw_lin = float(np.mean(np.power(10.0, bins_db / 10.0)))
    raw_db = 10.0 * math.log10(max(raw_lin, 1e-30))

    peak_idx = int(np.argmax(bins_db))
    peak_db = float(bins_db[peak_idx])
    frac = peak_idx / max(bins_db.size - 1, 1)
    peak_mhz = (hz_low + frac * (hz_high - hz_low)) / 1e6

    point = {
        "t": round(max(0.0, epoch - t0_epoch), 1),
        "ts": ts_str,
        "med": round(med_db, 3),
        "trim": round(trim_db, 3),
        "raw": round(raw_db, 3),
        "peak": round(peak_db, 2),
        "peak_mhz": round(peak_mhz, 4),
    }
    wf_row = [round(float(v), 1) for v in _downsample_bins(bins_db, MAX_WF_BINS)]
    return point, wf_row


class RtlPowerCsvCache:
    """Incremental parser and cache for a single rtl_power CSV file."""

    def __init__(self, path: Path, dc_filter: bool = True) -> None:
        self.path = path
        self.dc_filter = dc_filter
        self.offset: int = 0
        self.size: int = -1
        self.mtime_ns: int = -1
        self.t0_epoch: float | None = None
        self.hz_low: float = 0.0
        self.hz_high: float = 0.0
        self.hz_step: float = 0.0
        self.num_bins: int = 0
        self.points: list[dict[str, object]] = []
        self.wf_rows: list[list[float]] = []
        self.latest_psd: list[float] = []
        self.interval_s: float = 10.0
        self._pending_ts: str | None = None
        self._pending_epoch: float = 0.0
        self._pending_segments: list[tuple[float, float, float, np.ndarray]] = []
        self._remainder: str = ""

    def _reset(self) -> None:
        self.offset = 0
        self.t0_epoch = None
        self.hz_low = 0.0
        self.hz_high = 0.0
        self.hz_step = 0.0
        self.num_bins = 0
        self.points = []
        self.wf_rows = []
        self.latest_psd = []
        self.interval_s = 10.0
        self._pending_ts = None
        self._pending_epoch = 0.0
        self._pending_segments = []
        self._remainder = ""

    def _flush_pending(self) -> None:
        if not self._pending_ts or not self._pending_segments:
            return
        segs = sorted(self._pending_segments, key=lambda s: s[0])
        hz_low = segs[0][0]
        hz_high = segs[-1][1]
        hz_step = segs[0][2]
        if self.dc_filter:
            bins = np.concatenate([_remove_dc_spike(s[3]) for s in segs])
        else:
            bins = np.concatenate([s[3] for s in segs])
        if self.t0_epoch is None:
            self.t0_epoch = self._pending_epoch
        pt, wf_row = _summarize_spectrum(
            self._pending_ts,
            self._pending_epoch,
            self.t0_epoch,
            hz_low,
            hz_high,
            bins,
        )
        self.hz_low = hz_low
        self.hz_high = hz_high
        self.hz_step = hz_step
        self.num_bins = int(bins.size)
        self.points.append(pt)
        self.wf_rows.append(wf_row)
        if len(self.wf_rows) > 300:
            self.wf_rows = self.wf_rows[-300:]
        self.latest_psd = wf_row
        self._pending_segments = []

    def refresh(self) -> None:
        st = self.path.stat()
        if st.st_size == self.size and st.st_mtime_ns == self.mtime_ns:
            return
        if st.st_size < self.offset:
            self._reset()

        with self.path.open("rb") as handle:
            handle.seek(self.offset)
            chunk = handle.read()
            self.offset = handle.tell()

        text = self._remainder + chunk.decode("utf-8", errors="ignore")
        lines = text.splitlines(keepends=True)
        self._remainder = ""
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._remainder = lines.pop()

        for raw_line in lines:
            parsed = _parse_rtl_power_line(raw_line)
            if parsed is None:
                continue
            ts_str, epoch, hz_low, hz_high, hz_step, vals = parsed
            if self._pending_ts is not None and ts_str != self._pending_ts:
                self._flush_pending()
            self._pending_ts = ts_str
            self._pending_epoch = epoch
            self._pending_segments.append((hz_low, hz_high, hz_step, vals))

        # Commit the latest complete single-sweep row immediately when a line ends.
        # If a multi-hop sweep is still mid-write, the next refresh will merge cleanly.
        if self._pending_ts and self._pending_segments:
            # For single-step 610-612 MHz (1 segment per timestamp), flush immediately.
            if len(self.points) == 0 or len(self._pending_segments) >= 1:
                self._flush_pending()
                self._pending_ts = None

        if len(self.points) >= 2:
            recent = self.points[-min(20, len(self.points)):]
            dts = [
                float(recent[i]["t"]) - float(recent[i - 1]["t"])
                for i in range(1, len(recent))
                if float(recent[i]["t"]) > float(recent[i - 1]["t"])
            ]
            if dts:
                self.interval_s = round(float(np.median(dts)), 1)

        self.size = st.st_size
        self.mtime_ns = st.st_mtime_ns


class SystemHealthProbe:
    """Cached Raspberry Pi + rtl_power process health checker (runs in web server)."""

    def __init__(self, captures_dir: Path) -> None:
        self.captures_dir = captures_dir
        self._lock = threading.Lock()
        self._rpi_ts = 0.0
        self._rpi_cache: dict[str, object] = {"available": False, "badge": "N/D", "severity": ""}
        self._proc_ts = 0.0
        self._proc_running = False

    def get_rpi_health(self) -> dict[str, object]:
        now = time.monotonic()
        with self._lock:
            if now - self._rpi_ts < 5.0:
                return dict(self._rpi_cache)
        vcgencmd = shutil.which("vcgencmd")
        if not vcgencmd:
            res: dict[str, object] = {"available": False, "badge": "N/D", "severity": ""}
        else:
            throttled = 0
            temp_c: float | None = None
            try:
                out = subprocess.check_output(
                    [vcgencmd, "get_throttled"], text=True, timeout=2.0
                ).strip()
                if "=" in out:
                    throttled = int(out.split("=", 1)[1], 16)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
            try:
                out = subprocess.check_output(
                    [vcgencmd, "measure_temp"], text=True, timeout=2.0
                ).strip()
                if "=" in out:
                    temp_c = round(float(out.split("=", 1)[1].replace("'C", "")), 1)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

            undervolt_now = bool(throttled & 0x1)
            throttled_now = bool(throttled & 0x4)
            undervolt_past = bool(throttled & 0x10000)
            throttled_past = bool(throttled & 0x40000)

            if undervolt_now:
                badge, severity = "UNDERVOLT!", "err"
            elif throttled_now:
                badge, severity = "THROTTLED!", "err"
            elif undervolt_past or throttled_past:
                badge, severity = "HIST-UV", "warn"
            else:
                badge, severity = "OK", "ok"

            res = {
                "available": True,
                "throttled_hex": hex(throttled),
                "temp_c": temp_c,
                "badge": badge,
                "severity": severity,
            }
        with self._lock:
            self._rpi_ts = now
            self._rpi_cache = res
            return dict(res)

    def is_rtl_power_running(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if now - self._proc_ts < 2.0:
                return self._proc_running
        running = False
        pgrep = shutil.which("pgrep")
        if pgrep:
            proc = subprocess.run([pgrep, "-x", "rtl_power"], capture_output=True)
            running = proc.returncode == 0
        with self._lock:
            self._proc_ts = now
            self._proc_running = running
        return running

    def get_disk_health(self, csv_size_bytes: int = 0, elapsed_s: float = 0.0) -> dict[str, object]:
        target = self.captures_dir if self.captures_dir.exists() else REPO_ROOT
        usage = shutil.disk_usage(target)
        free_gb = round(usage.free / (1024**3), 2)
        if csv_size_bytes > 10_000 and elapsed_s >= 30.0:
            mb_per_hr = (csv_size_bytes / (1024**2)) / (elapsed_s / 3600.0)
        else:
            mb_per_hr = 1.0
        hours_left = min(9999.0, (usage.free / (1024**2)) / max(mb_per_hr, 0.1))
        return {
            "free_gb": free_gb,
            "mb_per_hr": round(mb_per_hr, 2),
            "hours_left": round(hours_left, 1),
        }


class SolarWebApp:
    """Read-only web application serving rtl_power CSV files."""

    def __init__(self, captures_dir: Path, extra_file: Path | None = None) -> None:
        self.captures_dir = captures_dir.resolve()
        self.extra_file = extra_file.resolve() if extra_file else None
        self.index_html = INDEX_HTML_PATH.read_bytes()
        self.health = SystemHealthProbe(self.captures_dir)
        self._caches: dict[str, RtlPowerCsvCache] = {}
        self._lock = threading.Lock()

    def _discover_csv_paths(self) -> list[Path]:
        paths: list[Path] = []
        seen: set[Path] = set()
        if self.extra_file and self.extra_file.is_file():
            paths.append(self.extra_file)
            seen.add(self.extra_file)
        if self.captures_dir.is_dir():
            for p in self.captures_dir.glob("*.csv"):
                rp = p.resolve()
                if rp.is_file() and rp not in seen:
                    paths.append(rp)
                    seen.add(rp)
            for p in self.captures_dir.glob("*/*.csv"):
                rp = p.resolve()
                if rp.is_file() and rp not in seen and rp.name != "timeseries.csv":
                    paths.append(rp)
                    seen.add(rp)
        paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return paths

    def _label_for_path(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.captures_dir))
        except ValueError:
            return path.name

    def _resolve_file(self, name: str | None) -> Path:
        paths = self._discover_csv_paths()
        if not paths:
            raise FileNotFoundError(f"No rtl_power .csv files found in {self.captures_dir}")
        if not name:
            return paths[0]
        for p in paths:
            if self._label_for_path(p) == name or p.name == name:
                return p
        raise FileNotFoundError(f"CSV file not found: {name}")

    def _get_cache(self, path: Path, dc_filter: bool = True) -> RtlPowerCsvCache:
        key = f"{path}|dc={int(dc_filter)}"
        with self._lock:
            cache = self._caches.get(key)
            if cache is None:
                cache = RtlPowerCsvCache(path, dc_filter=dc_filter)
                self._caches[key] = cache
            cache.refresh()
            return cache

    def list_files(self) -> list[dict[str, object]]:
        now = time.time()
        rtl_running = self.health.is_rtl_power_running()
        out: list[dict[str, object]] = []
        for p in self._discover_csv_paths():
            st = p.stat()
            age_s = max(0.0, now - st.st_mtime)
            active = rtl_running and age_s <= 120.0
            out.append(
                {
                    "name": self._label_for_path(p),
                    "size_kb": round(st.st_size / 1024.0, 1),
                    "age_s": round(age_s, 1),
                    "active": active,
                    "mtime": st.st_mtime,
                }
            )
        return out

    def get_live(
        self,
        name: str | None,
        wf_rows: int = DEFAULT_WF_ROWS,
        dc_filter: bool = True,
    ) -> dict[str, object]:
        path = self._resolve_file(name)
        cache = self._get_cache(path, dc_filter=dc_filter)
        st = path.stat()
        age_s = round(max(0.0, time.time() - st.st_mtime), 1)
        rtl_running = self.health.is_rtl_power_running()
        interval_s = cache.interval_s

        error_msg = ""
        if rtl_running:
            if age_s <= max(25.0, interval_s * 3.0):
                status = "live"
            elif len(cache.points) <= 1 and age_s <= max(60.0, interval_s * 4.0):
                status = "waiting"
            else:
                status = "stale"
                error_msg = (
                    f"rtl_power está corriendo pero el CSV no se actualiza hace {age_s:.0f} s "
                    "(posible corte USB del SDR)."
                )
        else:
            if age_s < 120.0 and len(cache.points) > 0:
                status = "stopped"
                error_msg = (
                    f"rtl_power no está corriendo (última escritura hace {age_s:.0f} s). "
                    "Mostrando datos guardados."
                )
            else:
                status = "stopped"

        last_pt = cache.points[-1] if cache.points else {}
        elapsed_s = float(last_pt.get("t", 0.0)) if last_pt else 0.0
        wf_take = max(1, min(wf_rows, 200))
        wf_slice = cache.wf_rows[-wf_take:] if cache.wf_rows else []
        wf_times = (
            [str(p.get("ts", "")) for p in cache.points[-len(wf_slice):]]
            if wf_slice
            else []
        )

        return {
            "file": self._label_for_path(path),
            "status": status,
            "rtl_power_running": rtl_running,
            "file_age_s": age_s,
            "error": error_msg,
            "meta": {
                "freq_start_mhz": round(cache.hz_low / 1e6, 4),
                "freq_end_mhz": round(cache.hz_high / 1e6, 4),
                "bin_khz": round(cache.hz_step / 1e3, 2),
                "num_bins": cache.num_bins,
                "interval_s": interval_s,
                "size_kb": round(st.st_size / 1024.0, 1),
            },
            "latest": {
                "slice_count": len(cache.points),
                "elapsed_s": elapsed_s,
                "timestamp": last_pt.get("ts", "--"),
                "metrics": last_pt,
                "psd_db": cache.latest_psd,
            },
            "rpi": self.health.get_rpi_health(),
            "disk": self.health.get_disk_health(st.st_size, elapsed_s),
            "wf_rows": wf_slice,
            "wf_times": wf_times,
        }

    def get_history(
        self,
        name: str | None,
        window_s: float = 3600.0,
        max_points: int = 600,
        dc_filter: bool = True,
    ) -> dict[str, object]:
        path = self._resolve_file(name)
        cache = self._get_cache(path, dc_filter=dc_filter)
        pts = cache.points
        total_rows = len(pts)
        if total_rows > 0 and window_s > 0:
            cutoff = float(pts[-1]["t"]) - window_s
            pts = [p for p in pts if float(p["t"]) >= cutoff]
        if len(pts) > max_points and max_points >= 10:
            idx = np.linspace(0, len(pts) - 1, max_points, dtype=np.intp)
            pts = [pts[int(i)] for i in idx]
        return {
            "file": self._label_for_path(path),
            "total_rows": total_rows,
            "points": pts,
        }

    def read_csv_bytes(self, name: str | None) -> tuple[str, bytes]:
        path = self._resolve_file(name)
        return path.name, path.read_bytes()


def make_handler(app: SolarWebApp) -> type[BaseHTTPRequestHandler]:
    class SolarHandler(BaseHTTPRequestHandler):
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
            fname = qs.get("file", [None])[0]

            if parsed.path in ("/", "/index.html"):
                html_bytes = INDEX_HTML_PATH.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if parsed.path == "/api/files":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "files": app.list_files(),
                        "rtl_power_running": app.health.is_rtl_power_running(),
                        "rpi": app.health.get_rpi_health(),
                        "disk": app.health.get_disk_health(),
                    },
                )
                return

            try:
                dc_param = qs.get("dc_filter", ["1"])[0]
                dc_filter = dc_param not in ("0", "false", "False", "no")
                if parsed.path == "/api/live":
                    wf_rows = int(qs.get("wf_rows", [str(DEFAULT_WF_ROWS)])[0])
                    self._send_json(
                        HTTPStatus.OK,
                        app.get_live(fname, wf_rows=wf_rows, dc_filter=dc_filter),
                    )
                    return
                if parsed.path == "/api/history":
                    window_s = float(qs.get("window_s", ["3600"])[0])
                    max_pts = int(qs.get("max_points", ["600"])[0])
                    self._send_json(
                        HTTPStatus.OK,
                        app.get_history(
                            fname, window_s=window_s, max_points=max_pts, dc_filter=dc_filter
                        ),
                    )
                    return
                if parsed.path == "/api/export.csv":
                    dl_name, raw_bytes = app.read_csv_bytes(fname)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{dl_name}"')
                    self.send_header("Content-Length", str(len(raw_bytes)))
                    self.end_headers()
                    self.wfile.write(raw_bytes)
                    return
            except (FileNotFoundError, ValueError) as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return SolarHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="solar_611/web.py",
        description="Read-only local-network web dashboard for rtl_power CSV files.",
    )
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Bind address (default: 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080).")
    parser.add_argument(
        "--captures-dir",
        type=Path,
        default=REPO_ROOT / "captures",
        help="Directory containing rtl_power .csv files (default: captures/).",
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="Optional specific rtl_power .csv file to monitor.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = SolarWebApp(args.captures_dir, extra_file=args.file)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"RAL-Station 611 MHz Solar Web Dashboard -> http://{args.host}:{args.port}/")
    print(f"  Watching rtl_power CSV files in: {app.captures_dir}")
    print("  Strictly read-only (never touches the SDR). Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping web dashboard...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
