import os
import json
import re
import shutil
import subprocess
import secrets
from pathlib import Path
from typing import Dict, Any, List, Optional

from ..config import APPS_DIR

# App metadata stored as APPS_DIR/<name>/app.json
# Compose files stored in APPS_DIR/<name>/docker-compose.yml


def _slugify(name: str) -> str:
    name = name.strip().lower()
    name = re.sub(r'[^a-z0-9\-]+', '-', name)
    name = re.sub(r'-+', '-', name).strip('-')
    if not name:
        raise ValueError("Invalid name")
    return name


def _app_dir(name: str) -> Path:
    slug = _slugify(name)
    p = (APPS_DIR / slug).resolve()
    if APPS_DIR.resolve() not in p.parents and p != APPS_DIR.resolve():
        raise ValueError("Invalid path")
    return p


def _run(cmd, cwd=None, timeout=300, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or "Command failed")
    return r


def _docker_compose(args, cwd, timeout=300, check=True):
    # prefer docker compose v2
    if shutil.which("docker"):
        r = subprocess.run(["docker", "compose", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        if r.returncode == 0 or check:
            if check and r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout).strip())
            return r
    if shutil.which("docker-compose"):
        r = subprocess.run(["docker-compose", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip())
        return r
    raise RuntimeError("docker compose is not installed")


def list_apps():
    apps = []
    if not APPS_DIR.exists():
        return apps
    for p in sorted(APPS_DIR.iterdir()):
        if not p.is_dir():
            continue
        meta_path = p / "app.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            continue
        meta["name"] = p.name
        meta["dir"] = str(p)
        # status
        meta["status"] = _status(p)
        apps.append(meta)
    return apps


def _status(app_dir: Path):
    if not (app_dir / "docker-compose.yml").exists():
        return "no-compose"
    try:
        r = _docker_compose(["ps", "--format", "json"], cwd=str(app_dir), timeout=30, check=False)
        if r.returncode != 0:
            # fallback
            r2 = _docker_compose(["ps", "-q"], cwd=str(app_dir), timeout=30, check=False)
            if r2.returncode == 0 and r2.stdout.strip():
                return "running"
            return "stopped"
        out = r.stdout.strip()
        if not out:
            return "stopped"
        # can be JSON lines or a JSON array
        running = 0
        total = 0
        try:
            if out.startswith("["):
                items = json.loads(out)
            else:
                items = [json.loads(line) for line in out.splitlines() if line.strip()]
            for it in items:
                total += 1
                state = (it.get("State") or it.get("Status") or "").lower()
                if "running" in state or it.get("State") == "running":
                    running += 1
        except Exception:
            # unknown format but got output
            return "running"
        if total == 0:
            return "stopped"
        if running == total:
            return "running"
        if running > 0:
            return "partial"
        return "stopped"
    except Exception:
        return "unknown"


def get_app(name: str):
    p = _app_dir(name)
    meta_path = p / "app.json"
    if not meta_path.exists():
        raise FileNotFoundError("App not found")
    meta = json.loads(meta_path.read_text())
    meta["name"] = p.name
    meta["dir"] = str(p)
    meta["status"] = _status(p)
    compose = p / "docker-compose.yml"
    meta["compose"] = compose.read_text() if compose.exists() else ""
    # list files
    files = []
    for root, dirs, filenames in os.walk(p):
        dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__"}]
        for fn in filenames:
            full = Path(root) / fn
            rel = full.relative_to(p)
            try:
                size = full.stat().st_size
            except Exception:
                size = 0
            files.append({"path": str(rel), "size": size})
    meta["files"] = sorted(files, key=lambda x: x["path"])[:200]
    return meta


def create_app(spec: Dict[str, Any]):
    name = _slugify(spec.get("name", ""))
    kind = spec.get("kind", "website")  # website | game
    template = spec.get("template", "static-html")
    port = int(spec.get("port") or _suggest_port())
    p = _app_dir(name)
    if p.exists():
        raise ValueError("App already exists")
    p.mkdir(parents=True, exist_ok=False)
    (p / "data").mkdir(exist_ok=True)

    meta = {
        "kind": kind,
        "template": template,
        "port": port,
        "description": spec.get("description", ""),
        "created_by": "server-panel",
    }

    # Build template
    compose, files = _render_template(name, template, port, spec)
    (p / "docker-compose.yml").write_text(compose)
    for rel, content in files.items():
        fp = p / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content)

    (p / "app.json").write_text(json.dumps(meta, indent=2))
    return get_app(name)


def _suggest_port():
    # find a free-ish port in 8000-9000 range based on existing apps
    used = set()
    for a in list_apps():
        try:
            used.add(int(a.get("port")))
        except Exception:
            pass
    for port in range(8081, 9000):
        if port not in used:
            return port
    return 8081


def _render_template(name: str, template: str, port: int, spec: Dict[str, Any]):
    files = {}
    # ---------------- Websites ----------------
    if template == "static-html":
        files["site/index.html"] = f"""<!DOCTYPE html>
<html lang=\"en\">
<head>
  <meta charset=\"UTF-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\" />
  <title>{name}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0f172a; color: #e2e8f0; }}
    .card {{ padding: 2rem 2.5rem; background: #111827; border: 1px solid #243244; border-radius: 16px; max-width: 720px; }}
    h1 {{ margin: 0 0 0.5rem; color: #7dd3fc; }}
    p {{ line-height: 1.6; color: #cbd5e1; }}
    code {{ background: #0b1220; padding: 0.2rem 0.4rem; border-radius: 6px; }}
  </style>
</head>
<body>
  <div class=\"card\">
    <h1>{name}</h1>
    <p>Your website is running. Edit <code>site/index.html</code> in the app folder to get started.</p>
    <p>Served by Nginx inside a Docker container.</p>
  </div>
</body>
</html>
"""
        compose = f"""services:
  web:
    image: nginx:alpine
    container_name: app-{name}
    ports:
      - "{port}:80"
    volumes:
      - ./site:/usr/share/nginx/html:ro
    restart: unless-stopped
"""
        return compose, files

    if template == "python-flask":
        files["app/app.py"] = f"""from flask import Flask, jsonify

app = Flask(__name__)

@app.get('/')
def home():
    return '''
    <html><head><title>{name}</title>
    <style>body{{font-family:system-ui;margin:40px;background:#0f172a;color:#e2e8f0}} h1{{color:#7dd3fc}} .box{{background:#111827;padding:24px;border-radius:12px;max-width:760px}}</style>
    </head><body><div class="box">
    <h1>{name}</h1>
    <p>Your Python (Flask) app is running inside Docker.</p>
    <p>Edit <code>app/app.py</code> and restart the app from the panel.</p>
    <p><a href="/api/health" style="color:#7dd3fc">Health check</a></p>
    </div></body></html>
    '''

@app.get('/api/health')
def health():
    return jsonify(status='ok', app='{name}')

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8000)
"""
        files["app/requirements.txt"] = "flask==3.0.3\ngunicorn==22.0.0\n"
        files["Dockerfile"] = """FROM python:3.12-slim
WORKDIR /app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .
EXPOSE 8000
CMD ["gunicorn", "-b", "0.0.0.0:8000", "app:app"]
"""
        compose = f"""services:
  web:
    build: .
    container_name: app-{name}
    ports:
      - "{port}:8000"
    volumes:
      - ./app:/app
    restart: unless-stopped
"""
        return compose, files

    if template == "node-express":
        files["app/package.json"] = json.dumps({
            "name": name,
            "version": "1.0.0",
            "main": "server.js",
            "scripts": {"start": "node server.js"},
            "dependencies": {"express": "^4.19.2"}
        }, indent=2)
        files["app/server.js"] = f"""const express = require('express');
const app = express();
const port = 3000;

app.get('/', (req, res) => {{
  res.send(`<!html><html><head><title>{name}</title>
  <style>body{{font-family:system-ui;margin:40px;background:#0f172a;color:#e2e8f0}} h1{{color:#86efac}} .box{{background:#111827;padding:24px;border-radius:12px;max-width:760px}}</style>
  </head><body><div class="box"><h1>{name}</h1><p>Your Node.js (Express) app is running inside Docker.</p><p>Edit <code>app/server.js</code> and restart the app.</p><p><a href="/api/health" style="color:#86efac">Health check</a></p></div></body></html>`);
}});

app.get('/api/health', (req, res) => res.json({{ status: 'ok', app: '{name}' }}));

app.listen(port, '0.0.0.0', () => console.log(`{name} listening on ${{port}}`));
"""
        files["Dockerfile"] = """FROM node:20-alpine
WORKDIR /app
COPY app/package*.json ./
RUN npm install --omit=dev
COPY app/ .
EXPOSE 3000
CMD ["npm", "start"]
"""
        compose = f"""services:
  web:
    build: .
    container_name: app-{name}
    ports:
      - "{port}:3000"
    volumes:
      - ./app:/app
      - /app/node_modules
    restart: unless-stopped
"""
        return compose, files

    # ---------------- Game servers ----------------
    if template == "minecraft":
        # itzg image is widely used and easy
        mem = spec.get("memory") or "2G"
        files["README.txt"] = "Minecraft server (itzg/minecraft-server).\nData is stored in ./data.\nEdit environment in docker-compose.yml to change version/type.\n"
        compose = f"""services:
  minecraft:
    image: itzg/minecraft-server:latest
    container_name: game-{name}
    ports:
      - "{port}:25565"
    environment:
      EULA: "TRUE"
      TYPE: "PAPER"
      MEMORY: "{mem}"
      MOTD: "{name} - managed by Server Panel"
    volumes:
      - ./data:/data
    restart: unless-stopped
    tty: true
    stdin_open: true
"""
        return compose, files

    if template == "valheim":
        files["README.txt"] = "Valheim server (lloesche/valheim-server).\nData stored in ./data and ./config.\nIMPORTANT: set SERVER_PASS (min 5 chars) and update SERVER_NAME/WORLD_NAME in docker-compose.yml.\n"
        server_pass = spec.get("server_pass") or secrets.token_urlsafe(6)
        compose = f"""services:
  valheim:
    image: lloesche/valheim-server:latest
    container_name: game-{name}
    ports:
      - "{port}:2456/udp"
      - "{port+1}:2457/udp"
      - "{port+2}:2458/udp"
    environment:
      SERVER_NAME: "{name}"
      WORLD_NAME: "{name}"
      SERVER_PASS: "{server_pass}"
      SERVER_PUBLIC: "false"
    volumes:
      - ./config:/config
      - ./data:/opt/valheim
    restart: unless-stopped
"""
        return compose, files

    if template == "factorio":
        files["README.txt"] = "Factorio server (factoriotools/factorio).\nData stored in ./data.\n"
        compose = f"""services:
  factorio:
    image: factoriotools/factorio:stable
    container_name: game-{name}
    ports:
      - "{port}:34197/udp"
      - "{port+10000}:27015/tcp"
    volumes:
      - ./data:/factorio
    restart: unless-stopped
"""
        return compose, files

    if template == "cs2":
        # SteamCMD-based CS2 image; requires accepting steamcmd license, large download
        files["README.txt"] = "Counter-Strike 2 dedicated server (cm2network/cs2).\nRequires Steam Game Server Login Token (GSLT) for internet listing.\nData stored in ./data.\n"
        compose = f"""services:
  cs2:
    image: cm2network/cs2:latest
    container_name: game-{name}
    ports:
      - "{port}:27015/tcp"
      - "{port}:27015/udp"
      - "{port+10}:27020/udp"
    environment:
      SRCDS_TOKEN: "{spec.get('gslt','')}"
      CS2_SERVERNAME: "{name}"
      CS2_PORT: "27015"
      CS2_MAXPLAYERS: "16"
    volumes:
      - ./data:/home/steam/cs2-dedicated/
    restart: unless-stopped
"""
        return compose, files

    if template == "steamcmd-generic":
        files["README.txt"] = "Generic SteamCMD server container.\nSet STEAMAPPID and command in docker-compose.yml.\nUses cm2network/steamcmd base.\n"
        appid = spec.get("steam_appid") or "740"  # default csgo appid placeholder
        compose = f"""services:
  steamcmd:
    image: cm2network/steamcmd:root
    container_name: game-{name}
    ports:
      - "{port}:{port}/udp"
      - "{port}:{port}/tcp"
    environment:
      STEAMAPPID: "{appid}"
    volumes:
      - ./data:/home/steam/steamcmd/data
    command: ["/bin/bash", "-c", "echo 'Configure this container in docker-compose.yml (STEAMAPPID/command/ports) then restart.' && sleep infinity"]
    restart: unless-stopped
"""
        return compose, files

    if template == "samba-fileserver":
        user = spec.get("smb_user") or "void"
        pw = spec.get("smb_pass") or "changeme"
        share = spec.get("share_name") or "share"
        files["README.txt"] = (
            "Samba file server (dockurr/samba).\n"
            f"Share name: {share}\n"
            f"User: {user}\n"
            f"Password: {pw}\n\n"
            "Data is stored in ./data and shared over SMB.\n"
            f"Connect from Windows: \\\\<server-ip>\\{share}\n"
            f"Connect from Linux: smb://<server-ip>/{share}\n\n"
            "IMPORTANT: Change the password in docker-compose.yml before exposing to your network.\n"
            "Port 445 is used by SMB.\n"
        )
        compose = f"""services:
  samba:
    image: dockurr/samba:latest
    container_name: app-{name}
    environment:
      NAME: "{share}"
      USER: "{user}"
      PASS: "{pw}"
    ports:
      - "{port}:445"
    volumes:
      - ./data:/storage
    restart: unless-stopped
"""
        return compose, files

    # Fallback: static
    return _render_template(name, "static-html", port, spec)


def update_compose(name: str, content: str):
    p = _app_dir(name)
    if not p.exists():
        raise FileNotFoundError("App not found")
    (p / "docker-compose.yml").write_text(content)
    return {"ok": True}


def _validate_compose(content: str):
    """Validate compose YAML. Returns parsed dict ({} if PyYAML unavailable -> basic checks only)."""
    if not content or not content.strip():
        raise ValueError("Compose file is empty")
    if len(content) > 1_000_000:
        raise ValueError("Compose file is too large (1 MB limit)")
    try:
        import yaml  # type: ignore
    except Exception:
        yaml = None
    if yaml is not None:
        try:
            data = yaml.safe_load(content)
        except Exception as e:
            raise ValueError(f"Invalid YAML: {e}") from e
        if not isinstance(data, dict) or not isinstance(data.get("services"), dict) or not data.get("services"):
            raise ValueError("Not a valid Docker Compose file: top-level 'services:' with at least one service is required")
        return data
    if not re.search(r"(?m)^services\s*:", content):
        raise ValueError("Not a valid Docker Compose file: top-level 'services:' is required")
    return {}


def _extract_first_port(content: str, parsed: Dict[str, Any]) -> Optional[int]:
    # Prefer structured parse
    try:
        for svc in (parsed.get("services") or {}).values():
            if not isinstance(svc, dict):
                continue
            for p in svc.get("ports") or []:
                s = str(p)
                m = re.search(r"(?:^|:)([0-9]{1,5})(?::[0-9]{1,5})?(?:/(?:tcp|udp))?$", s.strip().strip('"\''))
                # forms: "8080:80", "127.0.0.1:8080:80", 8080
                parts = s.strip().strip('"\'').split("/")
                core = parts[0]
                seg = core.split(":")
                host = seg[0] if len(seg) == 1 else seg[-2]
                if host.isdigit():
                    return int(host)
    except Exception:
        pass
    m = re.search(r"(?m)^\s*-\s*[\"']?(?:[0-9.]+:)?([0-9]{1,5}):[0-9]{1,5}", content)
    return int(m.group(1)) if m else None


def import_compose(spec: Dict[str, Any]):
    """
    Import a user-supplied docker-compose.yml/.yaml (pasted, uploaded, or a
    path already on the server) as a managed app under data/apps/<name>/.
    spec: {name, compose?, compose_path?, port?, description?, autostart?}
    Your original server-side file (if compose_path used) is left untouched.
    """
    name = _slugify(spec.get("name") or "")
    content = spec.get("compose")
    compose_path = spec.get("compose_path")
    if (not content or not str(content).strip()) and compose_path:
        from . import files_service as _fs
        p = _fs._resolve(str(compose_path))
        if not p.is_file():
            raise FileNotFoundError(f"Compose file not found on server: {compose_path}")
        content = p.read_text(errors="replace")
    if not content or not str(content).strip():
        raise ValueError("No compose content given - paste YAML, upload a .yml file, or give a server path")
    content = str(content)
    if not content.endswith("\n"):
        content += "\n"
    parsed = _validate_compose(content)

    p = _app_dir(name)
    if p.exists():
        raise ValueError(f"An app named '{name}' already exists")
    p.mkdir(parents=True, exist_ok=False)
    (p / "data").mkdir(exist_ok=True)
    (p / "docker-compose.yml").write_text(content)

    port = spec.get("port")
    if port is None:
        port = _extract_first_port(content, parsed)
    low = content.lower()
    kind = "game" if any(k in low for k in ("minecraft", "valheim", "factorio", "cs2", "steamcmd", "terraria")) else "website"
    meta = {
        "kind": kind,
        "template": "custom-compose",
        "port": int(port) if port else None,
        "description": spec.get("description") or "Imported Docker Compose file",
        "created_by": "server-panel-import",
        "source_path": str(compose_path) if compose_path else None,
    }
    (p / "app.json").write_text(json.dumps(meta, indent=2))
    result = get_app(name)
    if spec.get("autostart"):
        try:
            app_action(name, "up")
            result = get_app(name)
            result["autostarted"] = True
        except Exception as e:
            result["autostart_error"] = str(e)
    return result


def app_action(name: str, action: str):
    p = _app_dir(name)
    if not p.exists():
        raise FileNotFoundError("App not found")
    if action == "up":
        _docker_compose(["up", "-d", "--build"], cwd=str(p), timeout=900)
        try:
            from . import firewall_service as _fw
            _fw.sync_all_container_ports()
        except Exception:
            pass
    elif action == "down":
        _docker_compose(["down"], cwd=str(p), timeout=120)
    elif action == "restart":
        _docker_compose(["restart"], cwd=str(p), timeout=120)
    elif action == "pull":
        _docker_compose(["pull"], cwd=str(p), timeout=900)
    elif action == "logs":
        r = _docker_compose(["logs", "--tail", "200", "--timestamps"], cwd=str(p), timeout=60, check=False)
        text = (r.stdout or "") + (r.stderr or "")
        return {"ok": True, "logs": text[-200000:]}
    elif action == "delete":
        # stop then remove dir (sudo fallback for root-owned container data)
        _docker_compose(["down", "-v"], cwd=str(p), timeout=120, check=False)
        from .files_service import _force_rm
        _force_rm(p)
        return {"ok": True}
    else:
        raise ValueError("Invalid action")
    return {"ok": True, "status": _status(p)}


def get_logs(name: str, tail: int = 200):
    p = _app_dir(name)
    r = _docker_compose(["logs", "--tail", str(tail), "--timestamps"], cwd=str(p), timeout=60, check=False)
    text = (r.stdout or "") + (r.stderr or "")
    return {"logs": text[-200000:]}


def list_templates():
    return [
        {"id": "static-html", "kind": "website", "name": "Static HTML (Nginx)", "description": "Simple static website served by Nginx. Great for a home page or landing page."},
        {"id": "python-flask", "kind": "website", "name": "Python (Flask)", "description": "Python web app with Flask + Gunicorn. Edit app.py and restart."},
        {"id": "node-express", "kind": "website", "name": "Node.js (Express)", "description": "Node.js web app with Express. Edit server.js and restart."},
        {"id": "samba-fileserver", "kind": "website", "name": "File Server (Samba/SMB)", "description": "Network file share (SMB) for your home network. Stores files in ./data."},
        {"id": "minecraft", "kind": "game", "name": "Minecraft (Paper)", "description": "Minecraft server using itzg/minecraft-server. Easy version/type config."},
        {"id": "valheim", "kind": "game", "name": "Valheim", "description": "Valheim dedicated server. Configure name/password in compose."},
        {"id": "factorio", "kind": "game", "name": "Factorio", "description": "Factorio dedicated server (stable)."},
        {"id": "cs2", "kind": "game", "name": "Counter-Strike 2", "description": "CS2 dedicated server (SteamCMD-based). Large download; GSLT optional."},
        {"id": "steamcmd-generic", "kind": "game", "name": "Generic SteamCMD", "description": "Base SteamCMD container you can customize for other Steam servers."},
    ]
