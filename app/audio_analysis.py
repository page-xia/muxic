"""Bounded background analysis for per-track EBU R128 normalization."""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import db

TARGET_LUFS = -14.0
TRUE_PEAK_LIMIT_DBTP = -1.0
ANALYSIS_VERSION = "ffmpeg-loudnorm-v1"
ANALYSIS_TIMEOUT_SECONDS = 600
MAX_QUEUED = 8
_JSON_BLOCK = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="r128")
_lock = threading.Lock()
_pending = set()
_waiting_for_cache = set()
_failed_until = {}


def ffmpeg_path():
    configured = os.environ.get("FFMPEG_BIN")
    if configured:
        return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as err:
        raise FileNotFoundError("ffmpeg is not installed") from err


def ffmpeg_available():
    try:
        ffmpeg_path()
        return True
    except FileNotFoundError:
        return False


def parse_loudnorm_output(stderr: str):
    blocks = list(_JSON_BLOCK.finditer(stderr or ""))
    for match in reversed(blocks):
        try:
            result = json.loads(match.group(0))
            integrated = float(result["input_i"])
            true_peak = float(result["input_tp"])
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
        if math.isfinite(integrated) and math.isfinite(true_peak):
            return {"integrated_lufs": integrated, "true_peak_db": true_peak}
    raise ValueError("ffmpeg did not return finite R128 measurements")


def calculate_gain_db(integrated_lufs: float, true_peak_db: float,
                      target_lufs: float = TARGET_LUFS,
                      peak_limit_db: float = TRUE_PEAK_LIMIT_DBTP):
    values = (integrated_lufs, true_peak_db, target_lufs, peak_limit_db)
    if not all(math.isfinite(float(value)) for value in values):
        raise ValueError("R128 measurements and targets must be finite")
    loudness_gain = float(target_lufs) - float(integrated_lufs)
    peak_limited_gain = float(peak_limit_db) - float(true_peak_db)
    return min(loudness_gain, peak_limited_gain)


def measure_file(path: Path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise FileNotFoundError(path)
    command = [
        ffmpeg_path(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-threads", "1", "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-af", f"loudnorm=I={TARGET_LUFS}:TP={TRUE_PEAK_LIMIT_DBTP}:LRA=11:print_format=json",
        "-f", "null", "-",
    ]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=ANALYSIS_TIMEOUT_SECONDS, check=False)
    if result.returncode:
        raise RuntimeError(f"ffmpeg loudnorm failed ({result.returncode})")
    measured = parse_loudnorm_output(result.stderr)
    measured["gain_db"] = calculate_gain_db(measured["integrated_lufs"], measured["true_peak_db"])
    measured["target_lufs"] = TARGET_LUFS
    measured["peak_limit_db"] = TRUE_PEAK_LIMIT_DBTP
    measured["algorithm"] = ANALYSIS_VERSION
    return measured


def _queue(sid: str, path: Path):
    _pending.add(sid)
    _executor.submit(_run_analysis, sid, Path(path))


def request_analysis(sid: str, path=None):
    if not re.fullmatch(r"[0-9a-f]{16}", sid or ""):
        raise ValueError("invalid audio id")
    existing = db.get_audio_metric(sid)
    if existing:
        return "ready", existing
    now = time.time()
    with _lock:
        if sid in _pending or sid in _waiting_for_cache:
            return "pending", None
        if _failed_until.get(sid, 0) > now:
            return "unavailable", None
        if len(_pending) + len(_waiting_for_cache) >= MAX_QUEUED:
            return "busy", None
        if path and Path(path).is_file():
            _queue(sid, path)
        else:
            _waiting_for_cache.add(sid)
    return "pending", None


def on_audio_cached(sid: str, path: Path):
    with _lock:
        if sid not in _waiting_for_cache:
            return
        _waiting_for_cache.discard(sid)
        if not Path(path).is_file():
            _failed_until[sid] = time.time() + 900
            return
        _queue(sid, path)


def _run_analysis(sid: str, path: Path):
    try:
        measured = measure_file(path)
        db.set_audio_metric(
            sid, measured["integrated_lufs"], measured["true_peak_db"],
            measured["gain_db"], time.time(),
        )
        print(f"[r128] {sid} {measured['integrated_lufs']:.2f} LUFS, "
              f"{measured['true_peak_db']:.2f} dBTP", flush=True)
    except Exception as err:
        with _lock:
            _failed_until[sid] = time.time() + 900
        print(f"[r128] {sid} analysis failed: {type(err).__name__}", flush=True)
    finally:
        with _lock:
            _pending.discard(sid)
