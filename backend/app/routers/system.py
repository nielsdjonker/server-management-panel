from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from ..auth import get_current_user
from ..services import system_service

router = APIRouter(prefix="/api/system", tags=["system"])


class ServiceAction(BaseModel):
    action: str


class PowerAction(BaseModel):
    action: str


@router.get("/stats")
def stats(user=Depends(get_current_user)):
    return system_service.get_stats()


@router.get("/metrics")
def metrics(hours: int = 24, user=Depends(get_current_user)):
    from ..services import metrics_service
    return metrics_service.get_history(hours=hours)


@router.get("/disks-health")
def disks_health(user=Depends(get_current_user)):
    return system_service.get_disk_health()


@router.get("/processes")
def processes(limit: int = 30, user=Depends(get_current_user)):
    return {"processes": system_service.list_processes(limit=limit)}


@router.get("/services")
def services(user=Depends(get_current_user)):
    return system_service.list_services()


@router.post("/services/{name}")
def service_action(name: str, body: ServiceAction, user=Depends(get_current_user)):
    try:
        return system_service.service_action(name, body.action)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/power")
def power(body: PowerAction, user=Depends(get_current_user)):
    try:
        return system_service.power_action(body.action)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
