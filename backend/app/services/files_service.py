import os
import shutil
import stat
import zipfile
import re
import uuid
from pathlib import Path
from typing import List, Optional

from ..config import FILE_ROOTS


_bind_roots_cache = {"at": 0.0, "roots": []}


def _container_bind_roots() -> List[Path]:
    """Host bind-mount sources of existing containers (e.g. Homey's /.homey-shs),
    so their files can be browsed/edited in the Files tab. Cached for 15s."""
    import time as _time
    import subprocess as _sp
    import json as _json
    now = _time.time()
    if now - _bind_roots_cache["at"] < 15:
        return list(_bind_roots_cache["roots"])
    found = []
    try:
        r = _sp.run(["docker", "ps", "-aq"], capture_output=True, text=True, timeout=8)
        ids = [x.strip() for x in r.stdout.splitlines() if x.strip()]
        if ids and r.returncode == 0:
            r2 = _sp.run(["docker", "inspect", *ids], capture_output=True, text=True, timeout=15)
            if r2.returncode == 0:
                for insp in _json.loads(r2.stdout):
                    for m in insp.get("Mounts") or []:
                        if m.get("Type") == "bind" and m.get("Source"):
                            p = Path(m["Source"])
                            try:
                                p = p.resolve() if p.exists() else p
                            except Exception:
                                pass
                            if p.exists() and p not in found:
                                found.append(p if p.is_dir() else p.parent)
    except Exception:
        pass
    _bind_roots_cache["at"] = now
    _bind_roots_cache["roots"] = found
    return list(found)


def _allowed_roots() -> List[Path]:
    roots = []
    for r in FILE_ROOTS:
        try:
            p = Path(r).expanduser().resolve()
            if p.exists():
                roots.append(p)
        except Exception:
            continue
    # always allow /tmp and the user's home if present
    for extra in ["/tmp", str(Path.home())]:
        p = Path(extra).resolve()
        if p.exists() and p not in roots:
            roots.append(p)
    # plus container bind-mount sources so container files are editable
    for p in _container_bind_roots():
        if p not in roots:
            roots.append(p)
    # Root Access (Dashboard): while elevated, the whole filesystem is browsable
    try:
        from ..auth import is_root_elevated
        if is_root_elevated():
            rootfs = Path("/")
            if rootfs not in roots:
                roots.append(rootfs)
    except Exception:
        pass
    return roots


def list_roots():
    return [{"path": str(p), "name": p.name or str(p)} for p in _allowed_roots()]


def _resolve(path: str) -> Path:
    if not path:
        raise ValueError("Path required")
    p = Path(path).expanduser().resolve()
    roots = _allowed_roots()
    if not any(p == r or r in p.parents for r in roots):
        raise PermissionError("Path is outside allowed roots")
    return p


def list_dir(path: str):
    p = _resolve(path)
    if not p.exists():
        raise FileNotFoundError("Not found")
    if not p.is_dir():
        raise NotADirectoryError("Not a directory")
    items = []
    for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        try:
            st = child.stat()
            items.append({
                "name": child.name,
                "path": str(child),
                "is_dir": child.is_dir(),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "mode": stat.filemode(st.st_mode),
            })
        except Exception:
            items.append({
                "name": child.name,
                "path": str(child),
                "is_dir": child.is_dir(),
                "size": 0,
                "mtime": 0,
                "mode": "?",
            })
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "items": items}


def read_file(path: str, max_bytes: int = 1024 * 1024):
    p = _resolve(path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError("File not found")
    size = p.stat().st_size
    with open(p, "rb") as f:
        data = f.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    try:
        text = data.decode("utf-8")
        is_text = True
    except Exception:
        text = data.decode("utf-8", errors="replace")
        is_text = False
    return {"path": str(p), "size": size, "truncated": truncated, "is_text": is_text, "content": text}


def write_file(path: str, content: str):
    p = _resolve(path)
    if p.exists() and p.is_dir():
        raise IsADirectoryError("Path is a directory")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return {"ok": True, "path": str(p)}


def mkdir(path: str):
    p = _resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": str(p)}


def _force_rm(p: Path):
    """Delete even root-owned/read-only trees (container bind-mount data is
    often owned by root or a container uid). Falls back to sudo rm -rf;
    the path has already been validated by _resolve/_app_dir callers."""
    import subprocess
    if p.is_dir() and not p.is_symlink():
        try:
            shutil.rmtree(p)
            return
        except PermissionError:
            pass
        except OSError:
            try:
                shutil.rmtree(p)
                return
            except Exception:
                pass
    else:
        try:
            p.unlink()
            return
        except PermissionError:
            pass
    r = subprocess.run(["sudo", "-n", "/usr/bin/rm", "-rf", "--", str(p)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or p.exists():
        err = ((r.stderr or r.stdout) or "").strip()
        raise PermissionError(err or f"Could not delete {p} (permission denied even via sudo)")


def remove(path: str):
    p = _resolve(path)
    # safety: don't allow deleting root-level allowed dirs themselves
    if p in _allowed_roots():
        raise PermissionError("Refusing to delete an allowed root")
    _force_rm(p)
    return {"ok": True}


def rename(src: str, dst: str):
    """Rename or move a file/folder (used by both Rename and Move)."""
    ps = _resolve(src)
    pd = _resolve(dst)
    if not ps.exists():
        raise FileNotFoundError("Source not found")
    if ps == pd:
        return {"ok": True, "path": str(pd)}
    if pd.exists():
        raise FileExistsError(f"Destination already exists: {pd}")
    if ps.is_dir() and (pd == ps or ps in pd.parents):
        raise ValueError("Cannot move a folder into itself")
    pd.parent.mkdir(parents=True, exist_ok=True)
    try:
        ps.rename(pd)
    except OSError:
        # Cross-device move (e.g. /home -> /mnt): fall back to copy+delete
        shutil.move(str(ps), str(pd))
    return {"ok": True, "path": str(pd)}


def zip_path(path: str, dest: Optional[str] = None):
    p = _resolve(path)
    if not p.exists():
        raise FileNotFoundError("Not found")
    if dest and str(dest).strip():
        dest_path = _resolve(dest)
    else:
        dest_path = p.parent / (p.name + ".zip")

    # Ensure .zip extension
    if dest_path.suffix.lower() != ".zip":
        dest_path = _resolve(str(dest_path) + ".zip")

    if dest_path.exists():
        raise FileExistsError(f"Destination already exists: {dest_path.name}")
    if p.is_dir() and (dest_path == p or p in dest_path.parents):
        raise ValueError("Cannot create a zip inside the source directory")
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        if p.is_file():
            zf.write(p, arcname=p.name)
        else:
            base = p.parent
            for root, dirs, files in os.walk(p):
                root_p = Path(root)
                # add directories (including empty ones)
                for d in dirs:
                    full = root_p / d
                    arc = full.relative_to(base)
                    zf.write(full, arcname=str(arc) + "/")
                for f in files:
                    full = root_p / f
                    arc = full.relative_to(base)
                    zf.write(full, arcname=str(arc))
            # handle completely empty directory
            if not any(p.iterdir()):
                zf.write(p, arcname=p.name + "/")
    return {"ok": True, "path": str(dest_path), "name": dest_path.name}


def unzip_path(path: str, dest: Optional[str] = None):
    p = _resolve(path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError("Zip file not found")
    if not zipfile.is_zipfile(p):
        raise ValueError("Not a valid zip file")

    if dest and str(dest).strip():
        out = _resolve(dest)
    else:
        name = p.name
        if name.lower().endswith(".zip"):
            name = name[:-4] or (p.stem + "_extracted")
        out = p.parent / name

    out_resolved = out.resolve()
    roots = _allowed_roots()
    if not any(out_resolved == r or r in out_resolved.parents for r in roots):
        raise PermissionError("Destination is outside allowed roots")

    # Prevent zip-slip
    with zipfile.ZipFile(p, "r") as zf:
        members = zf.infolist()
        for member in members:
            target = (out_resolved / member.filename).resolve()
            if not any(target == r or r in target.parents for r in roots):
                raise PermissionError(f"Zip entry escapes allowed roots: {member.filename}")

        out_resolved.mkdir(parents=True, exist_ok=True)
        for member in members:
            target = (out_resolved / member.filename).resolve()
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)

    return {"ok": True, "path": str(out_resolved), "name": out_resolved.name}


# --- Chunked uploads for big files ---
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _upload_staging(upload_id: str) -> Path:
    if not _UPLOAD_ID_RE.match(upload_id or ""):
        raise ValueError("Invalid upload id")
    from ..config import DATA_DIR
    d = (DATA_DIR / "uploads" / upload_id).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def start_chunked_upload(path: str, filename: str):
    dest_dir = _resolve(path)
    if not dest_dir.exists() or not dest_dir.is_dir():
        raise ValueError("Destination must be an existing directory")
    safe_name = Path(filename or "upload.bin").name
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("Invalid filename")
    upload_id = uuid.uuid4().hex
    staging = _upload_staging(upload_id)
    meta = {"filename": safe_name, "dest_dir": str(dest_dir)}
    import json as _json
    (staging / "meta.json").write_text(_json.dumps(meta))
    return {"ok": True, "upload_id": upload_id, "filename": safe_name}


def save_chunk(upload_id: str, index: int, data: bytes):
    staging = _upload_staging(upload_id)
    if index < 0 or index > 100000:
        raise ValueError("Invalid chunk index")
    part = staging / f"part-{index:06d}"
    with open(part, "wb") as f:
        f.write(data)
    return {"ok": True, "index": index, "size": len(data)}


def complete_chunked_upload(upload_id: str):
    import json as _json
    staging = _upload_staging(upload_id)
    meta_path = staging / "meta.json"
    if not meta_path.exists():
        raise FileNotFoundError("Upload session not found")
    meta = _json.loads(meta_path.read_text())
    dest_dir = _resolve(meta["dest_dir"])
    dest = _resolve(str(dest_dir / meta["filename"]))
    parts = sorted(staging.glob("part-*"))
    if not parts:
        raise ValueError("No chunks received")
    # verify contiguous indices
    idxs = []
    for p in parts:
        try:
            idxs.append(int(p.name.split("-", 1)[1]))
        except Exception:
            pass
    if sorted(idxs) != list(range(len(idxs))):
        raise ValueError("Missing chunks - please retry the upload")
    with open(dest, "wb") as out:
        for p in parts:
            with open(p, "rb") as f:
                shutil.copyfileobj(f, out)
    shutil.rmtree(staging, ignore_errors=True)
    return {"ok": True, "path": str(dest), "name": dest.name, "size": dest.stat().st_size}


def cancel_chunked_upload(upload_id: str):
    try:
        staging = _upload_staging(upload_id)
        shutil.rmtree(staging, ignore_errors=True)
    except Exception:
        pass
    return {"ok": True}
