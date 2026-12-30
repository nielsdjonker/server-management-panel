"""Custom Docker Compose projects: ~/custom-docker-images/<name>/ plus
folders browsed & registered from anywhere under the allowed roots.

Unlike Apps (copies under data/apps), customs run **in place** in their
own folder via `docker compose -p smp-custom-<slug>` — the folder is the
source of truth, so edits/pulls there are picked up on the next start.
"""
import json
import os
import re
import subprocess
from pathlib import Path

from ..config import DATA_DIR
from typing import Any, Dict, List

CUSTOM_DIR = Path.home() / "custom-docker-images"
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _project_name(slug: str) -> str:
    return "smp-custom-" + re.sub(r"[^a-z0-9_-]", "-", slug.lower()).strip("-")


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
            "status_text": it.get("Status") or "",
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


REGISTRY_FILE = DATA_DIR / "customs.json"


def _load_registry() -> Dict[str, Any]:
    try:
        data = json.loads(REGISTRY_FILE.read_text())
        if isinstance(data, dict):
            return {"added_paths": list(data.get("added_paths") or []),
                    "hidden_slugs": list(data.get("hidden_slugs") or [])}
    except Exception:
        pass
    return {"added_paths": [], "hidden_slugs": []}


def _save_registry(reg: Dict[str, Any]):
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_FILE.write_text(json.dumps(reg, indent=2))
    try:
        os.chmod(REGISTRY_FILE, 0o600)
    except OSError:
        pass


def _entry_for(d: Path, slug: str, source: str) -> Dict[str, Any]:
    name, desc = _title_desc(d, slug)
    status, containers = _container_status(d, slug)
    return {
        "slug": slug, "name": name, "description": desc,
        "path": str(d), "source": source,
        "has_compose": _compose_file(d).exists(),
        "compose_file": _compose_file(d).name if _compose_file(d).exists() else None,
        "has_dockerfile": (d / "Dockerfile").exists(),
        "status": status, "containers": containers,
        "project": _project_name(slug),
    }


def list_customs() -> List[Dict[str, Any]]:
    reg = _load_registry()
    hidden = set(reg["hidden_slugs"])
    out: List[Dict[str, Any]] = []
    used_slugs = set()

    def _unique_slug(base: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]", "-", base).strip("-") or "project"
        cand, n = slug, 2
        while cand in used_slugs:
            cand = f"{slug}-{n}"
            n += 1
        used_slugs.add(cand)
        return cand

    # Standard folder: ~/custom-docker-images/<name>/
    if CUSTOM_DIR.is_dir():
        try:
            children = sorted([c for c in CUSTOM_DIR.iterdir() if c.is_dir()], key=lambda x: x.name.lower())
        except OSError:
            children = []
        for d in children:
            slug = d.name
            if slug in hidden:
                continue
            if not (_compose_file(d).exists() or (d / "Dockerfile").exists()):
                continue
            used_slugs.add(slug)
            out.append(_entry_for(d, slug, "folder"))
    # Browsed/registered folders anywhere under the allowed file roots
    for raw in reg["added_paths"]:
        try:
            d = Path(raw).resolve()
        except Exception:
            continue
        if not d.is_dir() or any(str(d) == e["path"] for e in out):
            continue
        if not (_compose_file(d).exists() or (d / "Dockerfile").exists()):
            continue
        out.append(_entry_for(d, _unique_slug(d.name), "custom"))
    return out


def _resolve_entry(slug: str) -> Path:
    for e in list_customs():
        if e["slug"] == slug:
            return Path(e["path"])
    raise ValueError("Custom project not found")


def _resolve(slug: str) -> Path:
    return _resolve_entry(slug)


def add_custom(path_str: str) -> Dict[str, Any]:
    from . import files_service
    resolved = files_service._resolve(path_str)  # enforces allowed roots
    if not resolved.is_dir():
        raise ValueError("Folder does not exist")
    if not (_compose_file(resolved).exists() or (resolved / "Dockerfile").exists()):
        raise ValueError("This folder has no docker-compose.yml or Dockerfile")
    reg = _load_registry()
    sp = str(resolved)
    # Inside the standard folder? Just un-hide it.
    try:
        rel = resolved.relative_to(CUSTOM_DIR.resolve())
        slug0 = rel.parts[0] if rel.parts else ""
    except Exception:
        slug0 = ""
    if slug0 and slug0 in reg["hidden_slugs"]:
        reg["hidden_slugs"] = [s for s in reg["hidden_slugs"] if s != slug0]
        _save_registry(reg)
    elif sp not in reg["added_paths"]:
        reg["added_paths"].append(sp)
        _save_registry(reg)
    for e in list_customs():
        if e["path"] == sp:
            return e
    raise RuntimeError("Folder added but could not be listed")


def remove_custom(slug: str) -> Dict[str, Any]:
    entry = next((e for e in list_customs() if e["slug"] == slug), None)
    if not entry:
        raise ValueError("Custom project not found")
    reg = _load_registry()
    if entry.get("source") == "folder":
        if slug not in reg["hidden_slugs"]:
            reg["hidden_slugs"].append(slug)
    else:
        reg["added_paths"] = [p for p in reg["added_paths"] if p != entry["path"]]
    _save_registry(reg)
    return {"ok": True, "removed": slug}


def custom_action(slug: str, action: str) -> Dict[str, Any]:
    if action not in ("up", "down", "restart", "rebuild"):
        raise ValueError("Invalid action (up/down/restart)")
    d = _resolve(slug)
    if not _compose_file(d).exists():
        if (d / "Dockerfile").exists():
            # Dockerfile-only folder: generate a minimal compose on the fly
            # is out of scope — tell the user to add a compose file.
            raise ValueError("This folder has a Dockerfile but no docker-compose.yml — add one to manage it here.")
        raise ValueError("No docker-compose.yml in this folder")
    args = {"up": ["up", "-d", "--build"], "down": ["down"], "restart": ["restart"],
            "rebuild": ["up", "-d", "--build"]}[action]
    r = _run_compose(d, slug, args, timeout=900)
    if r.returncode != 0:
        err = ((r.stderr or "").strip()[-500:] + "\n" + (r.stdout or "").strip()[-200:]).strip()
        raise RuntimeError(err or "docker compose failed")
    return {"ok": True, "action": action, "slug": slug, "output": ((r.stdout or "") + (r.stderr or ""))[-800:]}


def custom_logs(slug: str, tail: int = 300) -> str:
    d = _resolve(slug)
    if not _compose_file(d).exists():
        raise ValueError("No docker-compose.yml in this folder")
    r = _run_compose(d, slug, ["logs", "--tail", str(max(1, min(int(tail or 300), 5000))), "--no-color"], timeout=120)
    return ((r.stdout or "") + (r.stderr or ""))[-200000:]
