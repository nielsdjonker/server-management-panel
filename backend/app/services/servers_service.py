"""
Multi-server registry (master side).

Stored in data/servers.json:
  {"master_enabled": bool, "servers": [{id,name,base_url,token,enabled}]}

Any server can become master (master_enabled) and register other SMPV2
servers (workers) by base URL + pairing token. The master's remote proxy
(/api/remote/{id}/...) forwards API calls to the selected worker with its
stored token, so the browser always talks to the master origin.
Tokens are pairing tokens issued by the worker (see auth.create_pairing_token).
"""
import asyncio
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from ..config import DATA_DIR

SERVERS_FILE = DATA_DIR / "servers.json"
_lock = None  # single-threaded enough for JSON file via atomic write


def _load() -> Dict[str, Any]:
    if not SERVERS_FILE.exists():
        return {"master_enabled": False, "servers": []}
    try:
        data = json.loads(SERVERS_FILE.read_text())
        if isinstance(data, dict):
            data.setdefault("master_enabled", False)
            data.setdefault("servers", [])
            return data
    except Exception:
        pass
    return {"master_enabled": False, "servers": []}


def _save(data: Dict[str, Any]):
    SERVERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SERVERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    tmp.replace(SERVERS_FILE)


def get_state() -> Dict[str, Any]:
    data = _load()
    # never leak tokens to listing clients beyond first/last hints
    servers = []
    for s in data.get("servers") or []:
        servers.append({
            "id": s.get("id"), "name": s.get("name"), "base_url": s.get("base_url"),
            "enabled": bool(s.get("enabled", True)),
            "has_token": bool(s.get("token")),
        })
    return {"master_enabled": bool(data.get("master_enabled")), "servers": servers}


def set_master(enabled: bool) -> Dict[str, Any]:
    data = _load()
    data["master_enabled"] = bool(enabled)
    _save(data)
    return get_state()


def _validate_url(raw: str) -> str:
    u = str(raw or "").strip().rstrip("/")
    if not re.match(r"^https?://[A-Za-z0-9._-]+(:\d+)?$", u):
        raise ValueError("Invalid base URL. Use http(s)://host[:port] with no path, e.g. http://192.168.2.105:8443")
    return u


def add_server(spec: Dict[str, Any]) -> Dict[str, Any]:
    name = str(spec.get("name") or "").strip()
    if not name:
        raise ValueError("Name is required")
    base_url = _validate_url(spec.get("base_url") or "")
    token = str(spec.get("token") or "").strip()
    if not token:
        raise ValueError("Pairing token is required (generate it on the worker: Servers page)")
    data = _load()
    if any((s.get("base_url") or "") == base_url for s in data["servers"]):
        raise ValueError("A server with this URL is already registered")
    entry = {"id": uuid.uuid4().hex, "name": name, "base_url": base_url, "token": token,
             "enabled": bool(spec.get("enabled", True))}
    data["servers"].append(entry)
    _save(data)
    return {"id": entry["id"], "name": name, "base_url": base_url, "enabled": entry["enabled"]}


def update_server(server_id: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    data = _load()
    for s in data["servers"]:
        if s.get("id") == server_id:
            if spec.get("name"):
                s["name"] = str(spec["name"]).strip()
            if spec.get("base_url"):
                s["base_url"] = _validate_url(spec["base_url"])
            if spec.get("token"):
                s["token"] = str(spec["token"]).strip()
            if "enabled" in spec and spec["enabled"] is not None:
                s["enabled"] = bool(spec["enabled"])
            _save(data)
            return {"id": s["id"], "name": s["name"], "base_url": s["base_url"], "enabled": s["enabled"]}
    raise FileNotFoundError("Server not found")


def delete_server(server_id: str) -> Dict[str, Any]:
    data = _load()
    data["servers"] = [s for s in data["servers"] if s.get("id") != server_id]
    _save(data)
    return {"ok": True}


def get_server(server_id: str) -> Dict[str, Any]:
    for s in _load().get("servers") or []:
        if s.get("id") == server_id:
            return s
    raise FileNotFoundError("Server not found")


def test_connection(base_url: str, token: str) -> Dict[str, Any]:
    url = _validate_url(base_url) + "/api/system/stats"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode() or "{}")
            return {"ok": True, "hostname": data.get("hostname"), "status": resp.status}
    except Exception as e:
        raise ValueError(f"Could not reach/verify that server: {e}") from e


HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailers', 'transfer-encoding', 'upgrade', 'content-encoding', 'content-length'}


async def proxy_request(request: Request, server_id: str, path: str):
    """Forward an API request to a registered worker (REST only)."""
    if not _load().get("master_enabled"):
        raise HTTPException(status_code=503, detail="Multi-server (master mode) is not enabled on this server")
    try:
        srv = get_server(server_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Server not found")
    if not srv.get("enabled", True):
        raise HTTPException(status_code=503, detail="Server is disabled")

    target = f"{srv['base_url']}/{path}"
    if request.url.query:
        target += "?" + request.url.query

    headers = {}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in HOP or lk in ('host', 'authorization', 'cookie', 'content-length'):
            continue
        headers[k] = v
    headers["Authorization"] = f"Bearer {srv.get('token','')}"

    body = await request.body()
    req = urllib.request.Request(target, data=body if body else None, headers=headers, method=request.method)

    def _open():
        try:
            return urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as e:
            return e

    try:
        resp = await asyncio.to_thread(_open)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Worker unreachable: {e}")

    status_code = getattr(resp, "status", None) or resp.getcode()
    content_type = resp.headers.get("content-type") if hasattr(resp, "headers") else None
    out_headers = {}
    try:
        for k, v in resp.headers.items():
            if k.lower() in HOP or k.lower() == 'set-cookie':
                continue
            out_headers[k] = v
    except Exception:
        pass

    def _gen():
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                resp.close()
            except Exception:
                pass

    return StreamingResponse(_gen(), status_code=status_code, headers=out_headers, media_type=content_type or None)
