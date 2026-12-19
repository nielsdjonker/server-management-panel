from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth import get_current_user, create_pairing_token, rotate_pairing_token_epoch
from ..services import servers_service

router = APIRouter(tags=["servers"])


class MasterBody(BaseModel):
    enabled: bool


class ServerBody(BaseModel):
    name: str = ""
    base_url: str = ""
    token: Optional[str] = None
    enabled: Optional[bool] = True


class TestBody(BaseModel):
    base_url: str
    token: str


# --- registry / master management (this server) ---
@router.get("/api/servers/state")
def state(user=Depends(get_current_user)):
    return servers_service.get_state()


@router.post("/api/servers/master")
def set_master(body: MasterBody, user=Depends(get_current_user)):
    return servers_service.set_master(body.enabled)


@router.post("/api/servers")
def add(body: ServerBody, user=Depends(get_current_user)):
    try:
        return servers_service.add_server(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/api/servers/{server_id}")
def update(server_id: str, body: ServerBody, user=Depends(get_current_user)):
    try:
        return servers_service.update_server(server_id, body.model_dump())
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/servers/{server_id}")
def delete(server_id: str, user=Depends(get_current_user)):
    return servers_service.delete_server(server_id)


@router.post("/api/servers/test")
def test(body: TestBody, user=Depends(get_current_user)):
    try:
        return servers_service.test_connection(body.base_url, body.token)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/servers/pairing-token")
def issue_pairing_token(user=Depends(get_current_user)):
    """Issue/rotate THIS server's pairing token for a master to use."""
    epoch = rotate_pairing_token_epoch()
    token = create_pairing_token(user)
    return {"token": token, "epoch": epoch, "user": user}


# --- remote proxy (master forwards REST calls to a worker) ---
@router.api_route("/api/remote/{server_id}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def remote_proxy(request: Request, server_id: str, path: str, user=Depends(get_current_user)):
    return await servers_service.proxy_request(request, server_id, path)
