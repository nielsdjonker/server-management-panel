from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
import asyncio
import socket

from ..auth import get_current_user, verify_token_string
from ..services import vm_service

router = APIRouter(prefix="/api/vms", tags=["vms"])


class VMAction(BaseModel):
    action: str


class CreateVM(BaseModel):
    name: str
    memory_mb: int = 2048
    vcpus: int = 2
    disk_gb: int = 20
    iso_path: Optional[str] = None
    mode: Optional[str] = "iso"  # iso | import
    disk_image_path: Optional[str] = None  # .qcow2/.vdi/.img/.raw/.vmdk for import mode
    template_slug: Optional[str] = None  # VM template slug for template mode
    target_disk_gb: Optional[int] = None  # optional: grow imported disk to at least this many GiB
    os_variant: str = "generic"
    boot_type: Optional[str] = "bios"  # bios (legacy SeaBIOS) | uefi (OVMF, e.g. HAOS/appliance images)
    network: str = "default"
    graphics: str = "vnc,listen=0.0.0.0"
    disk_path: Optional[str] = None


@router.get("/info")
def info(user=Depends(get_current_user)):
    return vm_service.info()


@router.get("")
def list_vms(user=Depends(get_current_user)):
    try:
        return {"vms": vm_service.list_vms()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/action")
def action(name: str, body: VMAction, user=Depends(get_current_user)):
    try:
        return vm_service.vm_action(name, body.action)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{name}/xml")
def xml(name: str, user=Depends(get_current_user)):
    try:
        return {"name": name, "xml": vm_service.get_xml(name)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


class EditVM(BaseModel):
    new_name: Optional[str] = None
    memory_mb: Optional[int] = None
    vcpus: Optional[int] = None
    autostart: Optional[bool] = None
    disk_gb: Optional[int] = None
    iso_path: Optional[str] = None  # None=leave, ""=detach, else path (staged automatically)
    boot_order: Optional[list] = None  # e.g. ["cdrom", "hd", "network"]
    boot_type: Optional[str] = None  # bios | uefi; None = leave unchanged. Change requires the VM shut off
    network: Optional[str] = None  # coded: nat:<net> | isolated:<net> | bridge:<dev> | macvtap:<iface> | none


@router.get("/{name}/summary")
def summary(name: str, user=Depends(get_current_user)):
    try:
        return vm_service.summarize_vm(name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/delete")
def delete(name: str, user=Depends(get_current_user)):
    try:
        return vm_service.delete_vm(name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{name}/edit")
def edit(name: str, body: EditVM, user=Depends(get_current_user)):
    try:
        return vm_service.edit_vm(name, body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


class TemplateBody(BaseModel):
    name: str = ""
    source_vm: str = ""


@router.get("/templates")
def list_templates(user=Depends(get_current_user)):
    return {"templates": vm_service.list_vm_templates()}


@router.post("/templates")
def create_template(body: TemplateBody, user=Depends(get_current_user)):
    try:
        return vm_service.create_vm_template(body.source_vm, body.name)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/templates/{slug}")
def delete_template(slug: str, user=Depends(get_current_user)):
    try:
        return vm_service.delete_vm_template(slug)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/isos")
def isos(user=Depends(get_current_user)):
    return {"isos": vm_service.list_isos()}


@router.get("/networks")
def networks(user=Depends(get_current_user)):
    return {"networks": vm_service.list_networks()}


@router.get("/host-interfaces")
def host_interfaces(user=Depends(get_current_user)):
    return vm_service.list_host_interfaces()


@router.get("/pools")
def pools(user=Depends(get_current_user)):
    return {"pools": vm_service.list_storage_pools()}


@router.get("/os-variants")
def os_variants(user=Depends(get_current_user)):
    return {"variants": vm_service.list_os_variants()}


@router.post("/create")
def create(body: CreateVM, user=Depends(get_current_user)):
    try:
        return vm_service.create_vm(body.model_dump())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# WebSocket TCP proxy for noVNC -> VNC (qemu)
# Connects to local VNC port for the given VM.
@router.websocket("/ws/vnc/{name}")
async def vnc_ws(websocket: WebSocket, name: str, token: str = ""):
    # simple token auth via query param
    payload = verify_token_string(token)
    if not payload or not payload.get("sub"):
        await websocket.close(code=4401)
        return

    port = vm_service.get_vnc_port(name)
    if not port:
        await websocket.accept()
        await websocket.send_text("VNC not available for this VM (is it running with VNC graphics?)")
        await websocket.close()
        return

    await websocket.accept()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
    except Exception as e:
        await websocket.send_text(f"Failed to connect to VNC: {e}")
        await websocket.close()
        return

    async def ws_to_tcp():
        try:
            while True:
                msg = await websocket.receive()
                if "bytes" in msg and msg["bytes"] is not None:
                    writer.write(msg["bytes"])
                    await writer.drain()
                elif "text" in msg and msg["text"] is not None:
                    # noVNC shouldn't send text, but handle gracefully
                    writer.write(msg["text"].encode())
                    await writer.drain()
                elif msg.get("type") == "websocket.disconnect":
                    break
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def tcp_to_ws():
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                await websocket.send_bytes(data)
        except Exception:
            pass
        finally:
            try:
                await websocket.close()
            except Exception:
                pass

    t1 = asyncio.create_task(ws_to_tcp())
    t2 = asyncio.create_task(tcp_to_ws())
    done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:
        pass
