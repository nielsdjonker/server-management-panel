from typing import Optional, Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import proxy_service

router = APIRouter(prefix="/api/proxy", tags=["proxy"])


class ProxyHostIn(BaseModel):
    name: Optional[str] = None
    domains: Any = None  # list[str] or comma/space-separated string
    target: Optional[str] = None  # host:port, e.g. 192.168.2.55:8123
    tls_mode: Optional[str] = "auto"  # auto | internal | off
    enabled: Optional[bool] = True
    strip_forwarded: Optional[bool] = False  # strip X-Forwarded-For upstream (e.g. HAOS landing page)
    backend_https: Optional[bool] = False  # backend itself speaks HTTPS (self-signed ok)


class ProxyHostEdit(BaseModel):
    name: Optional[str] = None
    domains: Any = None
    target: Optional[str] = None
    tls_mode: Optional[str] = None
    enabled: Optional[bool] = None
    strip_forwarded: Optional[bool] = None
    backend_https: Optional[bool] = None


@router.get("/status")
def get_status(user=Depends(get_current_user)):
    return proxy_service.status()


class ProxySettingsIn(BaseModel):
    backend: Optional[str] = None  # ignored: Traefik is the only backend since v0.1.11
    acme_email: Optional[str] = None
    wildcard_domain: Optional[str] = None
    cloudflare_token: Optional[str] = None  # empty = keep existing
    clear_cloudflare_token: Optional[bool] = False


@router.get("/settings")
def get_settings(user=Depends(get_current_user)):
    return {"settings": proxy_service.get_settings()}


@router.post("/settings")
def update_settings(body: ProxySettingsIn, user=Depends(get_current_user)):
    try:
        result = proxy_service.update_settings(body.model_dump(exclude_none=True))
        # Re-apply live config for the (possibly new) backend right away.
        try:
            applied = proxy_service.apply_config()
            result["applied"] = applied
            result["warnings"] = applied.get("warnings", [])
        except Exception as e:
            result["applied"] = None
            result["warnings"] = [f"Settings saved, but applying proxy config failed: {e}"]
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/hosts")
def list_hosts(user=Depends(get_current_user)):
    return {"hosts": proxy_service.list_hosts()}


@router.post("/hosts")
def create_host(body: ProxyHostIn, user=Depends(get_current_user)):
    try:
        return proxy_service.create_host(body.model_dump(exclude_none=True))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/hosts/{host_id}/edit")
def edit_host(host_id: str, body: ProxyHostEdit, user=Depends(get_current_user)):
    try:
        return proxy_service.edit_host(host_id, body.model_dump(exclude_none=True))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/hosts/{host_id}/delete")
def delete_host(host_id: str, user=Depends(get_current_user)):
    try:
        return proxy_service.delete_host(host_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/apply")
def apply(user=Depends(get_current_user)):
    try:
        return proxy_service.apply_config()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
