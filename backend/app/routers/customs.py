from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import custom_service

router = APIRouter(prefix="/api/customs", tags=["customs"])


class ActionIn(BaseModel):
    action: str  # up | down | restart


@router.get("")
def list_customs(user=Depends(get_current_user)):
    return {"customs": custom_service.list_customs()}


class AddIn(BaseModel):
    path: str


@router.post("")
def add_custom(body: AddIn, user=Depends(get_current_user)):
    try:
        return {"custom": custom_service.add_custom(body.path)}
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{slug}")
def remove_custom(slug: str, user=Depends(get_current_user)):
    try:
        return custom_service.remove_custom(slug)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/{slug}/action")
def custom_action(slug: str, body: ActionIn, user=Depends(get_current_user)):
    try:
        return custom_service.custom_action(slug, body.action)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{slug}/logs")
def custom_logs(slug: str, tail: int = 300, user=Depends(get_current_user)):
    try:
        return {"logs": custom_service.custom_logs(slug, tail)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
