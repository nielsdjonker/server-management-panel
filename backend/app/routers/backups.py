from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import backup_service

router = APIRouter(prefix="/api/backups", tags=["backups"])


class CreateIn(BaseModel):
    label: Optional[str] = ""
    include_apps: bool = True
    include_vms: bool = True
    include_config: bool = True


class RestoreIn(BaseModel):
    restore_apps: bool = True
    restore_vms: bool = True
    restore_config: bool = True


@router.get("")
def list_backups(user=Depends(get_current_user)):
    return {"backups": backup_service.list_backups()}


@router.post("")
def create_backup(body: CreateIn, user=Depends(get_current_user)):
    try:
        return backup_service.create_backup(body.label or "", body.include_apps, body.include_vms, body.include_config)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/restore")
def restore_backup(name: str, body: RestoreIn, user=Depends(get_current_user)):
    try:
        return backup_service.restore_backup(name, body.restore_apps, body.restore_vms, body.restore_config)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{name}")
def delete_backup(name: str, user=Depends(get_current_user)):
    try:
        return backup_service.delete_backup(name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
