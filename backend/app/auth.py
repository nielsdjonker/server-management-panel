import os
import json
import secrets
import hashlib
import hmac
import base64
import time
from typing import Optional

from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from .config import SECRET_KEY_FILE, ADMIN_FILE, TOKEN_TTL_HOURS

security = HTTPBearer(auto_error=False)


def _load_or_create_secret() -> str:
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_text().strip()
    key = secrets.token_hex(32)
    SECRET_KEY_FILE.write_text(key)
    os.chmod(SECRET_KEY_FILE, 0o600)
    return key


SECRET_KEY = _load_or_create_secret()


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


def get_admin():
    if not ADMIN_FILE.exists():
        return None
    return json.loads(ADMIN_FILE.read_text())


def save_admin(username: str, password: str):
    data = {"username": username, "password_hash": hash_password(password)}
    ADMIN_FILE.write_text(json.dumps(data))
    os.chmod(ADMIN_FILE, 0o600)


def ensure_admin():
    # Default admin is created on first run; password must be changed on first login.
    if not get_admin():
        save_admin("admin", "admin")
        return True
    return False


def authenticate(username: str, password: str) -> bool:
    admin = get_admin()
    if not admin:
        return False
    return admin["username"] == username and verify_password(password, admin["password_hash"])


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def create_token(username: str) -> str:
    payload = {"sub": username, "exp": int(time.time()) + TOKEN_TTL_HOURS * 3600}
    payload_b = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(SECRET_KEY.encode(), payload_b.encode(), hashlib.sha256).hexdigest()
    return f"{payload_b}.{sig}"


# --- Pairing tokens (multi-server master<->worker) -----------------------------
# A long-lived token a master server presents to this worker. Rotating it
# bumps the epoch in data/pairing_epoch.json, instantly invalidating old ones.
from .config import DATA_DIR as _DATA_DIR

_PAIRING_EPOCH_FILE = _DATA_DIR / "pairing_epoch.json"


def _pairing_epoch() -> int:
    try:
        if _PAIRING_EPOCH_FILE.exists():
            return int(json.loads(_PAIRING_EPOCH_FILE.read_text()).get("epoch", 0))
    except Exception:
        pass
    return 0


def create_pairing_token(username: str) -> str:
    payload = {
        "sub": username,
        "kind": "pairing",
        "epoch": _pairing_epoch(),
        "exp": int(time.time()) + 10 * 365 * 24 * 3600,
    }
    payload_b = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(SECRET_KEY.encode(), payload_b.encode(), hashlib.sha256).hexdigest()
    return f"{payload_b}.{sig}"


def rotate_pairing_token_epoch() -> int:
    new_epoch = _pairing_epoch() + 1
    try:
        _PAIRING_EPOCH_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PAIRING_EPOCH_FILE.write_text(json.dumps({"epoch": new_epoch}))
        os.chmod(_PAIRING_EPOCH_FILE, 0o600)
    except Exception:
        pass
    return new_epoch


def _verify_token(token: str) -> Optional[dict]:
    try:
        payload_b, sig = token.rsplit(".", 1)
    except ValueError:
        return None
    expected = hmac.new(SECRET_KEY.encode(), payload_b.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_b64decode(payload_b))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    if payload.get("kind") == "pairing" and int(payload.get("epoch", -1)) != _pairing_epoch():
        return None  # pairing token was rotated/revoked
    return payload


# --- Root elevation (Dashboard "Root Access") ----------------------------------
# Single-admin panel: after the user proves knowledge of the OS/sudo password
# (verified with `sudo -S -v`, which also caches sudo credentials for ~15 min),
# the panel is "elevated" until the expiry below. Elevation unlocks a root
# terminal shell and full-filesystem browsing in Files. Auto-expires.
import subprocess as _subprocess
import getpass as _getpass

ROOT_TTL_SECONDS = 15 * 60
_root_until = 0.0


def is_root_elevated() -> bool:
    return time.time() < _root_until


def root_status() -> dict:
    from datetime import datetime, timezone
    elevated = is_root_elevated()
    return {
        "elevated": elevated,
        "user": _getpass.getuser(),
        "expires_at": datetime.fromtimestamp(_root_until, tz=timezone.utc).isoformat() if elevated else None,
        "ttl_seconds": ROOT_TTL_SECONDS,
    }


def verify_sudo_password(password: str) -> bool:
    if not password:
        return False
    try:
        r = _subprocess.run(
            ["sudo", "-S", "-p", "", "-v"],
            input=password + "\n",
            capture_output=True, text=True, timeout=20,
        )
        return r.returncode == 0
    except Exception:
        return False


def enable_root(password: str) -> bool:
    global _root_until
    if not verify_sudo_password(password):
        return False
    _root_until = time.time() + ROOT_TTL_SECONDS
    return True


def disable_root() -> None:
    global _root_until
    _root_until = 0.0
    try:
        _subprocess.run(["sudo", "-k"], capture_output=True, timeout=10)
    except Exception:
        pass


def get_current_user(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(security),
):
    token = None
    if creds:
        token = creds.credentials
    if not token:
        # also allow cookie or query token (for websocket/download)
        token = request.cookies.get("panel_token")
    if not token:
        token = request.query_params.get("token")
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    payload = _verify_token(token)
    if not payload or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return payload["sub"]


def verify_token_string(token: str) -> Optional[dict]:
    return _verify_token(token)
