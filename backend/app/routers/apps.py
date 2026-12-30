from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from ..auth import get_current_user
from ..services import apps_service

router = APIRouter(prefix="/api/apps", tags=["apps"])


class CreateApp(BaseModel):
    name: str
    kind: str = "website"  # website | game
    template: str = "static-html"
    port: Optional[int] = None
    description: Optional[str] = ""
    # template-specific
    memory: Optional[str] = None
    server_pass: Optional[str] = None
    gslt: Optional[str] = None
    steam_appid: Optional[str] = None
    share_name: Optional[str] = None
    smb_user: Optional[str] = None
    smb_pass: Optional[str] = None
    tunnel_token: Optional[str] = None
    curseforge_key: Optional[str] = None


class ComposeUpdate(BaseModel):
    content: str


class ImportCompose(BaseModel):
    name: str
    compose: Optional[str] = None
    compose_path: Optional[str] = None
    port: Optional[int] = None
    description: Optional[str] = ""
    autostart: bool = False


class ActionBody(BaseModel):
    action: str


class KindBody(BaseModel):
    kind: Optional[str] = None  # website | game | docker
    display_name: Optional[str] = None
    description: Optional[str] = None


@router.get("/templates")
def templates(user=Depends(get_current_user)):
    return {"templates": apps_service.list_templates()}


@router.get("")
def list_apps(user=Depends(get_current_user)):
    return {"apps": apps_service.list_apps()}


@router.post("")
def create_app(body: CreateApp, user=Depends(get_current_user)):
    try:
        return apps_service.create_app(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/import")
def import_compose(body: ImportCompose, user=Depends(get_current_user)):
    try:
        return apps_service.import_compose(body.model_dump())
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


class CustomTemplateBody(BaseModel):
    name: str = ""
    source_type: str = ""  # app | container
    source_name: str = ""


@router.post("/templates/custom")
def create_custom_template(body: CustomTemplateBody, user=Depends(get_current_user)):
    try:
        if body.source_type == "app":
            entry = apps_service.create_template_from_app(body.source_name, body.name)
        elif body.source_type == "container":
            entry = apps_service.create_template_from_container(body.source_name, body.name)
        else:
            raise HTTPException(status_code=400, detail="source_type must be app or container")
        return {"ok": True, "slug": entry.get("slug"), "name": entry.get("name")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/templates/custom/{slug}")
def delete_custom_template(slug: str, user=Depends(get_current_user)):
    return apps_service.delete_custom_template(slug)


@router.get("/{name}")
def get_app(name: str, user=Depends(get_current_user)):
    try:
        return apps_service.get_app(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="App not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{name}/compose")
def update_compose(name: str, body: ComposeUpdate, user=Depends(get_current_user)):
    try:
        return apps_service.update_compose(name, body.content)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/kind")
def set_kind(name: str, body: KindBody, user=Depends(get_current_user)):
    try:
        return apps_service.update_app_kind(name, body.kind, body.display_name, body.description)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="App not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/action")
def action(name: str, body: ActionBody, user=Depends(get_current_user)):
    try:
        return apps_service.app_action(name, body.action)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{name}/logs")
def logs(name: str, tail: int = 200, user=Depends(get_current_user)):
    try:
        return apps_service.get_logs(name, tail=tail)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
