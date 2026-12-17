from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import firewall_service

router = APIRouter(prefix="/api/firewall", tags=["firewall"])


class ToggleBody(BaseModel):
    enabled: bool


class AddRuleBody(BaseModel):
    action: str = "allow"  # allow|deny|reject|limit
    direction: str = "in"  # in|out
    target: str = ""  # port / range / service / port/proto
    protocol: str = "tcp"  # tcp|udp|any
    from_ip: Optional[str] = None
    comment: Optional[str] = ""


class PortBody(BaseModel):
    port: int
    protocol: str = "tcp"


@router.get("/status")
def status(user=Depends(get_current_user)):
    return firewall_service.detailed_status()


@router.post("/enable")
def enable(body: ToggleBody, user=Depends(get_current_user)):
    try:
        return firewall_service.set_enabled(True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/disable")
def disable(body: ToggleBody, user=Depends(get_current_user)):
    try:
        return firewall_service.set_enabled(False)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/rules")
def add_rule(body: AddRuleBody, user=Depends(get_current_user)):
    try:
        return firewall_service.add_rule(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/rules/{num}")
def delete_rule(num: int, user=Depends(get_current_user)):
    try:
        return firewall_service.delete_rule(num)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/ports/open")
def open_port(body: PortBody, user=Depends(get_current_user)):
    try:
        return firewall_service.set_port(body.port, body.protocol, open_=True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/ports/close")
def close_port(body: PortBody, user=Depends(get_current_user)):
    try:
        return firewall_service.set_port(body.port, body.protocol, open_=False)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
