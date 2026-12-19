"""
Scheduled restarts.

Schedules are stored in data/schedules.json:
  {id, name, kind: host|container|app|vm, targets: [names...],
   days: [0..6] (JS weekday numbers, 0=Sunday), time: "HH:MM" (server local),
   enabled: bool, last_fired: "YYYY-MM-DD"|null, last_result: str|null}

A background thread checks every 20s and fires due schedules once per day.
Execution is also available manually via run_now().
"""
import json
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import DATA_DIR

SCHEDULES_FILE = DATA_DIR / "schedules.json"
_lock = threading.Lock()
_thread: Optional[threading.Thread] = None

KINDS = ("host", "container", "app", "vm")


def _load() -> List[Dict[str, Any]]:
    if not SCHEDULES_FILE.exists():
        return []
    try:
        data = json.loads(SCHEDULES_FILE.read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(schedules: List[Dict[str, Any]]):
    SCHEDULES_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEDULES_FILE.write_text(json.dumps(schedules, indent=2))


def list_schedules() -> List[Dict[str, Any]]:
    return _load()


def _validate(spec: Dict[str, Any], existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = dict(existing or {})
    kind = str(spec.get("kind", base.get("kind", "host"))).strip().lower()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    days_raw = spec.get("days", base.get("days"))
    if days_raw is None:
        raise ValueError("days is required (list of weekday numbers 0=Sunday..6=Saturday)")
    days = []
    for d in days_raw:
        di = int(d)
        if not (0 <= di <= 6):
            raise ValueError("days must be 0-6 (0=Sunday)")
        if di not in days:
            days.append(di)
    if not days:
        raise ValueError("Select at least one day")
    time_str = str(spec.get("time", base.get("time", "04:00"))).strip()
    if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", time_str):
        raise ValueError("time must be HH:MM (24h)")
    targets = [str(x).strip() for x in (spec.get("targets", base.get("targets")) or []) if str(x).strip()]
    if kind != "host" and not targets:
        raise ValueError("Select at least one target for this kind")
    return {
        "id": base.get("id") or uuid.uuid4().hex,
        "name": str(spec.get("name") or base.get("name") or "schedule").strip() or "schedule",
        "kind": kind,
        "targets": targets if kind != "host" else [],
        "days": sorted(days),
        "time": time_str,
        "enabled": bool(spec.get("enabled", base.get("enabled", True))),
        "last_fired": base.get("last_fired"),
        "last_result": base.get("last_result"),
    }


def create_schedule(spec: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        schedules = _load()
        rule = _validate(spec)
        schedules.append(rule)
        _save(schedules)
    return rule


def update_schedule(schedule_id: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        schedules = _load()
        for i, s in enumerate(schedules):
            if s.get("id") == schedule_id:
                updated = _validate(spec, existing=s)
                schedules[i] = updated
                _save(schedules)
                return updated
    raise FileNotFoundError("Schedule not found")


def delete_schedule(schedule_id: str) -> Dict[str, Any]:
    with _lock:
        schedules = [s for s in _load() if s.get("id") != schedule_id]
        _save(schedules)
    return {"ok": True}


def execute_schedule(schedule: Dict[str, Any]) -> Dict[str, Any]:
    """Run one schedule now. Returns per-target results; never raises."""
    results: List[str] = []
    kind = schedule.get("kind")
    targets = schedule.get("targets") or []
    try:
        if kind == "host":
            from . import system_service
            system_service.power_action("reboot")
            results.append("Host reboot initiated")
        elif kind == "container":
            from . import docker_service
            for t in targets:
                try:
                    docker_service.container_action(t, "restart")
                    results.append(f"container {t}: restarted")
                except Exception as e:
                    results.append(f"container {t}: FAILED ({e})")
        elif kind == "app":
            from . import apps_service
            for t in targets:
                try:
                    apps_service.app_action(t, "restart")
                    results.append(f"app {t}: restarted")
                except Exception as e:
                    results.append(f"app {t}: FAILED ({e})")
        elif kind == "vm":
            from . import vm_service
            for t in targets:
                try:
                    vm_service.vm_action(t, "reboot")
                    results.append(f"vm {t}: rebooted")
                except Exception as e:
                    results.append(f"vm {t}: FAILED ({e})")
        else:
            results.append(f"unknown kind {kind}")
    except Exception as e:
        results.append(f"FAILED: {e}")
    summary = "; ".join(results) if results else "nothing done"
    # persist last run (except host reboot may cut us off right after - still record first)
    with _lock:
        schedules = _load()
        for s in schedules:
            if s.get("id") == schedule.get("id"):
                s["last_fired"] = datetime.now().strftime("%Y-%m-%d")
                s["last_result"] = summary[:500]
        _save(schedules)
    return {"ok": True, "schedule_id": schedule.get("id"), "results": results, "summary": summary}


def _scheduler_loop():
    while True:
        try:
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            js_day = (now.weekday() + 1) % 7  # Mon=0 -> JS Sun=0: Mon=1 ... Sun=0
            hhmm = now.strftime("%H:%M")
            for s in list(_load()):
                if not s.get("enabled"):
                    continue
                if s.get("time") != hhmm:
                    continue
                if js_day not in (s.get("days") or []):
                    continue
                if s.get("last_fired") == today:
                    continue
                execute_schedule(s)
        except Exception:
            pass
        time.sleep(20)


def start_scheduler():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _thread = threading.Thread(target=_scheduler_loop, name="schedule-runner", daemon=True)
    _thread.start()
