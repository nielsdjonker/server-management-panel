"""WG-Easy integration: native client management via its HTTP API.

The panel talks to the local WG-Easy container (HTTP on its published
web port) using HTTP Basic Auth with the WG-Easy admin credentials the
user saves once on the VPN page (stored mode-600 in data/, never
returned by the API). This replaces embedding the WG-Easy web UI in an
iframe for day-to-day client management; the iframe is only used for
the first-run setup wizard, which the API cannot complete for an
already-initialised instance.
"""
import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from ..config import DATA_DIR

CREDS_FILE = DATA_DIR / "wg_credentials.json"


class WgAuthError(RuntimeError):
    pass


def _find_wg_app() -> Optional[Dict[str, Any]]:
    try:
        from . import apps_service
        candidates = [a for a in apps_service.list_apps() if a.get("template") == "wg-easy"]
        # Prefer a running instance if several WG-Easy apps exist.
        for a in candidates:
            if a.get("status") == "running":
                return a
        return candidates[0] if candidates else None
    except Exception:
        return None


def _creds() -> Optional[Tuple[str, str]]:
    try:
        data = json.loads(CREDS_FILE.read_text())
        u = str(data.get("username") or "")
        p = str(data.get("password") or "")
        return (u, p) if u and p else None
    except Exception:
        return None


def _base_url(app: Dict[str, Any]) -> str:
    return f"http://127.0.0.1:{app.get('port') or 51821}"


def _request(app, method: str, path: str, body=None, raw: bool = False, timeout: int = 20):
    creds = _creds()
    if not creds:
        raise WgAuthError("WG-Easy credentials not configured")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_base_url(app) + path, data=data, method=method)
    token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            if raw:
                return payload, resp.headers.get_content_type()
            text = payload.decode("utf-8", "replace")
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        if e.code in (401, 403):
            raise WgAuthError(f"WG-Easy rejected the saved credentials ({e.code}). If 2FA is enabled in WG-Easy, the API does not work — disable 2FA or use the WG-Easy panel directly.")
        raise RuntimeError(f"WG-Easy API {method} {path} failed ({e.code}): {snippet}")
    except Exception as e:
        raise RuntimeError(f"WG-Easy API {method} {path} failed: {e}")


def get_status() -> Dict[str, Any]:
    app = _find_wg_app()
    if not app:
        return {"installed": False, "running": False, "has_credentials": False, "authenticated": False}
    running = app.get("status") == "running"
    has_creds = _creds() is not None
    authenticated = False
    if running and has_creds:
        try:
            _request(app, "GET", "/api/client?page=1&pageSize=1")
            authenticated = True
        except Exception:
            authenticated = False
    return {
        "installed": True,
        "running": running,
        "app_name": app.get("name"),
        "display_name": app.get("display_name") or app.get("name"),
        "port": app.get("port") or 51821,
        "status": app.get("status"),
        "has_credentials": has_creds,
        "authenticated": authenticated,
    }


def save_credentials(username: str, password: str) -> Dict[str, Any]:
    username = (username or "").strip()
    if not username or not password:
        raise ValueError("Username and password are required")
    CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CREDS_FILE.write_text(json.dumps({"username": username, "password": password}))
    try:
        os.chmod(CREDS_FILE, 0o600)
    except OSError:
        pass
    # Verify immediately (raises WgAuthError/ValueError with a clear message)
    st = get_status()
    if not st["authenticated"]:
        raise WgAuthError("WG-Easy rejected these credentials (check username/password; 2FA must be disabled for API access).")
    return st


def clear_credentials():
    try:
        CREDS_FILE.unlink()
    except FileNotFoundError:
        pass


def _require_app():
    app = _find_wg_app()
    if not app:
        raise RuntimeError("WG-Easy app is not installed")
    if app.get("status") != "running":
        raise RuntimeError("WG-Easy app is not running — start it on the Apps page")
    return app


def _normalize_clients(data) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get("clients") or []
    return []


def list_clients() -> List[Dict[str, Any]]:
    app = _require_app()
    return _normalize_clients(_request(app, "GET", "/api/client?page=1&pageSize=100"))


def create_client(name: str) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        raise ValueError("Client name is required")
    app = _require_app()
    return _request(app, "POST", "/api/client", {"name": name, "expiresAt": None})


def delete_client(client_id: int) -> Dict[str, Any]:
    app = _require_app()
    return _request(app, "DELETE", f"/api/client/{int(client_id)}")


def set_client_enabled(client_id: int, enabled: bool) -> Dict[str, Any]:
    app = _require_app()
    action = "enable" if enabled else "disable"
    return _request(app, "POST", f"/api/client/{int(client_id)}/{action}", {})


def client_configuration(client_id: int) -> bytes:
    app = _require_app()
    payload, _ct = _request(app, "GET", f"/api/client/{int(client_id)}/configuration", raw=True)
    return payload


def client_qrcode_svg(client_id: int) -> bytes:
    app = _require_app()
    payload, _ct = _request(app, "GET", f"/api/client/{int(client_id)}/qrcode.svg", raw=True)
    return payload
