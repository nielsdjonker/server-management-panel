from typing import List, Optional, Any, Dict
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from ..auth import get_current_user
from ..services import docker_service, firewall_service

router = APIRouter(prefix="/api/docker", tags=["docker"])


class ActionBody(BaseModel):
    action: str


class RunBody(BaseModel):
    name: Optional[str] = None
    image: str
    ports: Optional[List[str]] = None
    env: Optional[List[str]] = None
    volumes: Optional[List[str]] = None
    restart: Optional[str] = "unless-stopped"
    cmd: Optional[Any] = None
    network: Optional[str] = None
    extra_args: Optional[List[str]] = None


@router.get("/info")
def info(user=Depends(get_current_user)):
    return docker_service.info()


@router.get("/containers")
def containers(all: bool = True, user=Depends(get_current_user)):
    try:
        return {"containers": docker_service.list_containers(all=all)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/images")
def images(user=Depends(get_current_user)):
    try:
        return {"images": docker_service.list_images()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/containers/{name}/action")
def container_action(name: str, body: ActionBody, user=Depends(get_current_user)):
    try:
        return docker_service.container_action(name, body.action)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/containers/{name}/logs")
def logs(name: str, tail: int = 200, user=Depends(get_current_user)):
    try:
        return docker_service.container_logs(name, tail=tail)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/containers/{name}/inspect")
def inspect(name: str, user=Depends(get_current_user)):
    try:
        return docker_service.container_inspect(name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/stats")
def stats(user=Depends(get_current_user)):
    return {"stats": docker_service.container_stats()}


@router.post("/pull")
def pull(body: Dict[str, Any], user=Depends(get_current_user)):
    image = body.get("image")
    if not image:
        raise HTTPException(status_code=400, detail="image required")
    try:
        return docker_service.pull_image(image)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/run")
def run(body: RunBody, user=Depends(get_current_user)):
    try:
        return docker_service.run_container(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/images/{image}")
def remove_image(image: str, user=Depends(get_current_user)):
    try:
        return docker_service.remove_image(image)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


class RecreateBody(BaseModel):
    image: Optional[str] = None
    ports: Optional[List[str]] = None
    env: Optional[List[str]] = None
    volumes: Optional[List[str]] = None
    restart: Optional[str] = None
    cmd: Optional[Any] = None


class ComposeBody(BaseModel):
    content: str


@router.get("/containers/{name}/summary")
def summary(name: str, user=Depends(get_current_user)):
    try:
        return docker_service.summarize_container(name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/containers/{name}/recreate")
def recreate(name: str, body: RecreateBody, user=Depends(get_current_user)):
    try:
        return docker_service.recreate_container(name, body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/containers/{name}/compose")
def get_compose(name: str, user=Depends(get_current_user)):
    try:
        return docker_service.read_compose(name)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/containers/{name}/compose")
def put_compose(name: str, body: ComposeBody, user=Depends(get_current_user)):
    try:
        return docker_service.write_compose(name, body.content)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/containers/{name}/compose/restart")
def compose_restart(name: str, user=Depends(get_current_user)):
    try:
        return docker_service.compose_up(name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/firewall/status")
def firewall_status(user=Depends(get_current_user)):
    try:
        return firewall_service.status()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/firewall/apply-existing")
def firewall_apply_existing(user=Depends(get_current_user)):
    try:
        return firewall_service.sync_all_container_ports()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/prune")
def prune(user=Depends(get_current_user)):
    try:
        return docker_service.system_prune()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
