import os
import json
import re
import shutil
import subprocess
import secrets
from pathlib import Path
from typing import Dict, Any, List, Optional

from ..config import APPS_DIR, DATA_DIR

CUSTOM_TEMPLATES_FILE = DATA_DIR / "custom-templates.json"
# User-provided Docker projects live here, one folder per project; the
# Customs page (customs service) runs them in place via Docker Compose.
CUSTOM_IMAGES_DIR = Path.home() / "custom-docker-images"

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


def _published_tcp_ports(containers) -> List[int]:
    """Host TCP ports actually published by the app's running/stopped containers."""
    names = [c for c in (containers or []) if c]
    if not names:
        return []
    ports: List[int] = []
    try:
        r = subprocess.run(["docker", "inspect", *names], capture_output=True, text=True, timeout=20)
        if r.returncode != 0 or not r.stdout.strip():
            return []
        for insp in json.loads(r.stdout):
            net = insp.get("NetworkSettings") or {}
            for cport, binds in (net.get("Ports") or {}).items():
                if not str(cport).endswith("/tcp"):
                    continue
                for b in binds or []:
                    hp = str((b or {}).get("HostPort") or "")
                    if hp.isdigit() and int(hp) not in ports:
                        ports.append(int(hp))
    except Exception:
        pass
    return ports


def _public_url(port, containers=None) -> Optional[str]:
    """Open-site URL: the app's proxy host (Traefik domain) if one targets
    this app's published port(s), else http://<server-ipv4>:<host-port>/."""
    try:
        meta_port = int(port)
    except (TypeError, ValueError):
        meta_port = 0
    published = _published_tcp_ports(containers)
    # Prefer the port the container actually publishes (compose edits can
    # change it without updating app.json), then the recorded app port.
    candidates = list(published)
    if meta_port > 0 and meta_port not in candidates:
        candidates.append(meta_port)
    if not candidates:
        return None
    direct_port = meta_port if meta_port in published else (published[0] if published else meta_port)
    from . import proxy_service, system_service
    ip = system_service.primary_ipv4()
    for p in candidates:
        proxied = proxy_service.url_for_local_port(p, server_ip=ip)
        if proxied:
            return proxied
    if not direct_port:
        return None
    return f"http://{ip}:{direct_port}/" if ip else None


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
        # status + the docker container names this app owns (used by the
        # panel UI to merge apps + plain containers into one list
        # without showing an app's containers twice)
        meta["status"] = _status(p)
        meta["containers"] = _container_names(p)
        meta["url"] = _public_url(meta.get("port"), meta.get("containers"))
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


def _container_names(app_dir: Path):
    """Container names belonging to this app's compose project ([] if none)."""
    compose = app_dir / "docker-compose.yml"
    if not compose.exists():
        return []
    try:
        r = _docker_compose(["ps", "-a", "--format", "json"], cwd=str(app_dir), timeout=30, check=False)
        if r.returncode != 0 or not (r.stdout or "").strip():
            return []
        out = r.stdout.strip()
        items = json.loads(out) if out.startswith("[") else [json.loads(line) for line in out.splitlines() if line.strip()]
        names = []
        for it in items:
            for key in ("Name", "Names", "name"):
                v = it.get(key)
                if v:
                    if isinstance(v, list):
                        names.extend(str(x).lstrip("/") for x in v)
                    else:
                        names.append(str(v).lstrip("/"))
                    break
        return names
    except Exception:
        return []

def get_app(name: str):
    p = _app_dir(name)
    meta_path = p / "app.json"
    if not meta_path.exists():
        raise FileNotFoundError("App not found")
    meta = json.loads(meta_path.read_text())
    meta["name"] = p.name
    meta["dir"] = str(p)
    meta["status"] = _status(p)
    meta["containers"] = _container_names(p)
    meta["url"] = _public_url(meta.get("port"), meta.get("containers"))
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

    # Build template (folder preset, saved custom template, or built-in)
    _folder_src = None
    if isinstance(template, str) and template.startswith("folder:"):
        _slug = template.split(":", 1)[1]
        if not re.match(r"^[A-Za-z0-9_.-]+$", _slug or ""):
            raise ValueError("Invalid custom folder preset")
        _folder_src = CUSTOM_IMAGES_DIR / _slug
        if not _folder_src.is_dir():
            raise ValueError(f"Custom folder preset not found: {_slug}")
    if _folder_src is not None:
        import shutil as _shutil
        _shutil.copytree(_folder_src, p, dirs_exist_ok=True,
                         ignore=_shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".venv"))
        _existing = p / "docker-compose.yml"
        if _existing.exists():
            compose = _folder_compose_transform(_existing.read_text(errors="ignore"), name, port, spec)
            _existing.write_text(compose)
        else:
            _expose = 80
            _df = p / "Dockerfile"
            if _df.exists():
                _m = re.search(r"(?mi)^EXPOSE\s+(\d+)", _df.read_text(errors="ignore"))
                if _m:
                    _expose = int(_m.group(1))
            compose = f"""services:
  app:
    build: .
    image: smp-{name}:latest
    container_name: app-{name}
    ports:
      - "{port}:{_expose}"
    restart: unless-stopped
"""
            _existing.write_text(compose)
        files = {}
    elif isinstance(template, str) and template.startswith("custom:"):
        ct = _custom_template_by_id(template)
        if not ct:
            raise ValueError(f"Custom template not found: {template}")
        kind = ct.get("kind") or kind
        meta["kind"] = kind
        compose = ct.get("compose") or ""
        files = dict(ct.get("files") or {})
        if not spec.get("port"):
            try:
                extracted = _extract_first_port(compose, _validate_compose(compose))
            except Exception:
                extracted = None
            if extracted:
                meta["port"] = extracted
    else:
        compose, files = _render_template(name, template, port, spec)
    (p / "docker-compose.yml").write_text(compose)
    for rel, content in files.items():
        fp = (p / rel).resolve()
        if p.resolve() not in fp.parents and fp != p.resolve():
            continue  # refuse path traversal from template files
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content)
        if rel.endswith("/acme.json") or rel.endswith("traefik.env"):
            try:
                import os as _os
                _os.chmod(fp, 0o600)
            except OSError:
                pass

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
        # Standard Python layout: app/server.py is the entrypoint
        # (`python server.py`, binds 0.0.0.0:8000). Users replace it with
        # their own app or pick another .py via Manage -> Python entrypoint.
        files["app/server.py"] = f"""from flask import Flask, jsonify

app = Flask(__name__)

@app.get('/')
def home():
    return '''
    <html><head><title>{name}</title>
    <style>body{{font-family:system-ui;margin:40px;background:#0f172a;color:#e2e8f0}} h1{{color:#7dd3fc}} .box{{background:#111827;padding:24px;border-radius:12px;max-width:760px}}</style>
    </head><body><div class="box">
    <h1>{name}</h1>
    <p>Your Python (Flask) app is running inside Docker.</p>
    <p>Replace <code>server.py</code> with your own code (it must listen on <code>0.0.0.0:8000</code>), add dependencies to <code>requirements.txt</code>, then restart from Manage.</p>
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
        files["README.txt"] = "Python web app.\n\nStandard entrypoint: server.py (started with `python server.py`, must bind 0.0.0.0:8000). Replace app/server.py with your own Flask (or plain http.server) app, list dependencies in app/requirements.txt, then restart the app (Manage popup). To run a different .py file instead, set it under Manage -> Python entrypoint. Upload/unzip your project files into the app/ folder (Files page or Manage -> Open in Files).\n"
        files["Dockerfile"] = """FROM python:3.12-slim
WORKDIR /app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .
EXPOSE 8000
CMD ["python", "server.py"]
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

    if template == "wordpress":
        db_pass = spec.get("db_pass") or secrets.token_urlsafe(12)
        files["README.txt"] = "WordPress + MariaDB.\nDatabase password (generated): " + db_pass + "\nChange it in docker-compose.yml (both services) before exposing publicly.\n"
        compose = f"""services:
  db:
    image: mariadb:11
    container_name: app-{name}-db
    environment:
      MARIADB_DATABASE: "wordpress"
      MARIADB_USER: "wordpress"
      MARIADB_PASSWORD: "{db_pass}"
      MARIADB_ROOT_PASSWORD: "{db_pass}"
    volumes:
      - ./dbdata:/var/lib/mysql
    restart: unless-stopped
  web:
    image: wordpress:latest
    container_name: app-{name}
    depends_on:
      - db
    ports:
      - "{port}:80"
    environment:
      WORDPRESS_DB_HOST: "db:3306"
      WORDPRESS_DB_USER: "wordpress"
      WORDPRESS_DB_PASSWORD: "{db_pass}"
      WORDPRESS_DB_NAME: "wordpress"
    volumes:
      - ./wpdata:/var/www/html
    restart: unless-stopped
"""
        return compose, files

    if template == "uptime-kuma":
        files["README.txt"] = "Uptime Kuma monitoring. Open the site and create the first admin account.\nData is stored in ./data.\n"
        compose = f"""services:
  uptime-kuma:
    image: louislam/uptime-kuma:1
    container_name: app-{name}
    ports:
      - "{port}:3001"
    volumes:
      - ./data:/app/data
    restart: unless-stopped
"""
        return compose, files

    if template == "jellyfin":
        files["README.txt"] = "Jellyfin media server. Put media in ./media (host path ./media is mounted at /media in the container).\nOpen the site to create the first admin/server wizard.\n"
        files["media/.keep"] = ""
        compose = f"""services:
  jellyfin:
    image: jellyfin/jellyfin:latest
    container_name: app-{name}
    ports:
      - "{port}:8096"
    environment:
      TZ: "{spec.get('tz') or 'UTC'}"
    volumes:
      - ./config:/config
      - ./cache:/cache
      - ./media:/media
    restart: unless-stopped
"""
        return compose, files

    if template == "vaultwarden":
        files["README.txt"] = "Vaultwarden (Bitwarden-compatible). Register the first account to become owner, then consider disabling signups in docker-compose.yml (SIGNUPS_ALLOWED=false).\n"
        compose = f"""services:
  vaultwarden:
    image: vaultwarden/server:latest
    container_name: app-{name}
    ports:
      - "{port}:80"
    volumes:
      - ./data:/data
    restart: unless-stopped
"""
        return compose, files

    if template == "filebrowser":
        files["README.txt"] = "File Browser. Files served from ./files (mounted at /srv).\nDefault first-login is usually admin/admin on a fresh database - change it immediately, or create users with: docker compose exec web filebrowser users add <name> <pass> --perm.admin\n"
        files["files/.keep"] = ""
        compose = f"""services:
  web:
    image: filebrowser/filebrowser:latest
    container_name: app-{name}
    ports:
      - "{port}:80"
    volumes:
      - ./files:/srv
      - ./dbdata:/database
    restart: unless-stopped
"""
        return compose, files

    if template == "gitea":
        files["README.txt"] = "Gitea git server. SSH port is published as host port (panel port + 22).\nData is stored in ./data.\n"
        compose = f"""services:
  gitea:
    image: gitea/gitea:latest
    container_name: app-{name}
    ports:
      - "{port}:3000"
      - "{port + 22}:22"
    environment:
      USER_UID: "1000"
      USER_GID: "1000"
    volumes:
      - ./data:/data
    restart: unless-stopped
"""
        return compose, files


    if template == "nextcloud":
        db_pass = spec.get("db_pass") or secrets.token_urlsafe(12)
        files["README.txt"] = "Nextcloud (Apache) + MariaDB. Open http://<server-ip>:" + str(port) + " and create the admin account. Database password is in docker-compose.yml (DB_PASS).\n"
        compose = f"""services:
  app:
    image: nextcloud:apache
    container_name: app-{name}
    ports:
      - "{port}:80"
    volumes:
      - ./data:/var/www/html/data
    environment:
      MYSQL_HOST: db
      MYSQL_DATABASE: nextcloud
      MYSQL_USER: nextcloud
      MYSQL_PASSWORD: "{db_pass}"
    depends_on:
      - db
    restart: unless-stopped
  db:
    image: mariadb:11
    container_name: app-{name}-db
    volumes:
      - ./dbdata:/var/lib/mysql
    environment:
      MARIADB_ROOT_PASSWORD: "{db_pass}"
      MARIADB_DATABASE: nextcloud
      MARIADB_USER: nextcloud
      MARIADB_PASSWORD: "{db_pass}"
    restart: unless-stopped
"""
        return compose, files

    if template == "mealie":
        files["README.txt"] = "Mealie recipe manager. First start creates an account (default admin: change.me@example.com / changeme — change the password immediately). Data in ./data.\n"
        compose = f"""services:
  app:
    image: ghcr.io/mealie-recipes/mealie:latest
    container_name: app-{name}
    ports:
      - "{port}:9000"
    volumes:
      - ./data:/app/data
    restart: unless-stopped
"""
        return compose, files

    if template == "syncthing":
        files["README.txt"] = "Syncthing file sync. Web UI on the app port (set a GUI password in Settings). Sync folders go to ./data.\n"
        compose = f"""services:
  app:
    image: syncthing/syncthing:latest
    container_name: app-{name}
    hostname: {name}
    ports:
      - "{port}:8384"
    volumes:
      - ./data:/var/syncthing
    environment:
      PUID: "1000"
      PGID: "1000"
    restart: unless-stopped
"""
        return compose, files

    if template == "adguard-home":
        files["README.txt"] = "AdGuard Home DNS filtering. Setup wizard: web interface port 3000 (mapped to the app port), DNS port 53 (published on 53/tcp+udp — check nothing else uses 53 first). Point your router/devices' DNS at this server.\n"
        compose = f"""services:
  app:
    image: adguard/adguardhome:latest
    container_name: app-{name}
    ports:
      - "{port}:3000"
      - "53:53/tcp"
      - "53:53/udp"
    volumes:
      - ./work:/opt/adguardhome/work
      - ./conf:/opt/adguardhome/conf
    restart: unless-stopped
"""
        return compose, files

    if template == "watchtower":
        files["README.txt"] = "Watchtower: automatically updates running containers daily (cleanup removes old images). It can restart containers if an update breaks them — check logs after the first runs.\n"
        compose = f"""services:
  app:
    image: containrrr/watchtower:latest
    container_name: app-{name}
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      TZ: "UTC"
    command: --cleanup --interval 86400
    restart: unless-stopped
"""
        return compose, files

    if template == "satisfactory":
        files["README.txt"] = "Satisfactory dedicated server (wolveix image). ~8 GB download on first start; 8-16 GB RAM recommended. Saves/config in ./data (=/config in container). Ports: game 7777/udp (app port), beacon/query 8888 (app port +1 udp, +2 tcp).\n"
        compose = f"""services:
  app:
    image: wolveix/satisfactory-server:latest
    container_name: game-{name}
    ports:
      - "{port}:7777/udp"
      - "{port+1}:8888/udp"
      - "{port+2}:8888/tcp"
    volumes:
      - ./data:/config
    environment:
      PUID: "1000"
      PGID: "1000"
    restart: unless-stopped
    tty: true
    stdin_open: true
"""
        return compose, files

    if template == "rust":
        rcon_pass = spec.get("rcon_pass") or secrets.token_urlsafe(10)
        files["README.txt"] = "Rust server (didstopia image): installs/updates on startup (large download). Game port = app port (udp+tcp), query = +1/udp, RCON = +2/tcp with the password in docker-compose.yml (RUST_RCON_PASSWORD). Server files persist in ./data.\n"
        compose = f"""services:
  app:
    image: didstopia/rust-server:latest
    container_name: game-{name}
    ports:
      - "{port}:28015/udp"
      - "{port}:28015/tcp"
      - "{port+1}:28016/udp"
      - "{port+2}:28082/tcp"
    volumes:
      - ./data/identity:/steamcmd/rust/server/docker
      - ./data/serverfiles:/steamcmd/rust
    environment:
      RUST_SERVER_NAME: "{name}"
      RUST_SERVER_SEED: "12345"
      RUST_SERVER_WORLDSIZE: "3500"
      RUST_SERVER_MAXPLAYERS: "50"
      RUST_RCON_PORT: "28082"
      RUST_RCON_PASSWORD: "{rcon_pass}"
    restart: unless-stopped
    tty: true
    stdin_open: true
"""
        return compose, files

    if template == "terraria":
        files["README.txt"] = "Terraria server (ryshe image, vanilla). First start auto-creates a medium world (size 2) in ./world — change the command in docker-compose.yml (-autocreate 1/2/3, add -password <pw> and -motd) before first start if you want options. Port: app port -> 7777/tcp.\n"
        compose = f"""services:
  app:
    image: ryshe/terraria:latest
    container_name: game-{name}
    ports:
      - "{port}:7777/tcp"
    volumes:
      - ./world:/root/.local/share/Terraria/Worlds
    command: ["-world", "/root/.local/share/Terraria/Worlds/{name}.wld", "-autocreate", "2"]
    restart: unless-stopped
    tty: true
    stdin_open: true
"""
        return compose, files

    if template == "wg-easy":
        files["README.txt"] = "WireGuard VPN server with web UI (wg-easy).\nFirst visit: the setup wizard creates your admin user. Web UI port = app port; WireGuard listens on UDP 51820 (published fixed). Create clients in the UI and download/QR their configs. The panel opens published container ports in UFW when the app starts; for access from outside your LAN also forward UDP 51820 on your router to this server.\n"
        compose = f"""services:
  app:
    image: ghcr.io/wg-easy/wg-easy:15
    container_name: app-{name}
    ports:
      - "{port}:51821/tcp"
      - "51820:51820/udp"
    volumes:
      - ./data:/etc/wireguard
      - /lib/modules:/lib/modules:ro
    cap_add:
      - NET_ADMIN
      - SYS_MODULE
    sysctls:
      - net.ipv4.ip_forward=1
      - net.ipv4.conf.all.src_valid_mark=1
      - net.ipv6.conf.all.disable_ipv6=0
      - net.ipv6.conf.all.forwarding=1
      - net.ipv6.conf.default.forwarding=1
    restart: unless-stopped
    networks:
      wg:
        ipv4_address: 10.42.42.42
        ipv6_address: fdcc:ad94:bacf:61a4::2a
    # Official wg-easy network: IPv6-enabled bridge. WITHOUT this the
    # container has no IPv6 upstream route and client IPv6 traffic
    # (AllowedIPs ::/0 in every client config) is silently dropped —
    # phones then show "connected, no internet" while IPv4 works.
networks:
  wg:
    driver: bridge
    enable_ipv6: true
    ipam:
      driver: default
      config:
        - subnet: 10.42.42.0/24
        - subnet: fdcc:ad94:bacf:61a4::/64
"""
        return compose, files

    if template == "crafty-controller":
        files["README.txt"] = "Crafty Controller (Minecraft server manager, web panel).\nOpen https://<server-ip>:" + str(port) + " (HTTPS with a self-signed cert - accept the warning). First login: user admin, password is generated on first start in ./config/default-creds.txt (check logs / Files). Create your Minecraft servers inside Crafty; give them ports inside the published 25500-25600 range (25565 is in it). Bedrock uses 19132/udp (published fixed). Dynmap (8123) is not published by default - add the mapping in docker-compose.yml if you use the Dynmap plugin. Data: ./servers, ./config, ./backups, ./logs, ./import.\n"
        compose = f"""services:
  app:
    image: registry.gitlab.com/crafty-controller/crafty-4:latest
    container_name: app-{name}
    ports:
      - "{port}:8443"
      - "19132:19132/udp"
      - "25500-25600:25500-25600"
    volumes:
      - ./backups:/crafty/backups
      - ./logs:/crafty/logs
      - ./servers:/crafty/servers
      - ./config:/crafty/app/config
      - ./import:/crafty/import
    environment:
      TZ: "Europe/Amsterdam"
    restart: unless-stopped
"""
        return compose, files

    if template == "cloudflare-tunnel":
        token = spec.get("tunnel_token") or "PASTE_YOUR_TUNNEL_TOKEN_HERE"
        files["README.txt"] = "Cloudflare Tunnel connector (cloudflared).\nSetup: Cloudflare Zero Trust dashboard -> Networks -> Tunnels -> create/select your tunnel -> copy the connector token -> paste it as TUNNEL_TOKEN in docker-compose.yml (Manage popup -> Save & restart). Then add Public Hostname routes in Cloudflare (e.g. app.example.com -> http://host.docker.internal:8081 for a service on this server, or http://<server-LAN-IP>:<port>). No inbound ports need opening on your router.\n"
        compose = f"""services:
  app:
    image: cloudflare/cloudflared:latest
    container_name: app-{name}
    command: tunnel --no-autoupdate run
    environment:
      TUNNEL_TOKEN: "{token}"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    restart: unless-stopped
"""
        return compose, files

    if template == "traefik-proxy":
        files["README.txt"] = (
            "Traefik reverse proxy (managed by this panel).\n"
            "Managed from the panel Settings page: set ACME email /\n"
            "Cloudflare API token / wildcard domain on the Settings page; the panel generates traefik.yml\n"
            "and dynamic/dynamic.yml and writes CF_DNS_API_TOKEN into traefik.env.\n"
            "IMPORTANT: only one proxy can own ports 80/443 - this app uses host\n"
            "networking so it binds them directly, like a native systemd service.\n"
            "Docker-label auto-discovery: providers.docker is on with exposedByDefault=false,\n"
            "so containers need traefik.enable=true labels to be routed automatically.\n"
        )
        files["traefik.yml"] = """# Generated by VoidServer Panel - edit settings on the Settings page.
entryPoints:
  web:
    address: ':80'
    http:
      redirections:
        entryPoint:
          to: websecure
          scheme: https
          permanent: false
  websecure:
    address: ':443'
    http:
      tls:
        certResolver: smp
certificatesResolvers:
  smp:
    acme:
      storage: /letsencrypt/acme.json
      httpChallenge:
        entryPoint: web
providers:
  docker:
    exposedByDefault: false
    watch: true
  file:
    directory: /etc/traefik/dynamic
    watch: true
log:
  level: INFO
"""
        files["dynamic/dynamic.yml"] = """# Generated by VoidServer Panel - edit proxy hosts on the Proxy page.
http:
  routers: {}
  services: {}
"""
        files["traefik.env"] = "# Written by the panel when a Cloudflare token is set on the Proxy page.\nCF_DNS_API_TOKEN=\n"
        files["letsencrypt/acme.json"] = "{}\n"
        compose = """services:
  app:
    image: 'traefik:v3.8'
    container_name: 'traefik-proxy'
    restart: unless-stopped
    # Native-equivalent: binds host 80/443 directly and can reach LAN
    # targets (VMs) and host-published ports.
    network_mode: host
    command:
      - '--configFile=/etc/traefik/traefik.yml'
    env_file:
      - path: ./traefik.env
        required: false
    volumes:
      - ./traefik.yml:/etc/traefik/traefik.yml:ro
      - ./dynamic:/etc/traefik/dynamic:ro
      - ./letsencrypt:/letsencrypt
      - /var/run/docker.sock:/var/run/docker.sock:ro
"""
        return compose, files

    # Fallback: static
    return _render_template(name, "static-html", port, spec)


APP_KINDS = ("website", "game", "docker")


def update_app_kind(name: str, kind: str = None, display_name: str = None, description: str = None):
    """Update an app's metadata: classification and/or display name.

    Purely metadata (app.json): kind affects the tile label/filter tab,
    display_name (empty = fall back to the slug name) is what the tile
    title shows. No container changes.
    """
    p = _app_dir(name)
    meta_path = p / "app.json"
    if not meta_path.exists():
        raise FileNotFoundError("App not found")
    meta = json.loads(meta_path.read_text())
    if kind is not None:
        kind = str(kind or "").strip().lower()
        if kind not in APP_KINDS:
            raise ValueError("Kind must be one of: " + ", ".join(APP_KINDS))
        meta["kind"] = kind
    if display_name is not None:
        dn = str(display_name).strip()[:80]
        if dn:
            meta["display_name"] = dn
        else:
            meta.pop("display_name", None)
    if description is not None:
        meta["description"] = str(description).strip()[:300]
    meta_path.write_text(json.dumps(meta, indent=2))
    return get_app(name)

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



# --- Custom templates (saved from an app or a running container) ---
def _load_custom_templates():
    if not CUSTOM_TEMPLATES_FILE.exists():
        return []
    try:
        data = json.loads(CUSTOM_TEMPLATES_FILE.read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_custom_templates(items):
    CUSTOM_TEMPLATES_FILE.parent.mkdir(parents=True, exist_ok=True)
    CUSTOM_TEMPLATES_FILE.write_text(json.dumps(items, indent=2))


def list_custom_templates():
    return [
        {"id": f"custom:{c.get('slug')}", "slug": c.get("slug"), "kind": c.get("kind") or "website",
         "name": c.get("name") or c.get("slug"), "description": c.get("description") or "Custom template",
         "custom": True, "source": c.get("source")}
        for c in _load_custom_templates()
    ]


def _custom_template_by_id(tid: str):
    slug = str(tid).split(":", 1)[-1]
    for c in _load_custom_templates():
        if c.get("slug") == slug:
            return c
    return None


def save_custom_template(spec: Dict[str, Any]):
    slug = _slugify(spec.get("slug") or spec.get("name") or "")
    compose = str(spec.get("compose") or "")
    _validate_compose(compose)
    if not compose.endswith("\n"):
        compose += "\n"
    items = _load_custom_templates()
    if any(c.get("slug") == slug for c in items):
        raise ValueError(f"Template '{slug}' already exists")
    low = compose.lower()
    kind = spec.get("kind") or ("game" if any(k in low for k in ("minecraft", "valheim", "factorio", "cs2", "steamcmd", "terraria", "palworld")) else "website")
    entry = {
        "slug": slug,
        "name": str(spec.get("name") or slug).strip() or slug,
        "kind": kind,
        "description": str(spec.get("description") or "").strip(),
        "compose": compose,
        "files": dict(spec.get("files") or {}),
        "source": str(spec.get("source") or ""),
    }
    items.append(entry)
    _save_custom_templates(items)
    return entry


def delete_custom_template(slug: str):
    slug = _slugify(slug)
    items = [c for c in _load_custom_templates() if c.get("slug") != slug]
    _save_custom_templates(items)
    return {"ok": True}


def create_template_from_app(app_name: str, template_name: str):
    app = get_app(app_name)
    files = {}
    total = 0
    base = Path(app.get("dir") or "")
    for fp in app.get("files") or []:
        rel = fp.get("path") or ""
        if rel in ("docker-compose.yml", "app.json") or rel.startswith("data/"):
            continue
        full = base / rel
        try:
            if not full.is_file() or full.stat().st_size > 200_000:
                continue
            content = full.read_text(encoding="utf-8")
        except Exception:
            continue
        total += len(content)
        if total > 500_000:
            break
        files[rel] = content
    return save_custom_template({
        "name": template_name, "kind": app.get("kind"), "compose": app.get("compose") or "",
        "files": files, "source": f"app:{app_name}",
        "description": f"Saved from app {app_name}",
    })


def create_template_from_container(container_name: str, template_name: str):
    from . import docker_service
    s = docker_service.summarize_container(container_name)
    svc_name = re.sub(r"[^a-z0-9-]+", "-", (container_name or "app").lower()).strip("-") or "app"
    svc: Dict[str, Any] = {}
    if s.get("image"):
        svc["image"] = s["image"]
    env = [e for e in (s.get("env") or []) if not str(e).startswith("PATH=")]
    if env:
        svc["environment"] = env
    if s.get("ports"):
        svc["ports"] = [str(x) for x in s["ports"]]
    if s.get("volumes"):
        svc["volumes"] = [str(x) for x in s["volumes"]]
    if s.get("restart") and s["restart"] != "no":
        svc["restart"] = s["restart"]
    if s.get("cmd"):
        svc["command"] = s["cmd"]
    if s.get("entrypoint"):
        svc["entrypoint"] = s["entrypoint"] if len(s["entrypoint"]) > 1 else s["entrypoint"][0]
    if s.get("user"):
        svc["user"] = s["user"]
    if s.get("working_dir"):
        svc["working_dir"] = s["working_dir"]
    if s.get("privileged"):
        svc["privileged"] = True
    if s.get("network") and s["network"] not in ("", "default", "bridge"):
        svc["network_mode"] = s["network"]
    try:
        import yaml
        compose = yaml.safe_dump({"services": {svc_name: svc}}, sort_keys=False)
    except Exception:
        raise RuntimeError("PyYAML is required to generate a compose template from a container")
    return save_custom_template({
        "name": template_name, "compose": compose, "files": {},
        "source": f"container:{container_name}",
        "description": f"Saved from container {container_name}",
    })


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


def _folder_compose_transform(text: str, app_name: str, port: int, spec: Dict[str, Any]) -> str:
    """Adapt a user compose file for a panel-managed instance."""
    # Container name + built image tag follow the panel app naming.
    text = re.sub(r"(?m)^([ \t]*container_name:\s*)\S+", rf"\g<1>app-{app_name}", text, count=1)
    if "build:" in text:
        text = re.sub(r"(?m)^([ \t]*image:\s*)\S+", rf"\g<1>smp-{app_name}:latest", text, count=1)
    # First published port mapping -> chosen app port (host side).
    m = re.search(r"(?m)^([ \t]*-\s*[\"']?)(\d+):(\d+)", text)
    if m:
        text = text[:m.start()] + f"{m.group(1)}{port}:{m.group(3)}" + text[m.end():]
    # Named volumes under /data become bind mounts inside the app folder
    # (so backups/Files see them like every other app).
    text = re.sub(r"(?m)^([ \t]*-\s*)([A-Za-z0-9_.-]+):(/data)(\b)", r"\g<1>./\g<2>:\g<3>\g<4>", text)
    # Optional CurseForge key for the minecraft-panel folder preset.
    cf_key = str(spec.get("curseforge_key") or "")
    if cf_key:
        text = text.replace("${CURSEFORGE_API_KEY:-}", cf_key).replace("${CURSEFORGE_API_KEY}", cf_key)
    return text


def _discover_folder_templates():
    out = []
    base = CUSTOM_IMAGES_DIR
    if not base.is_dir():
        return out
    try:
        children = sorted([c for c in base.iterdir() if c.is_dir()], key=lambda x: x.name.lower())
    except OSError:
        return out
    for child in children:
        if not ((child / "Dockerfile").exists() or (child / "docker-compose.yml").exists()):
            continue
        slug = child.name
        name = slug.replace("-", " ").replace("_", " ").title()
        desc = "Custom Docker image from ~/custom-docker-images/" + slug + " (copied into the new app on creation)."
        readme = child / "README.md"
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
                    desc = (" ".join(para))[:180].rstrip()
                    desc = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", desc).replace("**", "").rstrip("*").rstrip()
            except OSError:
                pass
        out.append({"id": f"folder:{slug}", "kind": "custom", "name": name, "description": desc})
    return out


def list_templates():
    return [
        {"id": "static-html", "kind": "website", "name": "Static HTML (Nginx)", "description": "Simple static website served by Nginx. Great for a home page or landing page."},
        {"id": "python-flask", "kind": "website", "name": "Python (Flask)", "description": "Python web app: replace server.py with your own Flask app (bind 0.0.0.0:8000), deps in requirements.txt."},
        {"id": "node-express", "kind": "website", "name": "Node.js (Express)", "description": "Node.js web app with Express. Edit server.js and restart."},
        {"id": "samba-fileserver", "kind": "docker", "name": "File Server (Samba/SMB)", "description": "Network file share (SMB) for your home network. Stores files in ./data."},
        {"id": "valheim", "kind": "game", "name": "Valheim", "description": "Valheim dedicated server. Configure name/password in compose."},
        {"id": "factorio", "kind": "game", "name": "Factorio", "description": "Factorio dedicated server (stable)."},
        {"id": "cs2", "kind": "game", "name": "Counter-Strike 2", "description": "CS2 dedicated server (SteamCMD-based). Large download; GSLT optional."},
        {"id": "steamcmd-generic", "kind": "game", "name": "Generic SteamCMD", "description": "Base SteamCMD container you can customize for other Steam servers."},
        {"id": "wordpress", "kind": "website", "name": "WordPress (+ MariaDB)", "description": "WordPress site with database. A DB password is generated into the compose file."},
        {"id": "uptime-kuma", "kind": "website", "name": "Uptime Kuma (monitoring)", "description": "Self-hosted uptime/status monitoring with alerts."},
        {"id": "jellyfin", "kind": "website", "name": "Jellyfin (media server)", "description": "Jellyfin streaming server. Put media files in ./media."},
        {"id": "vaultwarden", "kind": "website", "name": "Vaultwarden (passwords)", "description": "Lightweight Bitwarden-compatible password manager server."},
        {"id": "filebrowser", "kind": "website", "name": "File Browser (web files)", "description": "Web file manager over ./files. Change the default admin password after first login."},
        {"id": "gitea", "kind": "website", "name": "Gitea (git hosting)", "description": "Gitea git server with SSH published on port+22."},
        {"id": "traefik-proxy", "kind": "docker", "name": "Traefik Proxy", "description": "Traefik reverse proxy on 80/443 with Cloudflare DNS-01/wildcard HTTPS + Docker label discovery. Managed from the Settings page (HTTPS/cert settings) and Proxy page (hosts)."},
        {"id": "nextcloud", "kind": "website", "name": "Nextcloud (files, + MariaDB)", "description": "Self-hosted cloud files/calendar/contacts with MariaDB; a DB password is generated into the compose file."},
        {"id": "mealie", "kind": "website", "name": "Mealie (recipes)", "description": "Recipe manager and meal planner. Default first login: change.me@example.com / changeme (change it!)."},
        {"id": "syncthing", "kind": "website", "name": "Syncthing (file sync)", "description": "Peer-to-peer file sync between your devices; web UI on the app port, set a GUI password."},
        {"id": "adguard-home", "kind": "docker", "name": "AdGuard Home (DNS filtering)", "description": "Network-wide ad/tracker blocking DNS. Web UI on the app port; DNS published on host port 53 (tcp+udp)."},
        {"id": "watchtower", "kind": "docker", "name": "Watchtower (auto-updates)", "description": "Automatically updates running containers daily and cleans old images. No web UI."},
        {"id": "cloudflare-tunnel", "kind": "docker", "name": "Cloudflare Tunnel", "description": "Publishes websites/services via a Cloudflare Tunnel without opening router ports. Paste your tunnel token (Zero Trust -> Networks -> Tunnels) when creating."},
        {"id": "wg-easy", "kind": "docker", "name": "WG-Easy (WireGuard VPN)", "description": "WireGuard VPN server with a web UI for clients/QR/configs (setup wizard on first visit). VPN on UDP 51820; web UI on the app port."},
        {"id": "satisfactory", "kind": "game", "name": "Satisfactory", "description": "Satisfactory dedicated server (wolveix image). ~8 GB first download; 8-16 GB RAM recommended."},
        {"id": "rust", "kind": "game", "name": "Rust", "description": "Rust dedicated server (didstopia image, installs on startup). RCON password generated into the compose file; game/query/RCON ports are app port/+1/+2."},
        {"id": "crafty-controller", "kind": "game", "name": "Crafty Controller (Minecraft manager)", "description": "Web panel to create/manage Minecraft Java+Bedrock servers (setup wizard in Crafty itself). Panel on the app port (HTTPS, self-signed); Minecraft servers use ports 25500-25600."},
        {"id": "terraria", "kind": "game", "name": "Terraria", "description": "Terraria vanilla server (ryshe image). First start auto-creates a medium world; edit the command in the compose file for size/password."},
    ] + _discover_folder_templates() + list_custom_templates()
