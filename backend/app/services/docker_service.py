import json
import re
import shlex
import shutil
import subprocess
from typing import Optional, List, Dict, Any


def _run(cmd, timeout=60, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or f"Command failed: {' '.join(cmd)}")
    return r


def available() -> bool:
    return shutil.which("docker") is not None


def _docker(*args, timeout=60, check=True):
    return _run(["docker", *args], timeout=timeout, check=check)


def info():
    if not available():
        return {"available": False}
    r = _docker("info", "--format", "{{json .}}", timeout=30, check=False)
    data = {}
    if r.returncode == 0 and r.stdout.strip():
        try:
            data = json.loads(r.stdout.strip())
        except Exception:
            data = {"raw": r.stdout.strip()[:2000]}
    # version
    v = _docker("version", "--format", "{{.Server.Version}}", check=False)
    version = v.stdout.strip() if v.returncode == 0 else None
    return {
        "available": True,
        "version": version,
        "containers": data.get("Containers"),
        "containers_running": data.get("ContainersRunning"),
        "containers_paused": data.get("ContainersPaused"),
        "containers_stopped": data.get("ContainersStopped"),
        "images": data.get("Images"),
        "driver": data.get("Driver"),
        "root_dir": data.get("DockerRootDir"),
        "server_name": data.get("Name"),
    }


def list_containers(all=True):
    if not available():
        return []
    fmt = "{{json .}}"
    args = ["ps", "--format", fmt]
    if all:
        args.insert(1, "-a")
    r = _docker(*args, check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip())
    items = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except Exception:
            continue
    # normalize
    out = []
    for c in items:
        out.append({
            "id": c.get("ID"),
            "name": c.get("Names"),
            "image": c.get("Image"),
            "status": c.get("Status"),
            "state": c.get("State"),
            "ports": c.get("Ports"),
            "created": c.get("CreatedAt") or c.get("RunningFor"),
            "labels": c.get("Labels", ""),
        })
    return out


def list_images():
    if not available():
        return []
    r = _docker("images", "--format", "{{json .}}", check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip())
    items = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except Exception:
            continue
    out = []
    for i in items:
        out.append({
            "id": i.get("ID"),
            "repository": i.get("Repository"),
            "tag": i.get("Tag"),
            "size": i.get("Size"),
            "created": i.get("CreatedSince") or i.get("CreatedAt"),
        })
    return out


def container_action(name: str, action: str):
    if action not in {"start", "stop", "restart", "remove", "pause", "unpause", "rebuild"}:
        raise ValueError("Invalid action")
    if action == "rebuild":
        # Compose-managed containers (incl. in-place Customs projects and
        # panel apps seen as plain containers): rebuild via their own
        # compose project so code/compose edits are picked up.
        comp = _compose_info(_first_inspect(name))
        if comp:
            args = ["compose", "-p", comp["project"]]
            for cf in comp.get("config_files") or []:
                args += ["-f", cf]
            args += ["up", "-d", "--build"]
            r = _docker(*args, timeout=900, check=False)
            if r.returncode != 0:
                err = ((r.stderr or "").strip()[-400:] + "\n" + (r.stdout or "").strip()[-300:]).strip()
                raise RuntimeError(err or "docker compose rebuild failed")
            return {"ok": True, "rebuild": "compose", "project": comp["project"]}
        # Plain containers: pull the latest image, then recreate with the
        # existing config.
        old = summarize_container(name)
        if old.get("image"):
            _docker("pull", old["image"], timeout=900)
        return recreate_container(name, {})
    if action == "remove":
        _docker("rm", "-f", name)
    else:
        _docker(action, name)
    return {"ok": True}


def container_logs(name: str, tail: int = 200):
    r = _docker("logs", "--tail", str(tail), "--timestamps", name, check=False)
    # docker logs writes to stderr+stdout
    text = (r.stdout or "") + (r.stderr or "")
    # limit size
    if len(text) > 200000:
        text = text[-200000:]
    return {"name": name, "logs": text}


def container_inspect(name: str):
    r = _docker("inspect", name)
    return json.loads(r.stdout)


def container_stats():
    if not available():
        return []
    r = _docker("stats", "--no-stream", "--format", "{{json .}}", check=False)
    if r.returncode != 0:
        return []
    out = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def pull_image(image: str):
    r = _docker("pull", image, timeout=600)
    return {"ok": True, "output": (r.stdout + r.stderr)[-4000:]}


def remove_image(image: str):
    _docker("rmi", "-f", image)
    return {"ok": True}


def run_container(spec: Dict[str, Any]):
    """
    spec: {name, image, ports: ["8080:80"], env: ["KEY=VAL"], volumes: ["/h:/c"], restart, cmd, network, extra_args}
    """
    image = str(spec.get("image") or "").strip()
    if not image:
        raise ValueError("Image is required (for example: nginx:latest)")
    if any(c.isspace() for c in image):
        raise ValueError(f"Invalid image name: {image}")
    name = spec.get("name")
    if name:
        name = str(name).strip()
        if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$", name):
            raise ValueError("Invalid container name - use letters, numbers, dashes, dots, underscores only")
    # Validate ports early with a clear message
    for p in spec.get("ports") or []:
        pp = str(p).strip()
        if pp and not re.match(r"^(\d{1,5}:)?\d{1,5}(/(tcp|udp))?$", pp) and ":" not in pp:
            raise ValueError(f"Invalid port mapping '{pp}' - use host:container, e.g. 8080:80")
    # Pull first so failures (typo, no network) are reported cleanly instead of a raw docker run error
    insp = _docker("image", "inspect", image, timeout=30, check=False)
    pulled = False
    if insp.returncode != 0:
        try:
            _docker("pull", image, timeout=600)
            pulled = True
        except Exception as e:
            raise RuntimeError(f"Could not pull image '{image}': {e}. Check the name and your internet connection.") from e
    cmd = ["run", "-d"]
    if name:
        cmd += ["--name", name]
    restart = spec.get("restart") or "unless-stopped"
    cmd += ["--restart", restart]
    for p in spec.get("ports") or []:
        if p:
            cmd += ["-p", str(p)]
    for e in spec.get("env") or []:
        if e:
            cmd += ["-e", str(e)]
    for v in spec.get("volumes") or []:
        if v:
            cmd += ["-v", str(v)]
    network = spec.get("network")
    if network:
        cmd += ["--network", network]
    for a in spec.get("extra_args") or []:
        if a:
            cmd += [str(a)]
    cmd.append(image)
    extra_cmd = spec.get("cmd")
    if extra_cmd:
        if isinstance(extra_cmd, str):
            try:
                cmd.extend(shlex.split(extra_cmd))
            except Exception:
                cmd.extend(extra_cmd.split())
        else:
            cmd.extend([str(x) for x in extra_cmd])
    try:
        r = _docker(*cmd, timeout=600)
    except RuntimeError as e:
        msg = str(e)
        hint = ""
        if "port is already allocated" in msg or "address already in use" in msg:
            hint = " That host port is already in use - pick another host port."
        elif "already in use" in msg and name:
            hint = f" A container named '{name}' already exists - choose another name or remove the old one."
        elif "no such" in msg.lower():
            hint = " Check the image name, volumes and network."
        raise RuntimeError(msg + hint) from e
    cid = r.stdout.strip()
    fw_results = []
    try:
        from . import firewall_service as _fw
        _fw.ensure_ufw()
        fw_results = _fw.open_ports_for_mappings([str(p) for p in (spec.get("ports") or [])], comment=f"panel:{name or cid[:12]}")
    except Exception:
        pass
    return {"ok": True, "id": cid, "name": name or cid[:12], "pulled": pulled, "firewall": fw_results}


def _first_inspect(name: str) -> Dict[str, Any]:
    data = container_inspect(name)
    if isinstance(data, list) and data:
        return data[0]
    return data or {}


def _compose_info(insp: Dict[str, Any]):
    labels = (insp.get("Config") or {}).get("Labels") or {}
    working_dir = labels.get("com.docker.compose.project.working_dir")
    config_files = labels.get("com.docker.compose.project.config_files") or ""
    project = labels.get("com.docker.compose.project")
    if not project:
        return None
    first = [cf.strip() for cf in config_files.split(",") if cf.strip()]
    return {
        "project": project,
        "working_dir": working_dir,
        "config_file": first[0] if first else None,
        "config_files": first,
    }


def summarize_container(name: str) -> Dict[str, Any]:
    insp = _first_inspect(name)
    cfg = insp.get("Config") or {}
    host = insp.get("HostConfig") or {}
    ports = []
    for cport, binds in sorted((host.get("PortBindings") or {}).items()):
        for b in binds or []:
            hp = b.get("HostPort") or ""
            ports.append(f"{hp}:{cport}" if hp else cport)
    binds = [str(b) for b in (host.get("Binds") or [])]
    mounts = []
    for m in insp.get("Mounts") or []:
        mounts.append({
            "type": m.get("Type"),
            "source": m.get("Source") or m.get("Name") or "",
            "destination": m.get("Destination") or "",
            "rw": m.get("RW", True),
            "name": m.get("Name") or "",
        })
        # named volumes not already in Binds: surface as -v name:dest
        if m.get("Type") == "volume" and m.get("Name"):
            spec = f"{m['Name']}:{m.get('Destination','')}"
            if not m.get("RW", True):
                spec += ":ro"
            if spec not in binds:
                binds.append(spec)
    cmd_list = cfg.get("Cmd") or []
    return {
        "name": name,
        "id": (insp.get("Id") or "")[:12],
        "image": cfg.get("Image") or "",
        "status": insp.get("State", {}).get("Status") or "",
        "ports": ports,
        "env": list(cfg.get("Env") or []),
        "volumes": binds,
        "mounts": mounts,
        "cmd": shlex.join([str(x) for x in cmd_list]) if cmd_list else "",
        "entrypoint": cfg.get("Entrypoint") or [],
        "restart": (host.get("RestartPolicy") or {}).get("Name") or "no",
        "network": host.get("NetworkMode") or "",
        "privileged": bool(host.get("Privileged")),
        "user": cfg.get("User") or "",
        "working_dir": cfg.get("WorkingDir") or "",
        "devices": host.get("Devices") or [],
        "cap_add": host.get("CapAdd") or [],
        "compose": _compose_info(insp),
    }


def read_compose(name: str) -> Dict[str, Any]:
    comp = _compose_info(_first_inspect(name))
    if not comp or not comp.get("config_file"):
        raise FileNotFoundError("This container is not managed by Docker Compose (no compose file to edit). Use Edit & recreate instead.")
    path = comp["config_file"]
    from pathlib import Path as _P
    if not _P(path).is_file():
        raise FileNotFoundError(f"Compose file not found: {path}")
    return {"ok": True, "path": path, "working_dir": comp.get("working_dir"), "project": comp.get("project"), "content": _P(path).read_text()}


def write_compose(name: str, content: str) -> Dict[str, Any]:
    comp = _compose_info(_first_inspect(name))
    if not comp or not comp.get("config_file"):
        raise FileNotFoundError("This container is not managed by Docker Compose.")
    path = comp["config_file"]
    from pathlib import Path as _P
    # Only write inside allowed file roots or the panel apps dir
    from ..services import files_service as _fs
    _fs._resolve(path)  # raises PermissionError if outside roots
    _P(path).write_text(content)
    return {"ok": True, "path": path}


def compose_up(name: str) -> Dict[str, Any]:
    comp = _compose_info(_first_inspect(name))
    if not comp or not comp.get("config_file"):
        raise FileNotFoundError("This container is not managed by Docker Compose.")
    wd = comp.get("working_dir") or str(__import__("pathlib").Path(comp["config_file"]).parent)
    proc = subprocess.run(["docker", "compose", "-f", comp["config_file"], "up", "-d"], cwd=wd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[-2000:])
    return {"ok": True, "output": (proc.stdout + proc.stderr).strip()[-2000:]}


def recreate_container(name: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Recreate a plain (non-Compose) container with edited image/ports/env/
    volumes/cmd/restart, preserving network/privileged/devices/caps/user/
    workdir/entrypoint from the original inspect. Bind mounts and named
    volumes keep their data. Compose containers must be edited via compose.
    """
    insp = _first_inspect(name)
    if _compose_info(insp):
        raise ValueError("This container is managed by Docker Compose. Edit its compose file instead (Edit dialog shows it).")
    old = summarize_container(name)
    image = str(spec.get("image") or old["image"]).strip()
    if not image:
        raise ValueError("Image is required")
    # Pull if needed (clear error before destroying anything)
    if _docker("image", "inspect", image, timeout=30, check=False).returncode != 0:
        try:
            _docker("pull", image, timeout=600)
        except Exception as e:
            raise RuntimeError(f"Could not pull image '{image}': {e}. Check the name and connection. The old container was NOT changed.") from e

    args = ["run", "-d", "--name", name]
    restart = spec.get("restart") if spec.get("restart") is not None else old["restart"]
    if restart and restart != "no":
        args += ["--restart", str(restart)]
    ports = spec.get("ports") if spec.get("ports") is not None else old["ports"]
    for p in ports or []:
        if p:
            args += ["-p", str(p)]
    env = spec.get("env") if spec.get("env") is not None else old["env"]
    for e in env or []:
        if e:
            args += ["-e", str(e)]
    vols = spec.get("volumes") if spec.get("volumes") is not None else old["volumes"]
    for v in vols or []:
        if v:
            args += ["-v", str(v)]
    if old.get("network") and old["network"] not in ("default", ""):
        args += ["--network", old["network"]]
    if old.get("privileged"):
        args += ["--privileged"]
    for d in old.get("devices") or []:
        if isinstance(d, dict):
            s = d.get("PathOnHost", "")
            if d.get("PathInContainer") and d["PathInContainer"] != s:
                s += ":" + d["PathInContainer"]
            if d.get("CgroupPermissions"):
                s += ":" + d["CgroupPermissions"]
        else:
            s = str(d)
        if s:
            args += ["--device", s]
    for c in old.get("cap_add") or []:
        args += ["--cap-add", str(c)]
    if old.get("user"):
        args += ["--user", old["user"]]
    if old.get("working_dir"):
        args += ["-w", old["working_dir"]]
    entry = old.get("entrypoint") or []
    if len(entry) == 1:
        args += ["--entrypoint", str(entry[0])]
    args.append(image)
    cmd_spec = spec.get("cmd") if spec.get("cmd") is not None else old["cmd"]
    if cmd_spec:
        if isinstance(cmd_spec, str):
            try:
                args += shlex.split(cmd_spec)
            except Exception:
                args += cmd_spec.split()
        else:
            args += [str(x) for x in cmd_spec]

    # Stop + remove old (without -v so named/anon volume data survives), then run new
    _docker("stop", name, timeout=120, check=False)
    _docker("rm", name, timeout=60, check=False)
    try:
        r = _docker(*args, timeout=600)
    except RuntimeError as e:
        raise RuntimeError(f"Old container '{name}' was removed but the new one failed to start: {e}. Your bind-mounted/named-volume data is preserved - fix the settings above and create it again with the same name/volumes.") from e
    cid = r.stdout.strip()
    fw_results = []
    try:
        from . import firewall_service as _fw
        _fw.ensure_ufw()
        fw_results = _fw.open_ports_for_mappings([str(p) for p in (ports or [])], comment=f"panel:{name}")
    except Exception:
        pass
    return {"ok": True, "id": cid, "name": name, "firewall": fw_results}


def system_prune():
    r = _docker("system", "prune", "-f", timeout=300)
    return {"ok": True, "output": r.stdout.strip()}
