"""Custom Docker Compose projects from ~/custom-docker-images/<name>/.

Unlike Apps (copies under data/apps), customs run **in place** in their
own folder via `docker compose -p smp-custom-<slug>` — the folder is the
source of truth, so edits/pulls there are picked up on the next start.
"""
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List

CUSTOM_DIR = Path.home() / "custom-docker-images"
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _project_name(slug: str) -> str:
    return "smp-custom-" + re.sub(r"[^a-z0-9_-]", "-", slug.lower()).strip("-")


def _resolve(slug: str) -> Path:
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("Invalid project name")
    d = (CUSTOM_DIR / slug).resolve()
    if CUSTOM_DIR.resolve() not in d.parents or d == CUSTOM_DIR.resolve():
        raise ValueError("Invalid project path")
    if not d.is_dir():
        raise ValueError("Custom project not found")
    return d


def _compose_file(d: Path) -> Path:
    for cand in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        f = d / cand
        if f.exists():
            return f
    return d / "docker-compose.yml"  # default name for commands (may not exist for Dockerfile-only)


def _title_desc(d: Path, slug: str):
    name = slug.replace("-", " ").replace("_", " ").title()
    desc = ""
    readme = d / "README.md"
    if readme.exists():
        try:
            para = []
            for line in readme.read_text(errors="ignore").splitlines():
                s = line.strip()
                if s.startswith("# "):
                    name = s[2:].strip() or name
                    continue
                if not s:
                    if para:
                        break
                    continue
                if s.startswith("#"):
                    if para:
                        break
                    continue
                para.append(s)
                if len(" ".join(para)) >= 160:
                    break
            if para:
                desc = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", " ".join(para)).replace("**", "")[:180].rstrip()
        except OSError:
            pass
    return name, desc


def _run_compose(d: Path, slug: str, args, timeout=300):
    cmd = ["docker", "compose", "-p", _project_name(slug), "-f", str(_compose_file(d)), *args]
    return subprocess.run(cmd, cwd=str(d), capture_output=True, text=True, timeout=timeout)


def _container_status(d: Path, slug: str):
    """(aggregate_status, containers[{name,state,ports}]) via compose ps."""
    if not _compose_file(d).exists() and not (d / "Dockerfile").exists():
        return "unknown", []
    try:
        r = _run_compose(d, slug, ["ps", "--format", "json"], timeout=60)
    except Exception:
        return "unknown", []
    if r.returncode != 0:
        # Dockerfile-only folders have no compose file yet — stopped by default
        return "stopped", []
    containers = []
    out = (r.stdout or "").strip()
    items = []
    if out:
        try:
            import json as _json
            items = _json.loads(out) if out.startswith("[") else [_json.loads(ln) for ln in out.splitlines() if ln.strip()]
        except Exception:
            items = []
    for it in items:
        containers.append({
            "name": (it.get("Name") or "").lstrip("/"),
            "state": (it.get("State") or it.get("Status") or "").lower(),
            "ports": it.get("Ports") or "",
        })
    if not containers:
        return "stopped", containers
    states = [c["state"] for c in containers]
    if all("running" in s or "up" in s for s in states):
        agg = "running"
    elif any("running" in s or "up" in s for s in states):
        agg = "partial"
    else:
        agg = "stopped"
    return agg, containers


def list_customs() -> List[Dict[str, Any]]:
    out = []
    if not CUSTOM_DIR.is_dir():
        return out
    try:
        children = sorted([c for c in CUSTOM_DIR.iterdir() if c.is_dir()], key=lambda x: x.name.lower())
    except OSError:
        return out
    for d in children:
        if not (_compose_file(d).exists() or (d / "Dockerfile").exists()):
            continue
        slug = d.name
        name, desc = _title_desc(d, slug)
        status, containers = _container_status(d, slug)
        out.append({
            "slug": slug, "name": name, "description": desc,
            "path": str(d), "has_compose": _compose_file(d).exists(),
            "has_dockerfile": (d / "Dockerfile").exists(),
            "status": status, "containers": containers,
            "project": _project_name(slug),
        })
    return out


def custom_action(slug: str, action: str) -> Dict[str, Any]:
    if action not in ("up", "down", "restart"):
        raise ValueError("Invalid action (up/down/restart)")
    d = _resolve(slug)
    if not _compose_file(d).exists():
        if (d / "Dockerfile").exists():
            # Dockerfile-only folder: generate a minimal compose on the fly
            # is out of scope — tell the user to add a compose file.
            raise ValueError("This folder has a Dockerfile but no docker-compose.yml — add one to manage it here.")
        raise ValueError("No docker-compose.yml in this folder")
    args = {"up": ["up", "-d", "--build"], "down": ["down"], "restart": ["restart"]}[action]
    r = _run_compose(d, slug, args, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(((r.stderr or "") + (r.stdout or "")).strip()[-600:] or "docker compose failed")
    return {"ok": True, "action": action, "slug": slug, "output": ((r.stdout or "") + (r.stderr or ""))[-800:]}


def custom_logs(slug: str, tail: int = 300) -> str:
    d = _resolve(slug)
    if not _compose_file(d).exists():
        raise ValueError("No docker-compose.yml in this folder")
    r = _run_compose(d, slug, ["logs", "--tail", str(max(1, min(int(tail or 300), 5000))), "--no-color"], timeout=120)
    return ((r.stdout or "") + (r.stderr or ""))[-200000:]
