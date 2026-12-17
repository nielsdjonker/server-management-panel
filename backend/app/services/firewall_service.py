"""
Host firewall (UFW) management for container ports.

Behaviour:
- Ensures UFW is enabled with safe defaults BEFORE opening anything:
  default deny incoming / allow outgoing, plus allow SSH (22), the panel
  (8443) and VNC consoles (5900) from the LAN only. Enabling happens only
  after those allows are in place, so the user cannot lock themselves out.
- Opens published Docker host ports in UFW when containers are created,
  recreated, started via Compose, or on panel startup (sync).
Note: Docker published ports are NATed by Docker itself; the UFW rules are
the host-firewall allow-list for those ports and are also what an operator
audits with `ufw status`. Bindings to 127.0.0.1 are skipped (not exposed).
"""
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

PANEL_PORT = 8443
SSH_PORT = 22
VNC_PORT = 5900


def _sudo_ufw(args: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", "/usr/sbin/ufw", *args],
                          capture_output=True, text=True, timeout=timeout)


def _status_raw() -> str:
    r = subprocess.run(["sudo", "-n", "/usr/sbin/ufw", "status"], capture_output=True, text=True, timeout=20)
    return (r.stdout or r.stderr or "").strip()


def ufw_active() -> bool:
    return "Status: active" in _status_raw()


def lan_subnet() -> Optional[str]:
    """Primary LAN CIDR from the default-route interface, e.g. 192.168.2.0/24."""
    try:
        route = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"dev\s+(\S+)", route)
        if not m:
            return None
        iface = m.group(1)
        addr = subprocess.run(["ip", "-4", "addr", "show", iface], capture_output=True, text=True, timeout=10).stdout
        m2 = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", addr)
        if not m2:
            return None
        ip = [int(x) for x in m2.group(1).split(".")]
        prefix = int(m2.group(2))
        mask = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF if prefix else 0
        net = (ip[0] << 24 | ip[1] << 16 | ip[2] << 8 | ip[3]) & mask
        return f"{(net >> 24) & 255}.{(net >> 16) & 255}.{(net >> 8) & 255}.{net & 255}/{prefix}"
    except Exception:
        return None


def ensure_ufw() -> Dict[str, Any]:
    """Enable UFW safely if needed. Returns status info. Idempotent."""
    out: List[str] = []
    active_before = ufw_active()
    # Defaults + critical allows FIRST (safe ordering), then enable.
    cmds = [
        ["default", "deny", "incoming"],
        ["default", "allow", "outgoing"],
        ["allow", f"{SSH_PORT}/tcp", "comment", "panel-ssh"],
        ["allow", f"{PANEL_PORT}/tcp", "comment", "panel-web"],
    ]
    lan = lan_subnet()
    if lan:
        cmds.append(["allow", "from", lan, "to", "any", "port", str(VNC_PORT), "proto", "tcp", "comment", "panel-vnc-lan"])
    for c in cmds:
        try:
            r = _sudo_ufw(c)
            txt = (r.stdout or r.stderr or "").strip()
            if txt:
                out.append(txt)
        except Exception as e:
            out.append(f"ufw {' '.join(c)}: {e}")
    if not active_before:
        try:
            r = _sudo_ufw(["--force", "enable"])
            out.append((r.stdout or r.stderr or "").strip())
        except Exception as e:
            out.append(f"ufw enable failed: {e}")
    return {"active": ufw_active(), "was_active": active_before, "lan": lan, "output": out}


def open_port(port_spec: str, comment: str = "panel-container") -> Dict[str, Any]:
    """port_spec like '8080/tcp', '27015/udp', '4859:4860/tcp'."""
    spec = str(port_spec).strip()
    comment = re.sub(r"[^A-Za-z0-9_.-]", "-", comment)[:60] or "panel-container"
    try:
        r = _sudo_ufw(["allow", spec, "comment", comment])
        txt = (r.stdout or r.stderr or "").strip()
        return {"port": spec, "ok": r.returncode == 0, "output": txt}
    except Exception as e:
        return {"port": spec, "ok": False, "output": str(e)}


def parse_host_port(mapping: str) -> Optional[str]:
    """
    '8080:80' -> '8080/tcp' | '27015:27015/udp' -> '27015/udp'
    '127.0.0.1:8080:80' -> None (localhost-only binding, skip)
    '4859-4860:4859-4860' -> '4859:4860/tcp'
    """
    m = str(mapping).strip()
    if not m:
        return None
    proto = "tcp"
    if "/" in m:
        m, proto = m.rsplit("/", 1)
        proto = proto.lower() if proto.lower() in ("tcp", "udp") else "tcp"
    parts = m.split(":")
    if len(parts) == 3:
        host_ip = parts[0].strip()
        if host_ip in ("127.0.0.1", "::1", "localhost"):
            return None
        host_part = parts[1].strip()
    elif len(parts) == 2:
        host_part = parts[0].strip()
    elif len(parts) == 1:
        host_part = parts[0].strip()
    else:
        return None
    # Range '4859-4860' -> ufw range syntax '4859:4860'
    host_part = host_part.replace("-", ":")
    if not re.match(r"^\d+(:\d+)?$", host_part):
        return None
    return f"{host_part}/{proto}"


def open_ports_for_mappings(mappings: List[str], comment: str = "panel-container") -> List[Dict[str, Any]]:
    results = []
    seen = set()
    for mp in mappings or []:
        spec = parse_host_port(mp)
        if not spec or spec in seen:
            continue
        seen.add(spec)
        results.append(open_port(spec, comment))
    return results


def container_port_mappings() -> List[Dict[str, Any]]:
    """Published bindings of all containers via docker inspect PortBindings."""
    out: List[Dict[str, Any]] = []
    try:
        r = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True, timeout=15)
        ids = [x.strip() for x in r.stdout.splitlines() if x.strip()]
        if not ids:
            return out
        r2 = subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True, timeout=30)
        if r2.returncode != 0:
            return out
        for insp in json.loads(r2.stdout):
            name = (insp.get("Name") or "").lstrip("/")
            bindings = (insp.get("HostConfig") or {}).get("PortBindings") or {}
            maps = []
            for cport, binds in sorted(bindings.items()):
                for b in binds or []:
                    hp = str(b.get("HostPort") or "").strip()
                    hip = str(b.get("HostIp") or "").strip()
                    if not hp:
                        continue
                    if hip in ("127.0.0.1", "::1"):
                        continue
                    maps.append(f"{hp}:{cport}")
            if maps:
                out.append({"container": name, "mappings": maps})
    except Exception:
        pass
    return out


def sync_all_container_ports() -> Dict[str, Any]:
    """Ensure UFW is up and every existing container's published ports are allowed."""
    fw = ensure_ufw()
    opened: List[Dict[str, Any]] = []
    for entry in container_port_mappings():
        for res in open_ports_for_mappings(entry["mappings"], comment=f"panel:{entry['container']}"):
            res["container"] = entry["container"]
            opened.append(res)
    return {"ufw_active": fw["active"], "lan": fw.get("lan"), "opened": opened, "status": _status_raw()}


def _ufw_numbered() -> str:
    try:
        r = subprocess.run(["sudo", "-n", "/usr/sbin/ufw", "status", "numbered"], capture_output=True, text=True, timeout=20)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def list_rules() -> List[Dict[str, Any]]:
    """Parse `ufw status numbered` into structured rules."""
    text = _ufw_numbered()
    rules = []
    pat = re.compile(r"^\[\s*(\d+)\]\s+(.*?)\s{2,}(ALLOW|DENY|REJECT|LIMIT)\s+(IN|OUT)\s+(.*?)(?:\s+#\s*(.*))?$")
    for line in text.splitlines():
        m = pat.match(line.strip())
        if not m:
            continue
        rules.append({
            "num": int(m.group(1)),
            "to": m.group(2).strip(),
            "action": m.group(3),
            "direction": m.group(4),
            "from": m.group(5).strip(),
            "comment": (m.group(6) or "").strip(),
        })
    return rules


def detailed_status() -> Dict[str, Any]:
    # Never fail hard: on a fresh server UFW/sudo may be missing or slow.
    # Degrade to active=False + empty rules + an error note instead of a 500
    # (which left the UI stuck on its initial "Checking..." text).
    verbose = ""
    error = None
    try:
        r = subprocess.run(["sudo", "-n", "/usr/sbin/ufw", "status", "verbose"], capture_output=True, text=True, timeout=20)
        verbose = (r.stdout or "").strip()
        if not verbose and (r.stderr or "").strip():
            error = (r.stderr or "").strip()[:300]
    except Exception as e:
        error = str(e)
    defaults = None
    for line in verbose.splitlines():
        if line.strip().lower().startswith("default:"):
            defaults = line.split(":", 1)[1].strip()
    try:
        rules = list_rules()
    except Exception as e:
        rules = []
        error = error or str(e)
    try:
        lan = lan_subnet()
    except Exception:
        lan = None
    return {
        "active": ("Status: active" in verbose),
        "defaults": defaults,
        "lan": lan,
        "rules": rules,
        "verbose": verbose,
        "error": error,
    }


def set_enabled(enabled: bool) -> Dict[str, Any]:
    if enabled:
        # ensure_ufw adds SSH + panel allows and sane defaults BEFORE enabling,
        # so turning the firewall on from the UI cannot lock the panel out.
        ensure_ufw()
        if not ufw_active():
            r = _sudo_ufw(["--force", "enable"])
            if r.returncode != 0:
                raise RuntimeError(((r.stderr or r.stdout) or "ufw enable failed").strip())
    else:
        r = _sudo_ufw(["--force", "disable"])
        if r.returncode != 0:
            raise RuntimeError(((r.stderr or r.stdout) or "ufw disable failed").strip())
    return detailed_status()


def _valid_target(target: str) -> str:
    t = str(target or "").strip()
    if not t:
        raise ValueError("Port/target is required")
    if "/" in t:
        base, proto = t.rsplit("/", 1)
        if proto.lower() not in ("tcp", "udp"):
            raise ValueError("Protocol must be tcp or udp")
        _valid_target(base)
        return f"{base}/{proto.lower()}"
    if re.match(r"^\d{1,5}(:\d{1,5})?$", t):
        for part in t.split(":"):
            if not (1 <= int(part) <= 65535):
                raise ValueError(f"Port out of range: {part}")
        return t
    if re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*$", t):
        return t  # service name (ssh, http, https, ...)
    raise ValueError(f"Invalid port/target '{target}'. Use a port (8080), range (8000:8010), service (ssh), or port/proto (53/udp).")


def _valid_from(value: str) -> Optional[str]:
    v = str(value or "").strip()
    if not v or v.lower() in ("any", "anywhere"):
        return None
    if re.match(r"^\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?$", v) or re.match(r"^[0-9a-fA-F:]+(/\d{1,3})?$", v) or re.match(r"^[a-zA-Z0-9_.-]+$", v):
        return v
    raise ValueError(f"Invalid 'from' value '{value}'. Use Anywhere, an IP, or a CIDR like 192.168.2.0/24.")


def add_rule(spec: Dict[str, Any]) -> Dict[str, Any]:
    action = str(spec.get("action") or "allow").strip().lower()
    if action not in ("allow", "deny", "reject", "limit"):
        raise ValueError("Action must be allow, deny, reject or limit")
    direction = str(spec.get("direction") or "in").strip().lower()
    if direction not in ("in", "out"):
        raise ValueError("Direction must be in or out")
    proto = str(spec.get("protocol") or "tcp").strip().lower()
    if proto not in ("tcp", "udp", "any"):
        raise ValueError("Protocol must be tcp, udp or any")
    target = _valid_target(spec.get("target") or spec.get("port") or "")
    has_proto = "/" in target
    from_ip = _valid_from(spec.get("from_ip") or spec.get("from") or "")
    comment = re.sub(r"[\r\n'\"]", " ", str(spec.get("comment") or "")).strip()[:60] or "panel-manual"

    args: List[str] = [action, direction]
    if from_ip:
        args += ["from", from_ip, "to", "any"]
        # port target
        if has_proto:
            args += ["port", target.split("/")[0]]
            args += ["proto", target.rsplit("/", 1)[1]]
        else:
            args += ["port", target]
            if proto != "any":
                args += ["proto", proto]
    else:
        args.append(target if has_proto or proto == "any" else f"{target}/{proto}")
    args += ["comment", comment]
    r = _sudo_ufw(args)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        raise RuntimeError(out or "ufw failed to add rule")
    return {"ok": True, "output": out, "rule": {"action": action.upper(), "direction": direction.upper(), "target": target, "from": from_ip or "Anywhere", "comment": comment}}


def delete_rule(num: int) -> Dict[str, Any]:
    n = int(num)
    if n < 1:
        raise ValueError("Invalid rule number")
    r = _sudo_ufw(["--force", "delete", str(n)])
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        raise RuntimeError(out or "ufw failed to delete rule")
    return {"ok": True, "output": out, "deleted": n}


def set_port(port: int, protocol: str = "tcp", open_: bool = True) -> Dict[str, Any]:
    p = int(port)
    if not (1 <= p <= 65535):
        raise ValueError("Port must be between 1 and 65535")
    proto = str(protocol or "tcp").lower()
    if proto not in ("tcp", "udp"):
        raise ValueError("Protocol must be tcp or udp")
    spec = f"{p}/{proto}"
    if open_:
        res = open_port(spec, "panel-manual")
        return {"ok": bool(res.get("ok")), "port": spec, "output": res.get("output", "")}
    r = _sudo_ufw(["delete", "allow", spec])
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    return {"ok": True, "port": spec, "output": out}


def status() -> Dict[str, Any]:
    return {
        "ufw_active": ufw_active(),
        "lan": lan_subnet(),
        "containers": container_port_mappings(),
        "status": _status_raw(),
    }
