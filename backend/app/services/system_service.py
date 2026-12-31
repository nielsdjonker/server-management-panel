import os
import platform
import shutil
import socket
import time
import subprocess
import json
from datetime import datetime, timezone

try:
    import psutil
except Exception:
    psutil = None


def primary_ipv4() -> str:
    """Best-effort LAN IPv4 of this server (used for direct app URLs when
    the app has no proxy host)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return ""


def _cpu_temp():
    if psutil:
        try:
            temps = psutil.sensors_temperatures()
            for name, entries in temps.items():
                for e in entries:
                    if e.current:
                        return {"name": e.label or name, "c": round(e.current, 1)}
        except Exception:
            pass
    try:
        base = "/sys/class/thermal"
        if os.path.isdir(base):
            for tz in sorted(os.listdir(base)):
                tpath = os.path.join(base, tz, "temp")
                if os.path.exists(tpath):
                    val = int(open(tpath).read().strip())
                    if val > 1000:
                        val = val / 1000.0
                    return {"name": tz, "c": round(val, 1)}
    except Exception:
        pass
    return None


def _mem_info():
    if psutil:
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        return (
            {"total": mem.total, "used": mem.used, "available": mem.available, "percent": mem.percent},
            {"total": swap.total, "used": swap.used, "percent": swap.percent},
        )
    # /proc/meminfo fallback
    info = {}
    try:
        for line in open("/proc/meminfo"):
            k, v = line.split(":", 1)
            info[k.strip()] = int(v.strip().split()[0]) * 1024
    except Exception:
        return ({"total": 0, "used": 0, "available": 0, "percent": 0}, {"total": 0, "used": 0, "percent": 0})
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", 0)
    used = total - available
    pct = round((used / total) * 100, 1) if total else 0
    st = info.get("SwapTotal", 0)
    sf = info.get("SwapFree", 0)
    su = st - sf
    sp = round((su / st) * 100, 1) if st else 0
    return ({"total": total, "used": used, "available": available, "percent": pct}, {"total": st, "used": su, "percent": sp})


def _disk_info():
    if psutil:
        disk = psutil.disk_usage("/")
        disks = []
        for p in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(p.mountpoint)
                disks.append({"device": p.device, "mountpoint": p.mountpoint, "fstype": p.fstype,
                               "total": u.total, "used": u.used, "free": u.free, "percent": u.percent})
            except Exception:
                continue
        return ({"total": disk.total, "used": disk.used, "free": disk.free, "percent": disk.percent}, disks)
    total, used, free = shutil.disk_usage("/")
    pct = round((used / total) * 100, 1) if total else 0
    return ({"total": total, "used": used, "free": free, "percent": pct}, [])


def _cpu_info():
    if psutil:
        cpu = psutil.cpu_percent(interval=0.2)
        cpu_per = psutil.cpu_percent(interval=0, percpu=True)
        freq = psutil.cpu_freq()
        return {
            "percent": cpu,
            "per_core": cpu_per,
            "cores": psutil.cpu_count(logical=False) or psutil.cpu_count(),
            "threads": psutil.cpu_count(),
            "freq_mhz": round(freq.current, 1) if freq else None,
            "temp": _cpu_temp(),
        }
    # basic fallback
    cores = os.cpu_count() or 1
    # load-based rough estimate
    try:
        load1 = os.getloadavg()[0]
        pct = min(100, round((load1 / cores) * 100, 1))
    except Exception:
        pct = 0
    return {"percent": pct, "per_core": [], "cores": cores, "threads": cores, "freq_mhz": None, "temp": _cpu_temp()}


def _net_info():
    if psutil:
        net = psutil.net_io_counters()
        return {"bytes_sent": net.bytes_sent, "bytes_recv": net.bytes_recv,
                "packets_sent": net.packets_sent, "packets_recv": net.packets_recv}
    # /proc/net/dev fallback
    rx = tx = 0
    try:
        for line in open("/proc/net/dev").readlines()[2:]:
            parts = line.split(":")
            if len(parts) != 2:
                continue
            nums = parts[1].split()
            if len(nums) >= 9:
                rx += int(nums[0]); tx += int(nums[8])
    except Exception:
        pass
    return {"bytes_sent": tx, "bytes_recv": rx, "packets_sent": 0, "packets_recv": 0}


def _boot_time():
    if psutil:
        return psutil.boot_time()
    try:
        for line in open("/proc/stat"):
            if line.startswith("btime "):
                return float(line.split()[1])
    except Exception:
        pass
    return time.time()


def get_stats():
    mem, swap = _mem_info()
    disk_root, disks = _disk_info()
    boot = _boot_time()
    uptime = time.time() - boot
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "os": f"{platform.system()} {platform.release()}",
        "kernel": platform.release(),
        "arch": platform.machine(),
        "uptime_seconds": int(uptime),
        "boot_time": datetime.fromtimestamp(boot, tz=timezone.utc).isoformat(),
        "load": {"1": load[0], "5": load[1], "15": load[2]},
        "cpu": _cpu_info(),
        "memory": mem,
        "swap": swap,
        "disk_root": disk_root,
        "disks": disks,
        "network": _net_info(),
    }


def list_processes(limit=30):
    if not psutil:
        # fallback using ps
        r = subprocess.run(["ps", "aux", "--sort=-%cpu"], capture_output=True, text=True, timeout=10)
        procs = []
        for line in r.stdout.strip().splitlines()[1:limit+1]:
            parts = line.split(None, 10)
            if len(parts) < 11:
                continue
            procs.append({"pid": parts[1], "name": parts[10].split()[0], "user": parts[0],
                          "cpu": float(parts[2]), "memory": float(parts[3]), "status": "-", "cmd": parts[10][:120]})
        return procs
    procs = []
    for p in psutil.process_iter(["pid", "name", "username", "cpu_percent", "memory_percent", "status", "cmdline"]):
        try:
            info = p.info
            cmd = " ".join(info.get("cmdline") or [])[:120]
            procs.append({
                "pid": info["pid"],
                "name": info.get("name"),
                "user": info.get("username"),
                "cpu": round(info.get("cpu_percent") or 0, 2),
                "memory": round(info.get("memory_percent") or 0, 2),
                "status": info.get("status"),
                "cmd": cmd,
            })
        except Exception:
            continue
    procs.sort(key=lambda x: (x["cpu"], x["memory"]), reverse=True)
    return procs[:limit]


def list_services():
    if not shutil.which("systemctl"):
        return {"available": False, "services": []}
    try:
        r = subprocess.run(
            ["systemctl", "list-units", "--type=service", "--all", "--no-pager", "--no-legend"],
            capture_output=True, text=True, timeout=10
        )
        services = []
        for line in r.stdout.strip().splitlines():
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            unit = parts[0]
            load = parts[1]
            active = parts[2]
            sub = parts[3]
            desc = parts[4] if len(parts) > 4 else ""
            services.append({"name": unit, "load": load, "active": active, "sub": sub, "description": desc})
        services.sort(key=lambda s: (0 if s["active"] == "failed" else 1 if s["active"] == "active" else 2, s["name"]))
        return {"available": True, "services": services[:200]}
    except Exception as e:
        return {"available": False, "error": str(e), "services": []}


def service_action(name: str, action: str):
    if action not in {"start", "stop", "restart", "enable", "disable"}:
        raise ValueError("Invalid action")
    if not shutil.which("systemctl"):
        raise RuntimeError("systemctl not available")
    if not name or "/" in name or " " in name:
        raise ValueError("Invalid service name")
    r = subprocess.run(["sudo", "systemctl", action, name], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or f"systemctl {action} failed")
    return {"ok": True, "action": action, "name": name}


def power_action(action: str):
    if action not in {"reboot", "shutdown"}:
        raise ValueError("Invalid action")
    cmd = ["sudo", "systemctl", "reboot"] if action == "reboot" else ["sudo", "systemctl", "poweroff"]
    subprocess.Popen(cmd)
    return {"ok": True, "action": action}


def get_disk_health():
    """Physical disks (lsblk) with per-disk usage (via partitions) and
    SMART verdict/temperature when smartctl is available (sudo rule).
    Degrades gracefully: without smartmontools, health is 'unknown'."""
    import re as _re
    disks = []
    try:
        r = subprocess.run(["lsblk", "-J", "-d", "-o", "NAME,TYPE,SIZE,MODEL,SERIAL,ROTA,TRAN"],
                           capture_output=True, text=True, timeout=20)
        data = json.loads(r.stdout or "{}")
        for d in data.get("blockdevices", []):
            if d.get("type") != "disk":
                continue
            disks.append({
                "name": d.get("name"), "size": d.get("size"),
                "model": (d.get("model") or "").strip(), "serial": (d.get("serial") or "").strip(),
                "rota": bool(d.get("rota")), "tran": d.get("tran") or "",
                "mounted_on": [], "used_percent": None, "smart": None, "temperature_c": None,
            })
    except Exception:
        disks = []
    by_name = {d["name"]: d for d in disks}
    # usage aggregated from mounts (/proc/mounts + statvfs; psutil-free)
    try:
        for line in open("/proc/mounts"):
            parts = line.split()
            if len(parts) < 2:
                continue
            dev, mountpoint = parts[0], parts[1]
            m = _re.match(r"^((?:nvme\d+n\d+)|(?:mmcblk\d+)|(?:sd[a-z]+)|(?:hd[a-z]+)|(?:vd[a-z]+))", dev.replace("/dev/", ""))
            if not m or m.group(1) not in by_name:
                continue
            disk = by_name[m.group(1)]
            if mountpoint not in disk["mounted_on"]:
                disk["mounted_on"].append(mountpoint)
            try:
                v = os.statvfs(mountpoint)
                pct = round(100 * (1 - v.f_bavail / max(v.f_blocks, 1)), 1) if v.f_blocks else None
                if pct is not None:
                    disk["used_percent"] = max(disk["used_percent"] or 0, pct)
            except Exception:
                pass
    except Exception:
        pass
    # SMART verdict (best effort)
    if shutil.which("smartctl"):
        for disk in disks:
            dev = f"/dev/{disk['name']}"
            try:
                r = subprocess.run(["sudo", "-n", "smartctl", "-H", "-A", dev],
                                   capture_output=True, text=True, timeout=25)
                out = (r.stdout or "") + (r.stderr or "")
                low = out.lower()
                if "passed" in low and "smart overall" in low or "smart health status: ok" in low:
                    disk["smart"] = "PASSED"
                elif "failed" in low or "critical warning" in low:
                    disk["smart"] = "FAILED"
                tm = _re.search(r"Temperature_Celsius[^0-9]*(\d+)", out) or _re.search(r"Current Drive Temperature[^0-9]*(\d+)", out) or _re.search(r"temperature[^0-9]*(\d+)\s*C", out, _re.I)
                if tm:
                    disk["temperature_c"] = int(tm.group(1))
            except Exception:
                pass
    return {"disks": disks, "smartctl_available": bool(shutil.which("smartctl"))}
