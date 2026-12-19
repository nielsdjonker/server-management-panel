from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import schedule_service

router = APIRouter(prefix="/api/schedules", tags=["schedules"])


class ScheduleBody(BaseModel):
    name: str = ""
    kind: str = "host"  # host|container|app|vm
    targets: Optional[List[str]] = None
    days: List[int] = []
    time: str = "04:00"
    enabled: bool = True


@router.get("")
def list_all(user=Depends(get_current_user)):
    return {"schedules": schedule_service.list_schedules()}


@router.post("")
def create(body: ScheduleBody, user=Depends(get_current_user)):
    try:
        return schedule_service.create_schedule(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{schedule_id}")
def update(schedule_id: str, body: ScheduleBody, user=Depends(get_current_user)):
    try:
        return schedule_service.update_schedule(schedule_id, body.model_dump())
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{schedule_id}")
def delete(schedule_id: str, user=Depends(get_current_user)):
    return schedule_service.delete_schedule(schedule_id)


@router.post("/{schedule_id}/run-now")
def run_now(schedule_id: str, user=Depends(get_current_user)):
    for s in schedule_service.list_schedules():
        if s.get("id") == schedule_id:
            return schedule_service.execute_schedule(s)
    raise HTTPException(status_code=404, detail="Schedule not found")
