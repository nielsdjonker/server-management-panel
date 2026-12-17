import os
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel
from ..auth import get_current_user
from ..services import files_service

router = APIRouter(prefix="/api/files", tags=["files"])


class PathBody(BaseModel):
    path: str


class WriteBody(BaseModel):
    path: str
    content: str


class RenameBody(BaseModel):
    src: str
    dst: str


class ZipBody(BaseModel):
    path: str
    dest: Optional[str] = None


class UnzipBody(BaseModel):
    path: str
    dest: Optional[str] = None


@router.get("/roots")
def roots(user=Depends(get_current_user)):
    return {"roots": files_service.list_roots()}


@router.get("/list")
def list_dir(path: str, user=Depends(get_current_user)):
    try:
        return files_service.list_dir(path)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/read")
def read_file(path: str, user=Depends(get_current_user)):
    try:
        return files_service.read_file(path)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/write")
def write_file(body: WriteBody, user=Depends(get_current_user)):
    try:
        return files_service.write_file(body.path, body.content)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/mkdir")
def mkdir(body: PathBody, user=Depends(get_current_user)):
    try:
        return files_service.mkdir(body.path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/delete")
def delete(body: PathBody, user=Depends(get_current_user)):
    try:
        return files_service.remove(body.path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/rename")
def rename(body: RenameBody, user=Depends(get_current_user)):
    try:
        return files_service.rename(body.src, body.dst)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/zip")
def zip_path(body: ZipBody, user=Depends(get_current_user)):
    try:
        return files_service.zip_path(body.path, body.dest)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/unzip")
def unzip_path(body: UnzipBody, user=Depends(get_current_user)):
    try:
        return files_service.unzip_path(body.path, body.dest)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/download")
def download(path: str, user=Depends(get_current_user)):
    # auth via get_current_user (supports query token)
    try:
        p = files_service._resolve(path)
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(str(p), filename=p.name)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


class ChunkInitBody(BaseModel):
    path: str
    filename: str


class ChunkCompleteBody(BaseModel):
    upload_id: str


@router.post("/upload/init")
def upload_init(body: ChunkInitBody, user=Depends(get_current_user)):
    try:
        return files_service.start_chunked_upload(body.path, body.filename)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/upload/chunk")
async def upload_chunk(upload_id: str = Form(...), index: int = Form(...), chunk: UploadFile = File(...), user=Depends(get_current_user)):
    try:
        data = await chunk.read()
        return files_service.save_chunk(upload_id, index, data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/upload/complete")
def upload_complete(body: ChunkCompleteBody, user=Depends(get_current_user)):
    try:
        return files_service.complete_chunked_upload(body.upload_id)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/upload/cancel")
def upload_cancel(body: ChunkCompleteBody, user=Depends(get_current_user)):
    return files_service.cancel_chunked_upload(body.upload_id)


@router.post("/upload")
async def upload(path: str = Form(...), file: UploadFile = File(...), user=Depends(get_current_user)):
    try:
        dest_dir = files_service._resolve(path)
        if not dest_dir.exists() or not dest_dir.is_dir():
            raise HTTPException(status_code=400, detail="Destination must be an existing directory")
        dest = dest_dir / (file.filename or "upload.bin")
        # avoid escaping dir
        dest = files_service._resolve(str(dest))
        with open(dest, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        return {"ok": True, "path": str(dest)}
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
