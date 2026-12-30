import os
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from .auth import ensure_admin
from .routers import auth, system, docker, vms, apps, files as files_router, terminal, firewall as firewall_router, proxy as proxy_router, schedules as schedules_router, servers as servers_router, settings as settings_router, vpn as vpn_router, backups as backups_router, customs as customs_router

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent.parent / "frontend"

app = FastAPI(title="VoidServer Panel", version="1.3")  # keep in sync with config.PANEL_VERSION

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(system.router)
app.include_router(docker.router)
app.include_router(vms.router)
app.include_router(apps.router)
app.include_router(files_router.router)
app.include_router(terminal.router)
app.include_router(firewall_router.router)
app.include_router(proxy_router.router)
app.include_router(schedules_router.router)
app.include_router(servers_router.router)
app.include_router(settings_router.router)
app.include_router(vpn_router.router)
app.include_router(backups_router.router)
app.include_router(customs_router.router)


@app.on_event("startup")
def startup():
    created = ensure_admin()
    if created:
        print("[panel] Created default admin user: admin / admin (change this immediately)")
    # Keep host-firewall container-port rules in sync for existing containers.
    try:
        import threading

        def _fw_sync():
            try:
                from .services import firewall_service
                firewall_service.sync_all_container_ports()
            except Exception:
                pass

        threading.Thread(target=_fw_sync, daemon=True).start()
    except Exception:
        pass
    # Metric history sampler (24h) + restart scheduler
    try:
        from .services import metrics_service, schedule_service
        metrics_service.start_sampler()
        from .services import settings_service as _settings_service
        _settings_service.start_auto_update_checker()
        schedule_service.start_scheduler()
    except Exception:
        pass


@app.get("/api/health")
def health():
    return {"ok": True}


# Serve frontend
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def index():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return HTMLResponse("<h1>VoidServer Panel</h1><p>Frontend not found.</p>")


@app.get("/{path:path}")
def spa_fallback(path: str, request: Request):
    # Don't hijack API paths
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    # serve static file if it exists
    target = (FRONTEND_DIR / path).resolve()
    if FRONTEND_DIR.resolve() in target.parents and target.exists() and target.is_file():
        return FileResponse(str(target))
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse({"detail": "Not found"}, status_code=404)
