"""
Host metric history (last 24h).

A background sampler appends one JSON line per sample (default 60s) to
data/metrics.jsonl: {ts, cpu, mem, disk, load, swap}. Lines older than
RETENTION_HOURS are pruned hourly. The Dashboard draws CPU/Mem/Disk.
"""
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import DATA_DIR
from . import system_service

METRICS_FILE = DATA_DIR / "metrics.jsonl"
SAMPLE_INTERVAL = 60  # seconds
RETENTION_HOURS = 25

_lock = threading.Lock()
_thread: Optional[threading.Thread] = None


def _now() -> int:
    return int(time.time())


def sample_now() -> Dict[str, Any]:
    s = system_service.get_stats()
    cpu = s.get("cpu") or {}
    mem = s.get("memory") or {}
    disk = s.get("disk_root") or {}
    swap = s.get("swap") or {}
    point = {
        "ts": _now(),
        "cpu": round(float(cpu.get("percent") or 0), 1),
        "mem": round(float(mem.get("percent") or 0), 1),
        "disk": round(float(disk.get("percent") or 0), 1),
        "swap": round(float(swap.get("percent") or 0), 1) if swap else 0.0,
        "load": round(float((s.get("load") or {}).get("1") or 0), 2),
        "temp": (cpu.get("temp") or {}).get("c") if isinstance(cpu.get("temp"), dict) else None,
    }
    with _lock:
        METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(METRICS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(point) + "\n")
    return point


def _read_points() -> List[Dict[str, Any]]:
    if not METRICS_FILE.exists():
        return []
    points = []
    try:
        for line in METRICS_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                p = json.loads(line)
                if isinstance(p, dict) and "ts" in p:
                    points.append(p)
            except Exception:
                continue
    except Exception:
        return []
    points.sort(key=lambda x: x.get("ts", 0))
    return points


def _prune():
    cutoff = _now() - RETENTION_HOURS * 3600
    points = [p for p in _read_points() if int(p.get("ts", 0)) >= cutoff]
    with _lock:
        METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = METRICS_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for p in points:
                f.write(json.dumps(p) + "\n")
        tmp.replace(METRICS_FILE)


def get_history(hours: int = 24) -> Dict[str, Any]:
    hours = max(1, min(24, int(hours or 24)))
    cutoff = _now() - hours * 3600
    points = [p for p in _read_points() if int(p.get("ts", 0)) >= cutoff]
    return {
        "hours": hours,
        "sample_interval_sec": SAMPLE_INTERVAL,
        "retention_hours": RETENTION_HOURS,
        "points": points,
        "count": len(points),
    }


def _sampler_loop():
    count = 0
    while True:
        try:
            sample_now()
        except Exception:
            pass
        count += 1
        if count % 60 == 0:  # hourly prune
            try:
                _prune()
            except Exception:
                pass
        time.sleep(SAMPLE_INTERVAL)


def start_sampler():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _thread = threading.Thread(target=_sampler_loop, name="metrics-sampler", daemon=True)
    _thread.start()
