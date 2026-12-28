from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from ..auth import get_current_user
from ..services import wg_service

router = APIRouter(prefix="/api/vpn", tags=["vpn"])


class CredentialsIn(BaseModel):
    username: str
    password: str


class CreateClientIn(BaseModel):
    name: str


class EnabledIn(BaseModel):
    enabled: bool


def _handle(fn):
    try:
        return fn()
    except wg_service.WgAuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/status")
def status(user=Depends(get_current_user)):
    return {"status": wg_service.get_status()}


@router.post("/credentials")
def save_credentials(body: CredentialsIn, user=Depends(get_current_user)):
    return _handle(lambda: {"status": wg_service.save_credentials(body.username, body.password)})


@router.delete("/credentials")
def clear_credentials(user=Depends(get_current_user)):
    wg_service.clear_credentials()
    return {"ok": True}


class SetupIn(BaseModel):
    username: str
    password: str
    confirm_password: Optional[str] = None
    host: str = ""
    port: int = 51820


@router.post("/setup")
def setup_admin(body: SetupIn, user=Depends(get_current_user)):
    return _handle(lambda: {"status": wg_service.setup_create_admin(
        body.username, body.password, body.confirm_password, body.host, body.port)})


@router.get("/clients")
def list_clients(user=Depends(get_current_user)):
    return _handle(lambda: {"clients": wg_service.list_clients()})


@router.post("/clients")
def create_client(body: CreateClientIn, user=Depends(get_current_user)):
    return _handle(lambda: wg_service.create_client(body.name))


@router.delete("/clients/{client_id}")
def delete_client(client_id: int, user=Depends(get_current_user)):
    return _handle(lambda: wg_service.delete_client(client_id))


@router.post("/clients/{client_id}/enabled")
def set_enabled(client_id: int, body: EnabledIn, user=Depends(get_current_user)):
    return _handle(lambda: wg_service.set_client_enabled(client_id, body.enabled))


@router.get("/clients/{client_id}/configuration")
def client_configuration(client_id: int, user=Depends(get_current_user)):
    data = _handle(lambda: wg_service.client_configuration(client_id))
    import re as _re
    slug = ""
    try:
        for c in wg_service.list_clients():
            if int(c.get("id") or 0) == client_id:
                slug = _re.sub(r"[^A-Za-z0-9_-]+", "-", str(c.get("name") or "")).strip("-")
                break
    except Exception:
        slug = ""
    fname = f"{slug}.conf" if slug else f"wg-client-{client_id}.conf"
    return Response(content=data, media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/clients/{client_id}/qrcode.svg")
def client_qrcode(client_id: int, user=Depends(get_current_user)):
    data = _handle(lambda: wg_service.client_qrcode_svg(client_id))
    return Response(content=data, media_type="image/svg+xml")
