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


@router.post("/port")
def set_port(body: PortIn, user=Depends(get_current_user)):
    try:
        return settings_service.apply_port(body.port)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
