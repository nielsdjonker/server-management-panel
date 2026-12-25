"""Panel-level one-time settings (Settings page).

Currently: the panel TCP port. Changing it writes a systemd drop-in
(/etc/systemd/system/server-panel.service.d/port.conf) overriding the
unit's Environment + ExecStart, opens the port in UFW, and restarts the
panel service. Rollback = set the port back here (or delete the drop-in
and daemon-reload). The installer re-uses the saved port from
data/panel_settings.json when no explicit --port is given.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict

from ..config import DATA_DIR, PANEL_HOST, PANEL_PORT

SETTINGS_FILE = DATA_DIR / "panel_settings.json"
DROPIN_PATH = "/etc/systemd/system/server-panel.service.d/port.conf"
DROPIN_DIR = "/etc/systemd/system/server-panel.service.d"
SERVICE_NAME = "server-panel"
RESERVED_PORTS = {80, 443, 2019, 2375, 2376, 9090}


def _project_root() -> Path:
    # backend/app/services/settings_service.py -> project root is parents[3]
    return Path(__file__).resolve().parents[3]


def _load_saved() -> Dict[str, Any]:
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def get_settings() -> Dict[str, Any]:
    saved = _load_saved()
    saved_port = saved.get("port")
    return {
        "port": PANEL_PORT,
        "host": PANEL_HOST,
        "saved_port": int(saved_port) if isinstance(saved_port, int) else None,
        "dropin_path": DROPIN_PATH,
        "dropin_active": Path(DROPIN_PATH).exists(),
        "python": sys.executable,
    }


def _validate_port(port: Any) -> int:
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError("Port must be a number")
    if not (1024 <= port <= 65535):
        raise ValueError("Port must be between 1024 and 65535")
    if port in RESERVED_PORTS:
        raise ValueError(f"Port {port} is reserved (proxy/system) — pick another one")
    return port


def _port_free(port: int) -> bool:
    if port == PANEL_PORT:
        return True
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # SO_REUSEADDR: a just-vacated port (e.g. changing back to the
        # previous panel port) sits in TIME_WAIT and must still count
        # as free — uvicorn binds with reuse too.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _dropin_content(port: int) -> str:
    root = str(_project_root())
    py = sys.executable
    return (
        "# Written by the panel Settings page (port change) - do not edit by hand.\n"
        "# Rollback: set the port back on the Settings page, or delete this file,\n"
        "# then run: sudo systemctl daemon-reload && sudo systemctl restart server-panel\n"
        "[Service]\n"
        f"Environment=PANEL_HOST={PANEL_HOST}\n"
        f"Environment=PANEL_PORT={port}\n"
        "ExecStart=\n"
        f"ExecStart={py} -m uvicorn backend.app.main:app --host {PANEL_HOST} --port {port}\n"
        f"WorkingDirectory={root}\n"
    )


def _run(cmd, timeout=30, check=False):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or f"Command failed: {' '.join(map(str, cmd))}")
    return r


def _restart_service():
    _run(["sudo", "-n", "systemctl", "restart", SERVICE_NAME], timeout=60)


def apply_port(port: Any) -> Dict[str, Any]:
    port = _validate_port(port)
    warnings = []
    if port == PANEL_PORT:
        # Persist as the saved desired port; nothing to restart.
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps({"port": port}, indent=2))
        return {"ok": True, "port": port, "restart_scheduled": False, "warnings": warnings}
    if not _port_free(port):
        raise ValueError(f"Port {port} is already in use on this server — pick a free port")

    root = _project_root()
    staging = DATA_DIR / "server-panel-port.conf"
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    staging.write_text(_dropin_content(port))
    try:
        os.chmod(staging, 0o644)
    except OSError:
        pass

    r = _run(["sudo", "-n", "mkdir", "-p", DROPIN_DIR])
    if r.returncode != 0:
        raise RuntimeError(f"Could not create systemd drop-in dir: {(r.stderr or r.stdout).strip()[:200]}")
    r = _run(["sudo", "-n", "cp", str(staging), DROPIN_PATH])
    if r.returncode != 0:
        raise RuntimeError(f"Could not install systemd drop-in: {(r.stderr or r.stdout).strip()[:200]}")
    r = _run(["sudo", "-n", "systemctl", "daemon-reload"])
    if r.returncode != 0:
        warnings.append(
            "Drop-in written but 'systemctl daemon-reload' failed (sudoers may be "
            "out of date — re-run sudo ./install.sh). Run it manually, then restart "
            f"the panel, or the new port {port} will not take effect.")
    # Open the new port in the host firewall (old port rule is left in place
    # so a rollback by setting the old port back still works).
    if shutil.which("ufw") or Path("/usr/sbin/ufw").exists():
        r = _run(["sudo", "-n", "/usr/sbin/ufw", "allow", f"{port}/tcp",
                  "comment", "VoidServer panel"], timeout=30)
        if r.returncode != 0:
            warnings.append(f"Could not open port {port} in UFW: {(r.stderr or r.stdout).strip()[:160]}")

    SETTINGS_FILE.write_text(json.dumps({"port": port}, indent=2))
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass

    # Restart shortly after the HTTP response has been sent (this very
    # request runs on the old port and will drop when the service stops).
    threading.Timer(1.0, _restart_service).start()
    return {
        "ok": True,
        "port": port,
        "previous_port": PANEL_PORT,
        "restart_scheduled": True,
        "warnings": warnings,
        "note": f"Panel restarting on port {port} — reconnect at http://<server-ip>:{port}",
    }


# ------------------------------------------------------------ updates
import time as _time
import urllib.error as _urlerr
import urllib.request as _urlreq

from ..config import PANEL_VERSION

GITHUB_REPO = "nielsdjonker/server-management-panel"
_AUTO_THREAD_STARTED = False


def _parse_version(tag: str):
    parts = []
    for chunk in re.split(r"[.\-+]", str(tag or "").lstrip("vV")):
        m = re.match(r"(\d+)", chunk)
        parts.append(int(m.group(1)) if m else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def _git(*args, timeout=60, check=False):
    cmd = ["git", "-C", str(_project_root()), *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "git command failed")
    return r


def _is_git_repo() -> bool:
    return ( _project_root() / ".git").exists() or _git("rev-parse", "--git-dir", check=False).returncode == 0


def _git_tree_clean() -> bool:
    r = _git("status", "--porcelain", timeout=30)
    return r.returncode == 0 and not (r.stdout or "").strip()


def _save_updates_state(state: Dict[str, Any]):
    saved = _load_saved()
    saved["updates"] = state
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(saved, indent=2))
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass


def check_updates(fetch: bool = True) -> Dict[str, Any]:
    """Compare current version with the latest GitHub release + git origin."""
    result: Dict[str, Any] = {
        "current_version": PANEL_VERSION,
        "latest_version": None,
        "latest_url": None,
        "published_at": None,
        "update_available": False,
        "checked_at": int(_time.time()),
        "git": {"is_repo": False, "behind": None, "ahead": None, "head_tag": None, "origin_sha": None},
        "changed_files": [],
        "requires_sudo": False,
        "error": None,
    }
    # Latest GitHub release
    try:
        req = _urlreq.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "SMP-Updater"},
        )
        with _urlreq.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        tag = data.get("tag_name") or ""
        result["latest_version"] = tag.lstrip("vV") or None
        result["latest_url"] = data.get("html_url")
        result["published_at"] = data.get("published_at")
        if tag and _parse_version(tag) > _parse_version(PANEL_VERSION):
            result["update_available"] = True
    except Exception as e:
        result["error"] = f"GitHub release check failed: {e}"
    # Git state (the authoritative source for applying updates)
    try:
        is_repo = _is_git_repo()
        result["git"]["is_repo"] = is_repo
        if is_repo:
            if fetch:
                _git("fetch", "--tags", "origin", timeout=120)
            behind = _git("rev-list", "--count", "HEAD..origin/main", timeout=30)
            ahead = _git("rev-list", "--count", "origin/main..HEAD", timeout=30)
            if behind.returncode == 0:
                result["git"]["behind"] = int((behind.stdout or "0").strip() or 0)
            if ahead.returncode == 0:
                result["git"]["ahead"] = int((ahead.stdout or "0").strip() or 0)
            desc = _git("describe", "--tags", "HEAD", timeout=30)
            result["git"]["head_tag"] = (desc.stdout or "").strip() or None
            if result["git"]["behind"]:
                result["update_available"] = True
                sha_r = _git("rev-parse", "--short=12", "origin/main", timeout=30)
                if sha_r.returncode == 0:
                    result["git"]["origin_sha"] = (sha_r.stdout or "").strip() or None
                diff_r = _git("diff", "--name-only", "HEAD..origin/main", timeout=60)
                if diff_r.returncode == 0:
                    files = [ln.strip() for ln in (diff_r.stdout or "").splitlines() if ln.strip()]
                    result["changed_files"] = files[:50]
                    # install.sh governs the systemd unit + sudoers; applying
                    # an update that touches it needs the installer (sudo).
                    result["requires_sudo"] = "install.sh" in files
    except Exception as e:
        if not result["error"]:
            result["error"] = f"Git check failed: {e}"
    result["auto_update"] = bool(_load_saved().get("auto_update", False))
    _save_updates_state({"last_check_at": result["checked_at"], "result": result})
    return result


def _recover_pending_installer():
    """If a sudo-installer update was in flight when the panel restarted
    (its normal course), reconcile state from install.sh's marker file."""
    try:
        saved = _load_saved()
        state = saved.get("updates") or {}
        la = state.get("last_apply") or {}
        if not la.get("pending_installer"):
            return
        marker = _project_root() / "data" / ".installer-completed"
        started = int(la.get("installer_started_at") or 0)
        if marker.exists() and int(marker.stat().st_mtime) >= started:
            la = dict(la)
            la.update({"ok": True, "pending_installer": False, "method": "installer",
                       "recovered_at": int(_time.time()), "error": None})
            state["last_apply"] = la
            _save_updates_state(state)
            try:
                marker.unlink()
            except OSError:
                pass
    except Exception:
        pass

def get_update_status() -> Dict[str, Any]:
    _recover_pending_installer()
    saved = _load_saved()
    state = saved.get("updates") if isinstance(saved.get("updates"), dict) else {}
    result = state.get("result") if isinstance(state.get("result"), dict) else None
    return {
        "current_version": PANEL_VERSION,
        "auto_update": bool(saved.get("auto_update", False)),
        "last_check_at": state.get("last_check_at"),
        "last_result": result,
        "is_git_repo": _is_git_repo(),
    }


def set_auto_update(enabled: bool) -> Dict[str, Any]:
    saved = _load_saved()
    saved["auto_update"] = bool(enabled)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(saved, indent=2))
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass
    return get_update_status()


def _pending_changed_files():
    """(behind, changed_files, origin_sha) after a fetch; ([],[],None) on error."""
    try:
        _git("fetch", "--tags", "origin", timeout=120)
        behind_r = _git("rev-list", "--count", "HEAD..origin/main", timeout=30)
        behind = int((behind_r.stdout or "0").strip() or 0) if behind_r.returncode == 0 else 0
        files = []
        if behind:
            diff_r = _git("diff", "--name-only", "HEAD..origin/main", timeout=60)
            if diff_r.returncode == 0:
                files = [ln.strip() for ln in (diff_r.stdout or "").splitlines() if ln.strip()]
        sha_r = _git("rev-parse", "--short=12", "origin/main", timeout=30)
        sha = (sha_r.stdout or "").strip() or None if sha_r.returncode == 0 else None
        return behind, files, sha
    except Exception:
        return 0, [], None


def _apply_update_sync(sudo_password: str = None) -> Dict[str, Any]:
    """git pull --ff-only (+ pip, or the sudo installer), then restart.

    Installer-level updates (install.sh changed: unit/sudoers) run
    `sudo ./install.sh --skip-apt` with the supplied password fed via
    stdin (never stored/logged); that path restarts the service itself.
    """
    log: Dict[str, Any] = {"started_at": int(_time.time()), "error": None, "done_at": None, "ok": False}
    pw = sudo_password or None
    try:
        if not _is_git_repo():
            raise RuntimeError("Not a git checkout — update manually with: git pull && sudo ./install.sh --skip-apt")
        if not _git_tree_clean():
            raise RuntimeError("Working tree has uncommitted changes — refusing auto-update (commit/stash them first).")
        _, changed, _sha = _pending_changed_files()
        _prev = (_load_saved().get("updates") or {}).get("last_apply") or {}
        needs_sudo = ("install.sh" in changed) or bool(_prev.get("pending_installer"))
        if needs_sudo and not pw:
            # Don't pull yet: pulling would hide the install.sh change from
            # detection. Record the pending installer step for the banner.
            log["pending_installer"] = True
            log["changed_files"] = changed[:20]
            raise RuntimeError("This update changes install.sh (systemd unit/sudoers) and needs the sudo password — use Update and enter it when prompted.")
        r = _git("pull", "--ff-only", "origin", "main", timeout=300, check=True)
        log["pull_output"] = (r.stdout or "")[-500:]
        log["changed_files"] = changed[:20]
        if needs_sudo:
            log["pending_installer"] = True  # cleared on success below
            root = _project_root()
            # Persist "installer started" BEFORE launching: the installer
            # restarts this very service, killing the waiting thread, so
            # completion is reconciled on the next boot via the marker
            # file install.sh touches at the end (see _recover_pending_installer).
            log["installer_started_at"] = int(_time.time())
            _st = _load_saved().get("updates") or {}
            _st["last_apply"] = dict(log)
            _save_updates_state(_st)
            # Run the installer as a transient systemd unit so it survives
            # the panel restart it performs itself (a plain subprocess
            # inside this service gets SIGTERM when the service restarts).
            pr = subprocess.run(
                ["sudo", "-S", "-p", "", "systemd-run", "--unit=smp-installer-update",
                 "--collect", "--wait", f"--working-directory={root}",
                 "--property=TimeoutStartSec=900", "/bin/bash", "install.sh", "--skip-apt"],
                input=pw + "\n", capture_output=True, text=True, timeout=960)
            log["installer_output"] = ((pr.stdout or "") + (pr.stderr or ""))[-500:]
            if pr.returncode != 0:
                raise RuntimeError(f"Installer (sudo) failed with exit {pr.returncode} — check the sudo password / install.sh output in the service log.")
            log["ok"] = True
            log["pending_installer"] = False
            log["method"] = "installer"
            # install.sh already restarted the service; refresh check state
            # if we survive (we may be killed by the restart itself).
            try:
                check_updates(fetch=False)
            except Exception:
                pass
            return log
        req = _project_root() / "requirements.txt"
        venv_py = _project_root() / ".venv" / "bin" / "python"
        py = str(venv_py) if venv_py.exists() else sys.executable
        if req.exists():
            subprocess.run([py, "-m", "pip", "install", "-q", "-r", str(req)],
                           capture_output=True, text=True, timeout=600, check=True)
        log["ok"] = True
        log["method"] = "git-pull"
        try:
            check_updates(fetch=False)
        except Exception:
            pass
    except Exception as e:
        log["error"] = str(e)[:400]
        log["ok"] = False
    finally:
        pw = None  # never retained
    log["done_at"] = int(_time.time())
    state = _load_saved().get("updates") or {}
    state["last_apply"] = log
    _save_updates_state(state)
    if log.get("ok") and log.get("method") == "git-pull":
        threading.Timer(1.0, _restart_service).start()
    return log


def apply_update_async(sudo_password: str = None) -> Dict[str, Any]:
    # Synchronous preflight (fast git fetch/diff) so the UI can prompt
    # for the sudo password only when the update actually needs it.
    if _is_git_repo():
        _behind, changed, _sha = _pending_changed_files()
        _prev = (_load_saved().get("updates") or {}).get("last_apply") or {}
        if ("install.sh" in changed or _prev.get("pending_installer")) and not sudo_password:
            return {"ok": False, "needs_password": True, "requires_sudo": True,
                    "changed_files": changed[:20],
                    "note": "This update changes install.sh (systemd unit/sudoers) and needs your sudo password."}
    threading.Thread(target=_apply_update_sync, kwargs={"sudo_password": sudo_password}, daemon=True).start()
    return {"ok": True, "started": True,
            "note": "Updating in the background (git pull + pip install) — the panel will restart when done. Reopen this page in ~30s."}


def start_auto_update_checker():
    """Daily background checker: if auto_update is on and an update is
    available (and the tree is clean), apply it. Persisted last-check
    prevents a restart-loop of checks."""
    global _AUTO_THREAD_STARTED
    if _AUTO_THREAD_STARTED:
        return
    _AUTO_THREAD_STARTED = True

    def _loop():
        _recover_pending_installer()
        while True:
            try:
                saved = _load_saved()
                last = 0
                st = saved.get("updates") if isinstance(saved.get("updates"), dict) else {}
                if st:
                    last = int(st.get("last_check_at") or 0)
                due = (_time.time() - last) >= 20 * 3600
                if saved.get("auto_update") and due:
                    res = check_updates(fetch=True)
                    if res.get("update_available") and res.get("git", {}).get("is_repo"):
                        if _git_tree_clean():
                            _apply_update_sync()
                # wake up hourly; `due` above gates the actual daily check
                _time.sleep(3600)
            except Exception:
                _time.sleep(3600)

    threading.Thread(target=_loop, daemon=True).start()
