"""Reverse-proxy (Caddy) management.

Stores proxy hosts (domain/IP -> backend target) in
DATA_DIR/proxy_hosts.json, generates a Caddyfile from them, validates
it with Caddy itself, and applies it live through Caddy's admin API
(127.0.0.1:2019). Works with either provisioning:
- Docker app "caddy-proxy" (the way this host runs it today: the panel
  app's compose, host networking, Caddyfile bind-mounted in), or
- a native systemd `caddy` service (/etc/caddy/Caddyfile), as installed
  by install.sh (`apt install caddy`).
The generated Caddyfile is also written to the service's config path so
the running config survives restarts.
"""
import json
import os
import re
import shutil
import subprocess
import urllib.request
import urllib.error
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import DATA_DIR, APPS_DIR

HOSTS_FILE = DATA_DIR / "proxy_hosts.json"
SETTINGS_FILE = DATA_DIR / "proxy_settings.json"
ADMIN_API = "http://127.0.0.1:2019"
DOCKER_APP = "caddy-proxy"
TRAEFIK_APP = "traefik-proxy"
TLS_MODES = ("auto", "internal", "off")
PROXY_BACKENDS = ("caddy", "traefik")

_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)(\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")
_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")


def _is_ipv4(value: str) -> bool:
    m = _IPV4_RE.match(value or "")
    return bool(m) and all(0 <= int(p) <= 255 for p in m.groups())


def _is_domain_or_ip(value: str) -> bool:
    v = (value or "").strip().rstrip(".")
    return bool(v) and (_is_ipv4(v) or bool(_HOSTNAME_RE.match(v)))


def _run(cmd, timeout=60, check=True, input_text=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       input=input_text)
    if check and r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or f"Command failed: {' '.join(map(str, cmd))}")
    return r


# ---------------------------------------------------------------- store

def _load_hosts() -> List[Dict[str, Any]]:
    try:
        data = json.loads(HOSTS_FILE.read_text())
        if isinstance(data, dict):
            data = data.get("hosts") or []
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save_hosts(hosts: List[Dict[str, Any]]) -> None:
    HOSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    HOSTS_FILE.write_text(json.dumps({"hosts": hosts}, indent=2))


def list_hosts() -> List[Dict[str, Any]]:
    return _load_hosts()


def _parse_domains(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = []
        for v in value:
            items.extend(re.split(r"[\s,]+", str(v)))
    else:
        items = re.split(r"[\s,]+", str(value))
    out = []
    for d in items:
        d = d.strip().lower().rstrip(".")
        if d and d not in out:
            out.append(d)
    return out


def _validate_target(value: str) -> str:
    t = str(value or "").strip()
    m = re.match(r"^([A-Za-z0-9._-]+):(\d{1,5})$", t)
    if not m:
        raise ValueError("Target must be host:port, e.g. 192.168.2.55:8123, 127.0.0.1:8443 or myapp:8000")
    host, port = m.group(1), int(m.group(2))
    if not (1 <= port <= 65535):
        raise ValueError("Target port must be between 1 and 65535")
    if not _is_domain_or_ip(host) and host != "localhost":
        raise ValueError(f"Target host '{host}' is not a valid hostname/IP")
    return f"{host}:{port}"


def _validate_host(spec: Dict[str, Any], exclude_id: Optional[str] = None) -> Dict[str, Any]:
    domains = _parse_domains(spec.get("domains"))
    if not domains:
        raise ValueError("At least one domain or IP is required (comma or space separated)")
    for d in domains:
        if not _is_domain_or_ip(d):
            raise ValueError(f"'{d}' is not a valid hostname or IP address")
    for h in _load_hosts():
        if exclude_id and h.get("id") == exclude_id:
            continue
        clash = set(h.get("domains") or []) & set(domains)
        if clash:
            raise ValueError(f"Domain/IP already used by proxy host '{h.get('name')}': {', '.join(sorted(clash))}")
    tls_mode = str(spec.get("tls_mode") or "auto").strip().lower()
    if tls_mode not in TLS_MODES:
        raise ValueError("tls_mode must be 'auto', 'internal' or 'off'")
    name = str(spec.get("name") or domains[0]).strip() or domains[0]
    return {
        "name": name,
        "domains": domains,
        "target": _validate_target(spec.get("target")),
        "tls_mode": tls_mode,
        "enabled": bool(spec.get("enabled", True)),
        # Some backends (HAOS landing page, stock HA Core) answer 400 to
        # any X-Forwarded-For from an untrusted proxy IP. Stripping the
        # header upstream works around landing-page stage; for a finished
        # HA Core, prefer adding this host to HA's trusted_proxies instead.
        "strip_forwarded": bool(spec.get("strip_forwarded", False)),
    }


def _tls_notes(host: Dict[str, Any]) -> List[str]:
    notes = []
    if host.get("enabled") and host.get("tls_mode") == "auto" and \
            host.get("domains") and all(_is_ipv4(d) for d in host["domains"]):
        notes.append(
            f"'{host.get('name')}': IP-address sites cannot use public CA "
            "certificates the usual way, so Caddy is configured with its "
            "internal CA (tls internal) instead of automatic HTTPS.")
    return notes


# ------------------------------------------------------------ Caddyfile

def generate_caddyfile(hosts: Optional[List[Dict[str, Any]]] = None) -> str:
    if hosts is None:
        hosts = _load_hosts()
    lines = [
        "# Generated by VoidServer Panel (Proxy page) - do not edit by hand.",
        "# Edit proxy hosts in the panel; this file is regenerated on apply.",
        "{",
        "    admin 127.0.0.1:2019",
        "}",
        "",
    ]
    enabled = [h for h in hosts if h.get("enabled", True)]
    if not enabled:
        lines += [
            ":80 {",
            '    respond "VoidServer reverse proxy is running. Add a host in the panel Proxy page." 200',
            "}",
            "",
        ]
        return "\n".join(lines)
    for h in enabled:
        domains = h.get("domains") or []
        tls_mode = h.get("tls_mode") or "auto"
        if tls_mode == "off":
            address = ", ".join(f"http://{d}" for d in domains)
            tls_line = None
        else:
            address = ", ".join(domains)
            if tls_mode == "internal" or all(_is_ipv4(d) for d in domains):
                tls_line = "    tls internal"
            else:
                tls_line = None  # automatic HTTPS (Let's Encrypt)
        lines.append(f"{address} {{")
        if tls_line:
            lines.append(tls_line)
        if h.get("strip_forwarded"):
            lines.append(f"    reverse_proxy {h.get('target')} {{")
            lines.append("        header_up -X-Forwarded-For")
            lines.append("    }")
        else:
            lines.append(f"    reverse_proxy {h.get('target')}")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------- settings

def _load_settings_raw() -> Dict[str, Any]:
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def get_settings() -> Dict[str, Any]:
    """Public settings view — the Cloudflare token itself is never returned."""
    raw = _load_settings_raw()
    token = str(raw.get("cloudflare_token") or "")
    email = str(raw.get("acme_email") or "")
    # Email is returned masked only (like the token): the UI leaves the field
    # blank to keep the saved address, and fills it only to change it.
    email_hint = ""
    if "@" in email:
        local, domain = email.split("@", 1)
        email_hint = (local[:1] + "***@" + domain) if local else ("***@" + domain)
    elif email:
        email_hint = "…" + email[-4:]
    return {
        "backend": raw.get("backend") if raw.get("backend") in PROXY_BACKENDS else "caddy",
        "acme_email_set": bool(email),
        "acme_email_hint": email_hint,
        "wildcard_domain": str(raw.get("wildcard_domain") or ""),
        "cloudflare_token_set": bool(token),
        "cloudflare_token_hint": ("…" + token[-4:]) if len(token) >= 4 else "",
    }


def update_settings(spec: Dict[str, Any]) -> Dict[str, Any]:
    raw = _load_settings_raw()
    backend = str(spec.get("backend") or raw.get("backend") or "caddy").strip().lower()
    if backend not in PROXY_BACKENDS:
        raise ValueError("Backend must be 'caddy' or 'traefik'")
    raw["backend"] = backend
    if spec.get("acme_email") is not None:
        email = str(spec["acme_email"]).strip()
        if email and "@" not in email:
            raise ValueError("ACME email looks invalid (needs an @)")
        raw["acme_email"] = email
    if spec.get("wildcard_domain") is not None:
        wd = str(spec["wildcard_domain"]).strip().lower().rstrip(".")
        if wd and not _HOSTNAME_RE.match(wd):
            raise ValueError(f"Wildcard domain '{wd}' is not a valid hostname")
        raw["wildcard_domain"] = wd
    if spec.get("clear_cloudflare_token"):
        raw.pop("cloudflare_token", None)
    elif spec.get("cloudflare_token"):
        raw["cloudflare_token"] = str(spec["cloudflare_token"]).strip()
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(raw, indent=2))
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass
    return {"ok": True, "settings": get_settings()}


# ---------------------------------------------------------- Traefik backend

def _traefik_resolver_name(settings: Optional[Dict[str, Any]] = None) -> str:
    s = settings or _load_settings_raw()
    return "smpcf" if (s.get("cloudflare_token") and s.get("acme_email")) else "smp"


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", str(value or "").lower()).strip("-")
    return s[:48] or "host"


def generate_traefik_dynamic(hosts: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """File-provider dynamic config for the panel's proxy hosts."""
    if hosts is None:
        hosts = _load_hosts()
    settings = _load_settings_raw()
    resolver = _traefik_resolver_name(settings)
    wildcard = str(settings.get("wildcard_domain") or "").strip().lower()
    routers: Dict[str, Any] = {}
    services: Dict[str, Any] = {}
    middlewares: Dict[str, Any] = {}
    used: Dict[str, int] = {}

    def unique_slug(base: str) -> str:
        n = used.get(base, 0) + 1
        used[base] = n
        return base if n == 1 else f"{base}-{n}"

    for h in hosts:
        if not h.get("enabled", True):
            continue
        slug = unique_slug(_slugify(h.get("id") or h.get("name") or "host"))
        domains = [d for d in (h.get("domains") or []) if d and not _is_ipv4(d)] or list(h.get("domains") or [])
        if not domains:
            continue
        rule = " || ".join(f"Host(`{d}`)" for d in domains)
        tls_mode = h.get("tls_mode") or "auto"
        router: Dict[str, Any] = {"rule": rule, "service": slug, "priority": 100}
        if tls_mode == "off":
            router["entryPoints"] = ["web"]
        else:
            router["entryPoints"] = ["websecure"]
            tls: Dict[str, Any] = {"certResolver": resolver}
            if wildcard and any(d == wildcard or d.endswith("." + wildcard) for d in domains):
                tls["domains"] = [{"main": wildcard, "sans": [f"*.{wildcard}"]}]
            router["tls"] = tls
        if h.get("strip_forwarded"):
            mw = f"stripff-{slug}"
            middlewares[mw] = {"headers": {"customRequestHeaders": {"X-Forwarded-For": ""}}}
            router["middlewares"] = [mw]
        routers[slug] = router
        services[slug] = {
            "loadBalancer": {
                "servers": [{"url": f"http://{h.get('target')}"}],
                "passHostHeader": True,
            }
        }
    # Traefik's file provider rejects empty top-level elements ("middlewares
    # cannot be a standalone element") — omit any section with no entries.
    http: Dict[str, Any] = {}
    if routers:
        http["routers"] = routers
    if services:
        http["services"] = services
    if middlewares:
        http["middlewares"] = middlewares
    return {"http": http}


def generate_traefik_static(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Static (startup) config for the traefik-proxy app container."""
    s = settings if settings is not None else _load_settings_raw()
    resolver = _traefik_resolver_name(s)
    email = str(s.get("acme_email") or "")
    wildcard = str(s.get("wildcard_domain") or "").strip().lower()
    acme: Dict[str, Any] = {"storage": "/letsencrypt/acme.json"}
    if email:
        acme["email"] = email
    if s.get("cloudflare_token") and email:
        acme["dnsChallenge"] = {
            "provider": "cloudflare",
            "resolvers": ["1.1.1.1:53", "1.0.0.1:53"],
            "propagation": {"delayBeforeChecks": 20},
        }
    else:
        acme["httpChallenge"] = {"entryPoint": "web"}
    websecure_tls: Dict[str, Any] = {"certResolver": resolver}
    if wildcard:
        websecure_tls["domains"] = [{"main": wildcard, "sans": [f"*.{wildcard}"]}]
    return {
        "entryPoints": {
            "web": {
                "address": ":80",
                "http": {"redirections": {"entryPoint": {"to": "websecure", "scheme": "https", "permanent": False}}},
            },
            "websecure": {"address": ":443", "http": {"tls": websecure_tls}},
        },
        "certificatesResolvers": {resolver: {"acme": acme}},
        "providers": {
            "docker": {"exposedByDefault": False, "watch": True},
            "file": {"directory": "/etc/traefik/dynamic", "watch": True},
        },
        "log": {"level": "INFO"},
    }


def _yaml_dump(data: Any) -> str:
    import yaml  # type: ignore
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _traefik_dirs() -> Dict[str, Path]:
    app_dir = _find_traefik_app_dir()
    return {
        "app": app_dir,
        "static": app_dir / "traefik.yml",
        "dynamic_dir": app_dir / "dynamic",
        "dynamic": app_dir / "dynamic" / "dynamic.yml",
        "env": app_dir / "traefik.env",
        "letsencrypt": app_dir / "letsencrypt",
    }


def apply_traefik_config() -> Dict[str, Any]:
    import yaml  # noqa: F401  (fail early if PyYAML missing)
    hosts = _load_hosts()
    settings = _load_settings_raw()
    dirs = _traefik_dirs()
    warnings: List[str] = []
    dirs["dynamic_dir"].mkdir(parents=True, exist_ok=True)
    dirs["letsencrypt"].mkdir(parents=True, exist_ok=True)
    acme = dirs["letsencrypt"] / "acme.json"
    if not acme.exists():
        acme.write_text("{}\n")
    try:
        os.chmod(acme, 0o600)
    except OSError:
        pass
    dirs["static"].write_text(
        "# Generated by VoidServer Panel - edit settings on the Proxy page.\n"
        + _yaml_dump(generate_traefik_static(settings)))
    dirs["dynamic"].write_text(
        "# Generated by VoidServer Panel - edit proxy hosts on the Proxy page.\n"
        + _yaml_dump(generate_traefik_dynamic(hosts)))
    token = str(settings.get("cloudflare_token") or "")
    if token:
        dirs["env"].write_text(f"CF_DNS_API_TOKEN={token}\n")
        try:
            os.chmod(dirs["env"], 0o600)
        except OSError:
            pass
    if not dirs["app"].exists() or not (dirs["app"] / "docker-compose.yml").exists():
        warnings.append(
            "Traefik config written under data/apps/traefik-proxy/, but the traefik-proxy "
            "app does not exist yet — create it from the Apps page (template 'Traefik Proxy') "
            "or import the compose file there, then start it. Stop the caddy-proxy app first: "
            "only one proxy can own ports 80/443.")
    for h in hosts:
        if h.get("enabled", True) and (h.get("tls_mode") or "auto") == "internal":
            warnings.append(
                f"'{h.get('name')}': Traefik has no built-in internal CA like Caddy "
                "('tls internal'), so this host falls back to Let's Encrypt auto HTTPS. "
                "For LAN/IP names keep using Caddy, or load a custom cert in Traefik.")
    if not (settings.get("cloudflare_token") and settings.get("acme_email")):
        warnings.append(
            "No Cloudflare DNS-01 configured (token + ACME email on the Proxy page), so "
            "Traefik falls back to the HTTP challenge — domains must reach this server on port 80.")
    enabled = len([h for h in hosts if h.get("enabled", True)])
    return {"ok": True, "backend": {"mode": "traefik", "app_dir": str(dirs["app"])},
            "enabled_hosts": enabled, "warnings": warnings}


# -------------------------------------------------------------- backends

def _docker_container() -> Optional[str]:
    if not shutil.which("docker"):
        return None
    try:
        r = _run(["docker", "ps", "--filter", f"name={DOCKER_APP}",
                  "--format", "{{.Names}}"], timeout=30, check=False)
    except Exception:
        return None
    names = [ln.strip() for ln in (r.stdout or "").splitlines() if DOCKER_APP in ln]
    return names[0] if names else None


def detect_backend() -> Dict[str, Any]:
    container = _docker_container()
    if container:
        return {"mode": "docker", "container": container,
                "caddyfile": str(APPS_DIR / DOCKER_APP / "Caddyfile")}
    if shutil.which("caddy"):
        active = None
        r = _run(["systemctl", "is-active", "caddy"], timeout=15, check=False)
        active = (r.stdout or "").strip() or None
        return {"mode": "native", "container": None, "service_state": active,
                "caddyfile": "/etc/caddy/Caddyfile"}
    return {"mode": "none", "container": None, "caddyfile": None}


def _admin_ok() -> bool:
    try:
        with urllib.request.urlopen(ADMIN_API + "/config/", timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def _find_traefik_app_dir() -> Path:
    """The panel app may be named anything (user created it as 'traefik').

    Prefer the canonical traefik-proxy dir, then 'traefik', then any app
    folder whose compose installs the traefik image / traefik-proxy container.
    """
    for cand in (TRAEFIK_APP, "traefik"):
        p = APPS_DIR / cand
        if (p / "docker-compose.yml").exists():
            return p
    try:
        for p in sorted(APPS_DIR.iterdir()):
            compose = p / "docker-compose.yml"
            if compose.is_file():
                try:
                    text = compose.read_text(errors="ignore")
                except OSError:
                    continue
                if "traefik" in text.lower() and ("image:" in text or "container_name" in text):
                    return p
    except OSError:
        pass
    return APPS_DIR / TRAEFIK_APP


def _detect_traefik() -> Dict[str, Any]:
    container = None
    if shutil.which("docker"):
        try:
            r = _run(["docker", "ps", "--filter", f"name={TRAEFIK_APP}",
                      "--format", "{{.Names}}"], timeout=30, check=False)
            names = [ln.strip() for ln in (r.stdout or "").splitlines() if TRAEFIK_APP in ln]
            container = names[0] if names else None
        except Exception:
            pass
    app_dir = _find_traefik_app_dir()
    if not (app_dir / "docker-compose.yml").exists():
        app_dir = APPS_DIR / TRAEFIK_APP
    return {
        "mode": "docker" if container else ("installed" if app_dir.exists() else "none"),
        "container": container,
        "app_dir": str(app_dir) if app_dir.exists() else None,
        "static_config": str(app_dir / "traefik.yml") if app_dir.exists() else None,
        "dynamic_config": str(app_dir / "dynamic" / "dynamic.yml") if app_dir.exists() else None,
    }


def status() -> Dict[str, Any]:
    backend = detect_backend()
    hosts = _load_hosts()
    settings = get_settings()
    return {
        "backend": backend,
        "selected_backend": settings["backend"],
        "settings": settings,
        "traefik": _detect_traefik(),
        "admin_api": ADMIN_API,
        "admin_reachable": _admin_ok(),
        "hosts": len(hosts),
        "enabled_hosts": len([h for h in hosts if h.get("enabled", True)]),
    }


def _adapt(content: str, backend: Dict[str, Any]) -> str:
    if backend["mode"] == "docker":
        cmd = ["docker", "exec", "-i", backend["container"],
               "caddy", "adapt", "--config", "-", "--adapter", "caddyfile"]
    else:
        cmd = ["caddy", "adapt", "--config", "-", "--adapter", "caddyfile"]
    r = _run(cmd, timeout=60, input_text=content)
    if not (r.stdout or "").strip():
        raise RuntimeError(f"Caddy adapt returned no config: {(r.stderr or '').strip()[:300]}")
    return r.stdout


def _post_config(config_json: str) -> None:
    req = urllib.request.Request(
        ADMIN_API + "/load", data=config_json.encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"Caddy admin API /load returned HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise RuntimeError(f"Caddy admin API /load failed (HTTP {e.code}): {body}")
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Cannot reach Caddy admin API at {ADMIN_API} ({e}). "
            "Is Caddy running and on 127.0.0.1:2019?")


def _write_caddyfile(content: str, backend: Dict[str, Any]) -> List[str]:
    warnings: List[str] = []
    dest = backend.get("caddyfile")
    if backend["mode"] == "docker" and dest:
        p = Path(dest)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    elif backend["mode"] == "native" and dest:
        staging = DATA_DIR / "Caddyfile.generated"
        staging.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text(content)
        r = _run(["sudo", "-n", "cp", str(staging), dest], timeout=30, check=False)
        if r.returncode != 0:
            warnings.append(
                f"Config applied live via the admin API but could not be copied to {dest} "
                f"({(r.stderr or r.stdout).strip()[:200]}); run `sudo cp {staging} {dest}` "
                "so it survives a restart.")
    return warnings


def apply_config() -> Dict[str, Any]:
    if get_settings()["backend"] == "traefik":
        return apply_traefik_config()
    hosts = _load_hosts()
    content = generate_caddyfile(hosts)
    backend = detect_backend()
    if backend["mode"] == "none":
        raise RuntimeError(
            "Caddy is not running in either supported mode: start the "
            "'caddy-proxy' Docker app (panel Apps page), or install/run the "
            "native caddy systemd service (see install.sh), then Apply again.")
    config_json = _adapt(content, backend)
    warnings = _write_caddyfile(content, backend)
    for h in hosts:
        warnings.extend(_tls_notes(h))
    _post_config(config_json)
    return {
        "ok": True,
        "backend": backend,
        "enabled_hosts": len([h for h in hosts if h.get("enabled", True)]),
        "warnings": warnings,
    }


def _apply_or_warn(result: Dict[str, Any]) -> Dict[str, Any]:
    try:
        applied = apply_config()
        result["results"] = result.get("results", []) + [
            f"Proxy config validated and applied via {get_settings()['backend']} ({applied['backend']['mode']}, "
            f"{applied['enabled_hosts']} enabled host(s))"]
        result["warnings"] = result.get("warnings", []) + applied.get("warnings", [])
    except Exception as e:
        result["warnings"] = result.get("warnings", []) + [
            f"Saved, but applying proxy config failed: {e}"]
    return result


# ------------------------------------------------------------------ CRUD

def create_host(spec: Dict[str, Any]) -> Dict[str, Any]:
    host = _validate_host(spec)
    host["id"] = uuid.uuid4().hex[:12]
    hosts = _load_hosts()
    hosts.append(host)
    _save_hosts(hosts)
    return _apply_or_warn({"ok": True, "host": host, "results": [f"Proxy host '{host['name']}' saved"], "warnings": []})


def edit_host(host_id: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    hosts = _load_hosts()
    idx = next((i for i, h in enumerate(hosts) if h.get("id") == host_id), None)
    if idx is None:
        raise FileNotFoundError("Proxy host not found")
    merged = dict(hosts[idx])
    for key in ("name", "domains", "target", "tls_mode", "enabled", "strip_forwarded"):
        if spec.get(key) is not None:
            merged[key] = spec[key]
    host = _validate_host(merged, exclude_id=host_id)
    host["id"] = host_id
    hosts[idx] = host
    _save_hosts(hosts)
    return _apply_or_warn({"ok": True, "host": host, "results": [f"Proxy host '{host['name']}' updated"], "warnings": []})


def delete_host(host_id: str) -> Dict[str, Any]:
    hosts = _load_hosts()
    kept = [h for h in hosts if h.get("id") != host_id]
    if len(kept) == len(hosts):
        raise FileNotFoundError("Proxy host not found")
    _save_hosts(kept)
    return _apply_or_warn({"ok": True, "results": ["Proxy host deleted"], "warnings": []})
