import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR", BASE_DIR.parent / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "panel.db"
SECRET_KEY_FILE = DATA_DIR / "secret.key"
ADMIN_FILE = DATA_DIR / "admin.json"

APPS_DIR = Path(os.environ.get("PANEL_APPS_DIR", DATA_DIR / "apps"))
APPS_DIR.mkdir(parents=True, exist_ok=True)

FILE_ROOTS = os.environ.get("PANEL_FILE_ROOTS", "/home,/srv,/var/www,/mnt").split(",")
FILE_ROOTS = [p.strip() for p in FILE_ROOTS if p.strip()]

PANEL_HOST = os.environ.get("PANEL_HOST", "0.0.0.0")
PANEL_PORT = int(os.environ.get("PANEL_PORT", "8443"))
PANEL_VERSION = "1.0"

# Default token lifetime (hours)
TOKEN_TTL_HOURS = 24 * 7
