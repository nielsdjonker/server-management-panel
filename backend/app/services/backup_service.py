"""Panel backups: apps (compose + files), VMs (XML + disks, shut-off only),
and panel config — with restore.

Layout: data/backups/<timestamp>-<label>/
  manifest.json, config/ (panel_settings, proxy hosts/settings, wg creds),
  apps/<app>/..., vms/<vm>/{domain.xml, disks/<basename>}

VMs that are running are skipped (their disks can't be copied
consistently this way) and reported in the manifest warnings.
"""
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from ..config import APPS_DIR, DATA_DIR

BACKUPS_DIR = DATA_DIR / "backups"
CONFIG_FILES = ["panel_settings.json", "proxy_hosts.json", "proxy_settings.json", "wg_credentials.json"]
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _now_name(label: str = "") -> str:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9-]+", "-", (label or "").lower()).strip("-")[:40]
    return f"{ts}-{slug}" if slug else ts


def _dir_size(p: Path) -> int:
    total = 0
    try:
        for f in p.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def _safe_backup_dir(name: str) -> Path:
    if not _NAME_RE.match(name or "") or name in (".", ".."):
        raise ValueError("Invalid backup name")
    d = (BACKUPS_DIR / name).resolve()
    if BACKUPS_DIR.resolve() not in d.parents and d != BACKUPS_DIR.resolve():
        raise ValueError("Invalid backup path")
    return d


def _sudo(*args, timeout=120):
    return subprocess.run(["sudo", "-n", *args], capture_output=True, text=True, timeout=timeout)


def create_backup(label: str = "", include_apps: bool = True, include_vms: bool = True, include_config: bool = True) -> Dict[str, Any]:
    from . import vm_service
    from . import apps_service

    name = _now_name(label)
    dest = BACKUPS_DIR / name
    dest.mkdir(parents=True, exist_ok=True)
    manifest: Dict[str, Any] = {
        "name": name, "label": label or "",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "apps": [], "vms": [], "skipped_vms_running": [],
        "config_files": [], "warnings": [],
    }
    if include_config:
        cfg = dest / "config"
        cfg.mkdir(exist_ok=True)
        for fn in CONFIG_FILES:
            src = DATA_DIR / fn
            if src.exists():
                shutil.copy2(src, cfg / fn)
                manifest["config_files"].append(fn)
    if include_apps and APPS_DIR.exists():
        for app_dir in sorted(APPS_DIR.iterdir()):
            if not app_dir.is_dir() or not (app_dir / "docker-compose.yml").exists():
                continue
            target = dest / "apps" / app_dir.name
            try:
                shutil.copytree(app_dir, target, symlinks=False)
                manifest["apps"].append(app_dir.name)
            except Exception as e:
                manifest["warnings"].append(f"app {app_dir.name}: copy failed: {e}")
    if include_vms:
        try:
            vms = vm_service.list_vms()
        except Exception as e:
            vms = []
            manifest["warnings"].append(f"VM list failed: {e}")
        for vm in vms:
            vname = vm.get("name")
            state = (vm.get("state") or "").lower()
            if not vname:
                continue
            if "running" in state or "paused" in state:
                manifest["skipped_vms_running"].append(vname)
                continue
            vdest = dest / "vms" / vname
            vdest.mkdir(parents=True, exist_ok=True)
            try:
                xml = vm_service.get_xml(vname)
                (vdest / "domain.xml").write_text(xml)
                root = ET.fromstring(xml)
                disk_dir = vdest / "disks"
                copied = []
                for disk in root.iter("disk"):
                    if disk.get("device") == "cdrom":
                        continue
                    src_el = disk.find("./source")
                    src = src_el.get("file") if src_el is not None else None
                    if not src or not Path(src).exists():
                        continue
                    disk_dir.mkdir(parents=True, exist_ok=True)
                    # Uses sudo cp: pool images are root/libvirt-owned.
                    r = _sudo("cp", src, str(disk_dir / Path(src).name), timeout=1800)
                    if r.returncode == 0:
                        copied.append(str(src))
                    else:
                        manifest["warnings"].append(f"vm {vname}: disk copy failed for {src}: {(r.stderr or '')[:160]}")
                manifest["vms"].append({"name": vname, "disks": copied})
            except Exception as e:
                manifest["warnings"].append(f"vm {vname}: backup failed: {e}")
    manifest["size_bytes"] = _dir_size(dest)
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def list_backups() -> List[Dict[str, Any]]:
    out = []
    if not BACKUPS_DIR.exists():
        return out
    for d in sorted(BACKUPS_DIR.iterdir(), key=lambda p: p.name, reverse=True):
        if not d.is_dir():
            continue
        mf = d / "manifest.json"
        if mf.exists():
            try:
                m = json.loads(mf.read_text())
                out.append({
                    "name": d.name, "label": m.get("label", ""),
                    "created_at": m.get("created_at"),
                    "size_bytes": m.get("size_bytes", _dir_size(d)),
                    "apps": m.get("apps", []), "vms": m.get("vms", []),
                    "skipped_vms_running": m.get("skipped_vms_running", []),
                })
                continue
            except Exception:
                pass
        try:
            ts = d.stat().st_mtime
        except OSError:
            ts = 0
        out.append({"name": d.name, "label": "", "created_at": ts,
                    "size_bytes": _dir_size(d), "apps": [], "vms": [], "skipped_vms_running": []})
    return out


def delete_backup(name: str) -> Dict[str, Any]:
    d = _safe_backup_dir(name)
    if not d.exists():
        raise ValueError("Backup not found")
    if d == BACKUPS_DIR.resolve():
        raise ValueError("Refusing to delete the backups root")
    shutil.rmtree(d)
    return {"ok": True, "deleted": name}


def restore_backup(name: str, restore_apps: bool = True, restore_vms: bool = True, restore_config: bool = True) -> Dict[str, Any]:
    from . import apps_service
    from . import vm_service

    src_root = _safe_backup_dir(name)
    if not src_root.exists():
        raise ValueError("Backup not found")
    results: List[str] = []
    warnings: List[str] = []

    # Safety backup of the current state first (apps+config only, fast).
    if restore_apps or restore_config:
        try:
            pre = create_backup(label=f"pre-restore-{name}", include_apps=restore_apps,
                                include_vms=False, include_config=restore_config)
            results.append(f"Pre-restore backup created: {pre['name']}")
        except Exception as e:
            warnings.append(f"Pre-restore backup failed (continuing): {e}")

    if restore_config:
        cfg = src_root / "config"
        if cfg.exists():
            for fn in CONFIG_FILES:
                f = cfg / fn
                if f.exists():
                    shutil.copy2(f, DATA_DIR / fn)
                    results.append(f"Config restored: {fn}")

    if restore_apps:
        apps_src = src_root / "apps"
        was_running = set()
        try:
            was_running = {a["name"] for a in apps_service.list_apps() if a.get("status") == "running"}
        except Exception:
            pass
        restored = []
        if apps_src.exists():
            for app_dir in sorted(apps_src.iterdir()):
                if not app_dir.is_dir():
                    continue
                aname = app_dir.name
                target = APPS_DIR / aname
                try:
                    if target.exists():
                        try:
                            apps_service.app_action(aname, "down")
                        except Exception:
                            pass
                        r = _sudo("rm", "-rf", str(target))
                        if r.returncode != 0:
                            shutil.rmtree(target, ignore_errors=True)
                    shutil.copytree(app_dir, target, symlinks=False)
                    restored.append(aname)
                    if aname in was_running:
                        try:
                            apps_service.app_action(aname, "up")
                        except Exception as e:
                            warnings.append(f"app {aname}: restart after restore failed: {e}")
                except Exception as e:
                    warnings.append(f"app {aname}: restore failed: {e}")
        results.append(f"Apps restored: {', '.join(restored) or 'none'}")

    if restore_vms:
        vms_src = src_root / "vms"
        restored = []
        if vms_src.exists():
            for vm_dir in sorted(vms_src.iterdir()):
                if not vm_dir.is_dir():
                    continue
                vname = vm_dir.name
                xml_file = vm_dir / "domain.xml"
                if not xml_file.exists():
                    continue
                try:
                    st = vm_service._dom_state(vname) if hasattr(vm_service, "_dom_state") else ""
                except Exception:
                    st = ""
                # via virsh domstate through service helper if present
                try:
                    r = vm_service._virsh("domstate", vname, check=False)
                    st = (r.stdout or "").strip().lower()
                except Exception:
                    st = ""
                if "running" in st or "paused" in st:
                    warnings.append(f"vm {vname}: still running — shut it off to restore its disks (skipped)")
                    continue
                try:
                    root = ET.fromstring(xml_file.read_text())
                    for disk in root.iter("disk"):
                        if disk.get("device") == "cdrom":
                            continue
                        src_el = disk.find("./source")
                        dst = src_el.get("file") if src_el is not None else None
                        bak = vm_dir / "disks" / Path(dst).name if dst else None
                        if dst and bak and bak.exists():
                            r = _sudo("cp", str(bak), dst, timeout=1800)
                            if r.returncode != 0:
                                warnings.append(f"vm {vname}: disk restore failed for {dst}")
                    vm_service._virsh("define", str(xml_file), check=False)
                    restored.append(vname)
                except Exception as e:
                    warnings.append(f"vm {vname}: restore failed: {e}")
        results.append(f"VMs restored: {', '.join(restored) or 'none'}")

    return {"ok": True, "results": results, "warnings": warnings}
