from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import settings_service

router = APIRouter(prefix="/api/settings", tags=["settings"])


class PortIn(BaseModel):
    port: Any = None


@router.get("")
def get_settings(user=Depends(get_current_user)):
    return {"settings": settings_service.get_settings()}


@router.get("/updates")
def update_status(user=Depends(get_current_user)):
    return {"status": settings_service.get_update_status()}


class AutoUpdateIn(BaseModel):
    enabled: bool = False


@router.post("/updates/check")
def check_updates(user=Depends(get_current_user)):
    try:
        return {"result": settings_service.check_updates(fetch=True)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


class ApplyBody(BaseModel):
    sudo_password: Optional[str] = None


@router.post("/updates/apply")
def apply_updates(body: ApplyBody = None, user=Depends(get_current_user)):
    return settings_service.apply_update_async((body.sudo_password if body else None))


@router.post("/updates/auto")
def set_auto_update(body: AutoUpdateIn, user=Depends(get_current_user)):
    return {"status": settings_service.set_auto_update(body.enabled)}


@router.post("/port")
def set_port(body: PortIn, user=Depends(get_current_user)):
    try:
        return settings_service.apply_port(body.port)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
