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


class ProxyHostEdit(BaseModel):
    name: Optional[str] = None
    domains: Any = None
    target: Optional[str] = None
    tls_mode: Optional[str] = None
    enabled: Optional[bool] = None
    strip_forwarded: Optional[bool] = None


@router.get("/status")
def get_status(user=Depends(get_current_user)):
    return proxy_service.status()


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
