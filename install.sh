#!/usr/bin/env bash
# =============================================================================
#  Server Management Panel v1.4 (SMP) - Installer
# -----------------------------------------------------------------------------
#  Installs everything the panel needs on a clean Ubuntu Server and starts it:
#    * Python virtualenv + panel dependencies (FastAPI/Uvicorn)
#    * Docker + Docker Compose v2
#    * KVM / libvirt / virt-install (VMs, incl. .qcow2/.vdi import support)
#    * UFW firewall (container ports are opened automatically by the panel)
#    * systemd service "server-panel" (enabled = starts on every boot)
#    * Restricted sudo permissions for exactly the commands the panel runs
#
#  Usage (from inside the panel folder):
#      chmod +x install.sh
#      sudo ./install.sh                # install + start
#      sudo ./install.sh --port 9000    # custom panel port
#      sudo ./install.sh --user voidserver
#
#  Safe to re-run: it is idempotent (skips/reuses what's already installed).
#  Default login after install:  admin / admin  (you will be forced to change it)
# =============================================================================
set -euo pipefail

PANEL_NAME="Server Management Panel v1.4 (SMP)"
PANEL_PORT="${PANEL_PORT:-8443}"
PANEL_HOST="${PANEL_HOST:-0.0.0.0}"
# Who the panel service should run as: the user who invoked sudo, else $USER
PANEL_USER="${SUDO_USER:-${USER:-}}"
SKIP_APT=0
UPDATE_CODE=0
PANEL_DIR_ARG=""
DETECT_ONLY=0

# Resolve the script's real location (follows symlinks like install.sh)
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
SERVICE_NAME="server-panel"

log()  { printf '\n\033[1;34m== SMP v1.4 ==\033[0m [+%s] %s\n' "$(fmt_duration $(( SECONDS - START_TS )))" "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

# --- Progress tracker: step bar + elapsed + ETA -------------------------------
START_TS=$SECONDS
TOTAL_STEPS=10
CURRENT_STEP=0
fmt_duration() {
  local s="${1:-0}"
  printf '%02d:%02d' $(( s / 60 )) $(( s % 60 ))
}
progress() {
  CURRENT_STEP=$(( CURRENT_STEP + 1 ))
  local elapsed=$(( SECONDS - START_TS ))
  local pct=$(( CURRENT_STEP * 100 / TOTAL_STEPS ))
  local width=24
  local filled=$(( CURRENT_STEP * width / TOTAL_STEPS ))
  local empty=$(( width - CURRENT_STEP * width / TOTAL_STEPS ))
  local bar="" i
  for ((i=0; i<filled; i++)); do bar="${bar}#"; done
  for ((i=0; i<empty; i++)); do bar="${bar}-"; done
  local eta="--:--"
  if [ "$CURRENT_STEP" -ge "$TOTAL_STEPS" ]; then
    eta="00:00"
  elif [ "$CURRENT_STEP" -gt 0 ] && [ "$elapsed" -gt 0 ]; then
    eta="$(fmt_duration $(( elapsed * (TOTAL_STEPS - CURRENT_STEP) / CURRENT_STEP )))"
  fi
  printf '\n[progress] [%s] %3d%%  step %d/%d  elapsed %s  eta %s  | %s\n' \
    "$bar" "$pct" "$CURRENT_STEP" "$TOTAL_STEPS" "$(fmt_duration "$elapsed")" "$eta" "$*"
}

usage() {
  cat <<EOF
$PANEL_NAME installer

Usage: sudo $0 [--user USER] [--port PORT] [--panel-dir DIR] [--skip-apt] [--update] [--detect-only] [--help]

  The panel folder is auto-detected: put this script anywhere inside (or above)
  your panel folder - any folder name works. Or point at it explicitly:

  --panel-dir DIR  Panel folder (contains requirements.txt + backend/)
  --detect-only    Only print the detected panel folder and exit
  --user USER   OS user the panel runs as (default: the sudo user)
  --port PORT   Panel TCP port (default: 8443, or the port saved on the
                Settings page; can also be changed later in the panel)
  --with-wg     Install the WG-Easy WireGuard VPN app during a FRESH install
  --with-proxy  Install the Traefik proxy manager app during a FRESH install
  --without-proxy  Skip the proxy manager (base install; enable anytime in Settings)
  --skip-apt    Skip apt-get update/install (only refresh venv, sudoers + service; used by in-panel updates)
  --update      Pull the latest panel code first (git checkouts only, fast-forward),
                then install/refresh deps + service and restart. Your data/ folder
                (admin login, apps, uploads) is never touched by an update.
  --help        Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --port) PANEL_PORT="${2:?--port needs a value}"; PORT_EXPLICIT=1; shift 2 ;;
    --user) PANEL_USER="${2:?--user needs a value}"; shift 2 ;;
    --with-wg) WG_CHOICE=install; shift ;;
    --without-wg) WG_CHOICE=skip; shift ;;
    --with-proxy) PROXY_CHOICE=install; shift ;;
    --without-proxy) PROXY_CHOICE=skip; shift ;;
    --skip-apt) SKIP_APT=1; shift ;;
    --update) UPDATE_CODE=1; shift ;;
    --panel-dir) PANEL_DIR_ARG="${2:?--panel-dir needs a value}"; shift 2 ;;
    --detect-only) DETECT_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown argument: $1 (try --help)" ;;
  esac
done

[ -n "$PANEL_USER" ] && [ "$PANEL_USER" != "root" ] || PANEL_USER="${SUDO_USER:-voidserver}"
id "$PANEL_USER" >/dev/null 2>&1 || die "User '$PANEL_USER' does not exist. Pass --user <username>."
is_panel_root() {
  [ -f "$1/requirements.txt" ] && [ -d "$1/backend" ] && [ -f "$1/backend/app/main.py" ]
}

find_panel_dir() {
  # 0) explicit --panel-dir
  if [ -n "$PANEL_DIR_ARG" ]; then
    local d
    d="$(cd "$PANEL_DIR_ARG" 2>/dev/null && pwd)" || die "--panel-dir '$PANEL_DIR_ARG' does not exist."
    is_panel_root "$d" || die "--panel-dir '$d' does not look like a panel folder (needs requirements.txt + backend/app/main.py)."
    PANEL_DIR="$d"; return 0
  fi
  # 1) script dir + ancestors (script may sit in any subfolder, e.g. SMP/)
  local d="$SCRIPT_DIR" _i
  for _i in 1 2 3 4 5; do
    if is_panel_root "$d"; then PANEL_DIR="$d"; return 0; fi
    [ "$d" = "/" ] && break
    d="$(dirname "$d")"
  done
  # 2) current directory + ancestors
  d="$(pwd)"
  for _i in 1 2 3 4 5; do
    if is_panel_root "$d"; then PANEL_DIR="$d"; return 0; fi
    [ "$d" = "/" ] && break
    d="$(dirname "$d")"
  done
  # 3) subfolders (depth 1-2) of script dir / cwd - script may sit above the panel folder
  local cand=() base child uniq=()
  for base in "$SCRIPT_DIR" "$(pwd)"; do
    for child in "$base"/*/ "$base"/*/*/; do
      child="${child%/}"
      [ -d "$child" ] || continue
      if is_panel_root "$child"; then
        local dup=0 existing
        for existing in "${uniq[@]:-}"; do [ "$existing" = "$child" ] && dup=1; done
        [ "$dup" -eq 0 ] && uniq+=("$child")
      fi
    done
  done
  cand=("${uniq[@]:-}")
  if [ "${#cand[@]}" -eq 1 ] && [ -n "${cand[0]:-}" ]; then PANEL_DIR="${cand[0]}"; return 0; fi
  if [ "${#cand[@]}" -gt 1 ]; then
    local named=() c
    for c in "${cand[@]}"; do
      case "$(basename "$c" | tr '[:upper:]' '[:lower:]')" in *panel*|*smpv*) named+=("$c");; esac
    done
    if [ "${#named[@]}" -eq 1 ]; then PANEL_DIR="${named[0]}"; return 0; fi
    echo "Multiple panel folders found:" >&2
    printf '  %s
' "${cand[@]}" >&2
    die "Ambiguous - pass --panel-dir <path> to choose one."
  fi
  return 1
}

if ! find_panel_dir; then
  die "Could not find the panel folder (searched: script folder + parents, current folder + parents, and subfolders of both). Place this script anywhere inside your panel folder (any folder name/subfolder works), or pass --panel-dir /path/to/panel."
fi

# --- Distro detection (Ubuntu/Debian via apt, Fedora/RHEL-family via dnf) -----
SMP_OS_RELEASE_FILE="${SMP_OS_RELEASE_FILE:-/etc/os-release}"
DISTRO_ID="$(grep -E '^ID=' "$SMP_OS_RELEASE_FILE" 2>/dev/null | head -1 | cut -d= -f2 | tr -d '"' | tr -d "'" || true)"
DISTRO_ID_LIKE="$(grep -E '^ID_LIKE=' "$SMP_OS_RELEASE_FILE" 2>/dev/null | head -1 | cut -d= -f2 | tr -d '"' | tr -d "'" || true)"
DISTRO_FAMILY=""
case "$DISTRO_ID" in
  ubuntu|debian) DISTRO_FAMILY="debian" ;;
  fedora|rhel|centos|rocky|almalinux) DISTRO_FAMILY="dnf" ;;
  *)
    case " $DISTRO_ID_LIKE " in
      *" debian "*) DISTRO_FAMILY="debian" ;;
      *" rhel "*|*" fedora "*) DISTRO_FAMILY="dnf" ;;
    esac
    ;;
esac

if [ "$DETECT_ONLY" -eq 1 ]; then
  echo "DISTRO_DETECTED=${DISTRO_ID:-unknown} (family: ${DISTRO_FAMILY:-unsupported})"
  echo "PANEL_DIR=$PANEL_DIR"
  exit 0
fi


# --- privilege helper: run as root directly, or via sudo ---------------------
run_root() {
  if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    "$@"
  else
    sudo "$@"
  fi
}
if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  log "Requesting sudo rights (you may be asked for your password)..."
  sudo -v || die "sudo failed - re-run with sudo: sudo $0"
fi

# --- 0a. Fresh vs existing install + hidden install dir ------------------------
# Existing installs (data/admin.json or a server-panel unit from a previous
# run) are updates: they skip the proxy-manager choice later and keep any
# Traefik app already created.
FRESH_INSTALL=1
if [ -f "$PANEL_DIR/data/admin.json" ] || [ -f "/etc/systemd/system/$SERVICE_NAME.service" ]; then
  FRESH_INSTALL=0
fi

# The panel lives in a hidden folder (~/.server-panel) so its files aren't
# casually visible/deletable next to everyday data. A visible folder is
# moved there on install/update; only a README.md stub is left behind.
PANEL_USER_HOME="$(getent passwd "$PANEL_USER" 2>/dev/null | cut -d: -f6)"
HIDDEN_PANEL_DIR="${PANEL_USER_HOME:-/home/$PANEL_USER}/.server-panel"
if [ -n "${PANEL_USER_HOME:-}" ] && [ "$PANEL_DIR" != "$HIDDEN_PANEL_DIR" ]; then
  case "$PANEL_DIR" in
    "$HIDDEN_PANEL_DIR"|"$HIDDEN_PANEL_DIR"/*)
      : ;;  # already inside the hidden dir
    *)
      if [ -e "$HIDDEN_PANEL_DIR" ] && [ -n "$(ls -A "$HIDDEN_PANEL_DIR" 2>/dev/null)" ]; then
        die "Hidden panel dir $HIDDEN_PANEL_DIR already exists and is not empty - move it away or install from there directly."
      fi
      log "Moving panel install to hidden folder $HIDDEN_PANEL_DIR (only a README.md will be left in $PANEL_DIR)..."
      OLD_PANEL_DIR="$PANEL_DIR"
      run_root systemctl stop "$SERVICE_NAME" >/dev/null 2>&1 || true
      run_root mkdir -p "$(dirname "$HIDDEN_PANEL_DIR")"
      run_root mv "$OLD_PANEL_DIR" "$HIDDEN_PANEL_DIR"
      PANEL_DIR="$HIDDEN_PANEL_DIR"
      SCRIPT_DIR="$PANEL_DIR"
      # Visible stub: just a README pointing at the hidden install.
      run_root mkdir -p "$OLD_PANEL_DIR"
      cat > "$OLD_PANEL_DIR/README.md" <<EOF
# Server Management Panel — moved

The panel itself now lives in the hidden folder:

  $HIDDEN_PANEL_DIR

This visible folder intentionally contains only this README so the
panel files can't be deleted by accident. Manage the panel at
http://<server-ip>:$PANEL_PORT (or the port set in Settings).

Updates:  cd $HIDDEN_PANEL_DIR && sudo ./install.sh --update
Service:  sudo systemctl status server-panel
EOF
      run_root chown "$PANEL_USER" "$OLD_PANEL_DIR/README.md" "$OLD_PANEL_DIR" 2>/dev/null || true
      log "Panel moved to $PANEL_DIR"
      ;;
  esac
fi

if [ -z "${DISTRO_FAMILY:-}" ]; then
  die "Unsupported distribution '${DISTRO_ID:-unknown}'. Supported: Ubuntu/Debian (apt) and Fedora/RHEL-family (dnf)."
fi

export DEBIAN_FRONTEND=noninteractive

echo "======================================================================"
echo " $PANEL_NAME - Installer"
echo " Panel dir : $PANEL_DIR"
echo " Panel user: $PANEL_USER"
echo " Panel URL : http://<server-ip>:$PANEL_PORT"
echo "======================================================================"

# --- 0. Optional: pull latest panel code (git checkouts only) ------------------
progress "Checking for panel code updates"
if [ "$UPDATE_CODE" -eq 1 ]; then
  log "Checking for panel code updates..."
  if [ -d "$PANEL_DIR/.git" ]; then
    if sudo -u "$PANEL_USER" git -C "$PANEL_DIR" pull --ff-only; then
      log "Panel code updated."
    else
      warn "git pull failed (local changes or no remote?). Continuing with the code already in $PANEL_DIR."
    fi
  else
    warn "This folder is not a git checkout, so there is nothing to pull."
    warn "To update manually: copy the new panel files over $PANEL_DIR, preserving the data/ folder (and .venv), then re-run this installer."
    warn "Continuing with the code already present..."
  fi
fi

# --- 1. System packages --------------------------------------------------------
progress "System packages ($DISTRO_FAMILY)"
if [ "$SKIP_APT" -eq 0 ] && [ "$DISTRO_FAMILY" = "dnf" ]; then
  log "Fedora/RHEL-family install (dnf): Python, KVM/libvirt, UFW..."
  # python3-pip also provides a working venv module on Fedora.
  run_root dnf install -y \
    python3-pip git curl avahi-daemon bridge-utils ufw \
    qemu-system-x86 qemu-img libvirt edk2-ovmf osinfo-db smartmontools
  # virt-install lives in its own package on Fedora 43+ ("virtinst" before):
  run_root dnf install -y virt-install || run_root dnf install -y virtinst
  # Docker: Fedora ships Podman natively; the panel needs Docker + the
  # Compose plugin, so use Docker's official installer when missing.
  if command -v docker >/dev/null 2>&1; then
    log "Docker already present."
  else
    log "Installing Docker CE (official get.docker.com script)..."
    curl -fsSL https://get.docker.com | run_root sh
  fi
  # The panel's firewall management is UFW-based; on Fedora/RHEL the
  # default firewalld must yield to it (same as docs say for the port).
  run_root systemctl disable --now firewalld >/dev/null 2>&1 || true
  run_root systemctl enable ufw >/dev/null 2>&1 || true
elif [ "$SKIP_APT" -eq 0 ]; then
  log "Updating package lists..."
  run_root apt-get update -y
  log "Installing system packages (Docker, KVM/libvirt, Python venv, UFW)..."
  # NOTE: 'qemu-kvm' is a virtual package with no candidate on newer Ubuntu;
  # use qemu-system-x86 explicitly. qemu-utils provides qemu-img (.vdi/.qcow2 conversion).
  run_root apt-get install -y \
    python3-venv python3-pip \
    docker.io docker-compose-v2 \
    qemu-system-x86 qemu-utils \
    libvirt-daemon-system libvirt-clients virtinst \
    bridge-utils osinfo-db-tools smartmontools \
    ufw curl git avahi-daemon
  # Reverse proxy: the panel's Traefik app (Apps page template "Traefik Proxy")
  # runs as a Docker container managed from the Settings/Proxy pages —
  # nothing proxy-related needs installing on the host any more.
else
  warn "Skipping package install (--skip-apt). Docker/libvirt must already be installed."
fi

# --- 2. Enable services + group membership -------------------------------------
progress "Enabling Docker / libvirt + user groups"
log "Enabling Docker and libvirt services..."
run_root systemctl enable docker >/dev/null 2>&1 || true
run_root systemctl enable libvirtd >/dev/null 2>&1 || true
run_root systemctl start docker || true
run_root systemctl start libvirtd || true

log "Adding $PANEL_USER to docker/libvirt/kvm groups (for shell use; the service gets them via systemd too)..."
run_root usermod -aG docker,libvirt,kvm "$PANEL_USER" || true

# --- 3. Restricted sudoers for the panel ---------------------------------------
progress "Restricted sudo rules"
log "Installing restricted sudo rules for the panel user..."
SUDOERS_TMP="$(mktemp)"
cat > "$SUDOERS_TMP" <<EOF
# SMP panel: only the exact commands the panel itself runs as root.
$PANEL_USER ALL=(root) NOPASSWD: /usr/bin/systemctl start *, /usr/bin/systemctl stop *, /usr/bin/systemctl restart *, /usr/bin/systemctl enable *, /usr/bin/systemctl disable *, /usr/bin/systemctl is-active *, /usr/bin/systemctl daemon-reload, /usr/bin/virt-install *, /usr/bin/cp *, /usr/bin/chown *, /usr/bin/mkdir *, /usr/bin/chmod *, /usr/bin/install *, /usr/bin/qemu-img *, /usr/sbin/ufw *, /usr/sbin/smartctl *, /usr/bin/test *, /usr/bin/find *, /usr/bin/rm *, /usr/bin/systemctl reboot, /usr/bin/systemctl poweroff
EOF
run_root install -m 440 "$SUDOERS_TMP" /etc/sudoers.d/server-panel
rm -f "$SUDOERS_TMP"
run_root visudo -cf /etc/sudoers.d/server-panel >/dev/null || die "sudoers validation failed"

# --- 4. Python virtualenv + panel dependencies ---------------------------------
progress "Python virtualenv + dependencies (pip)"
log "Setting up Python virtualenv in $PANEL_DIR/.venv ..."
VENV_PY="$PANEL_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  rm -rf "$PANEL_DIR/.venv"
  sudo -u "$PANEL_USER" python3 -m venv "$PANEL_DIR/.venv" 2>/dev/null \
    || python3 -m venv "$PANEL_DIR/.venv"
fi
# Ownership must belong to the panel user whatever way the venv was created
run_root chown -R "$PANEL_USER" "$PANEL_DIR/.venv" 2>/dev/null || true
"$VENV_PY" -m pip install --quiet --upgrade pip || true
"$VENV_PY" -m pip install -r "$PANEL_DIR/requirements.txt"
"$VENV_PY" -c "import fastapi, uvicorn; print('panel deps OK:', fastapi.__version__)"

# --- 4b. Runtime-dir ownership + import preflight (blank-server hardening) -----
# On a fresh server the panel folder is often copied/extracted as root. The
# service runs as $PANEL_USER and must be able to write data/secret.key etc.,
# otherwise uvicorn exits instantly (systemctl: code=exited, status=1/FAILURE).
progress "Runtime ownership + preflight import"
log "Fixing runtime directory ownership for $PANEL_USER..."
run_root install -d -o "$PANEL_USER" -g "$PANEL_USER" -m 755 \
  "$PANEL_DIR" "$PANEL_DIR/data" "$PANEL_DIR/data/apps" "$PANEL_DIR/data/uploads" \
  || warn "Could not chown data dirs - check permissions on $PANEL_DIR/data manually."

log "Preflight: importing the panel as $PANEL_USER (same user the service runs as)..."
if ! ( cd "$PANEL_DIR" && sudo -u "$PANEL_USER" env PYTHONPATH="$PANEL_DIR" "$VENV_PY" -c "import backend.app.main" ); then
  die "Panel import failed as $PANEL_USER (see traceback above). Common causes: panel files missing/incomplete in $PANEL_DIR, or $PANEL_DIR/data not writable by $PANEL_USER. Fix, then re-run this installer."
fi
log "Preflight import OK."

# --- 5. systemd service ---------------------------------------------------------
# Respect a port changed on the Settings page (data/panel_settings.json)
# unless --port was given explicitly. The drop-in written by the panel
# itself also carries over (install.sh does not delete .d/ drop-ins).
if [ -z "${PORT_EXPLICIT:-}" ] && [ -f "$PANEL_DIR/data/panel_settings.json" ]; then
  SAVED_PORT="$(grep -oE '"port"[[:space:]]*:[[:space:]]*[0-9]+' "$PANEL_DIR/data/panel_settings.json" | grep -oE '[0-9]+$' | head -1 || true)"
  if [ -n "$SAVED_PORT" ]; then
    log "Using panel port $SAVED_PORT from Settings (data/panel_settings.json). Pass --port to override."
    PANEL_PORT="$SAVED_PORT"
  fi
fi
progress "Installing systemd service"
log "Installing systemd service ($SERVICE_NAME)..."
UNIT_TMP="$(mktemp)"
cat > "$UNIT_TMP" <<EOF
[Unit]
Description=Server Management Panel v1.4 (SMP)
After=network.target docker.service libvirtd.service
Wants=docker.service libvirtd.service

[Service]
Type=simple
User=$PANEL_USER
Group=$PANEL_USER
SupplementaryGroups=docker libvirt kvm
WorkingDirectory=$PANEL_DIR
Environment=PANEL_HOST=$PANEL_HOST
Environment=PANEL_PORT=$PANEL_PORT
ExecStart=$VENV_PY -m uvicorn backend.app.main:app --host $PANEL_HOST --port $PANEL_PORT
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
run_root install -m 644 "$UNIT_TMP" "/etc/systemd/system/$SERVICE_NAME.service"
rm -f "$UNIT_TMP"
run_root systemctl daemon-reload
run_root systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true
run_root systemctl restart "$SERVICE_NAME"

# --- 6. Health check + firewall sync --------------------------------------------
progress "Waiting for panel health check"
log "Waiting for the panel to come up..."
OK=0
for _ in $(seq 1 20); do
  if curl -fsS -m 3 "http://127.0.0.1:$PANEL_PORT/api/health" >/dev/null 2>&1; then OK=1; break; fi
  sleep 1
done
if [ "$OK" -ne 1 ]; then
  warn "Panel did not come up within 20 seconds. Last service log lines:"
  run_root journalctl -u "$SERVICE_NAME" -n 40 --no-pager >&2 || true
  die "INSTALL FAILED: the panel service is not responding (see log above). Fix the error shown, then re-run this installer."
else
  log "Panel is responding on port $PANEL_PORT."
fi

# Open existing containers' ports in UFW (also kept in sync by the panel itself).
if [ -x "$VENV_PY" ]; then
  progress "Syncing firewall rules for containers"
  log "Syncing firewall rules for existing containers..."
  ( cd "$PANEL_DIR" && "$VENV_PY" - <<'PYEOF' ) || warn "Firewall sync skipped (see journal). You can re-run it from the Docker tab button."
from backend.app.services import firewall_service
res = firewall_service.sync_all_container_ports()
print("UFW active:", res.get("ufw_active"), "| container port rules ensured:", len(res.get("opened") or []))
PYEOF
fi

# --- 6b. Optional Traefik proxy manager (fresh installs only) ------------------
# Base installs ship WITHOUT the proxy manager. On a fresh install the
# user chooses (interactive prompt, or --with-proxy / --without-proxy);
# updates always skip this and never remove an existing Traefik app.
# It can be enabled at any time later from the panel Settings page.
if [ -z "${PROXY_CHOICE:-}" ]; then
  if [ "$FRESH_INSTALL" -eq 1 ]; then
    if [ -t 0 ]; then
      echo ""
      echo "Proxy manager (Traefik reverse proxy for domain HTTPS):"
      echo "  1) Install & start Traefik now"
      echo "  2) Skip for now (default - enable anytime in panel Settings)"
      printf "Choice [2]: "
      read -r _proxy_choice < /dev/tty || _proxy_choice=""
      case "${_proxy_choice:-2}" in
        1) PROXY_CHOICE=install ;;
        *) PROXY_CHOICE=skip ;;
      esac
    else
      log "Non-interactive install: skipping optional proxy manager (enable anytime in panel Settings, or re-run with --with-proxy)."
      PROXY_CHOICE=skip
    fi
  else
    log "Existing install detected — skipping proxy-manager choice (updates never add/remove it; manage it in panel Settings)."
    PROXY_CHOICE=skip
  fi
fi
if [ "${PROXY_CHOICE:-skip}" = "install" ]; then
  progress "Installing Traefik proxy manager"
  log "Creating and starting the Traefik proxy app..."
  if sudo -u "$PANEL_USER" env PYTHONPATH="$PANEL_DIR" "$VENV_PY" - <<'PYEOF'
from backend.app.services import apps_service
apps_service.create_app({"name": "traefik-proxy", "kind": "docker", "template": "traefik-proxy"})
print(apps_service.app_action("traefik-proxy", "up"))
PYEOF
  then
    log "Traefik proxy installed and started. Set its ACME email/Cloudflare token on the panel Settings page, then add hosts on the Proxy page."
  else
    warn "Traefik app creation failed — the base panel install is unaffected. Create it anytime from Apps → New app → Docker tab, or Settings."
  fi
fi

# --- 6c. Optional WG-Easy WireGuard VPN (fresh installs only) -------------------
# Same deal as the proxy manager: base installs ship without it, updates
# skip the question (and never remove an existing WG-Easy app), and it
# can be created any time later from the panel's VPN page / Apps page.
if [ -z "${WG_CHOICE:-}" ]; then
  if [ "$FRESH_INSTALL" -eq 1 ]; then
    if [ -t 0 ]; then
      echo ""
      echo "WireGuard VPN (WG-Easy web panel, UDP 51820):"
      echo "  1) Install & start WG-Easy now"
      echo "  2) Skip for now (default - enable anytime in panel Settings/VPN page)"
      printf "Choice [2]: "
      read -r _wg_choice < /dev/tty || _wg_choice=""
      case "${_wg_choice:-2}" in
        1) WG_CHOICE=install ;;
        *) WG_CHOICE=skip ;;
      esac
    else
      log "Non-interactive install: skipping optional WG-Easy VPN (enable anytime in panel VPN page, or re-run with --with-wg)."
      WG_CHOICE=skip
    fi
  else
    log "Existing install detected — skipping WG-Easy choice (manage it on the panel VPN page)."
    WG_CHOICE=skip
  fi
fi
if [ "${WG_CHOICE:-skip}" = "install" ]; then
  progress "Installing WG-Easy VPN"
  log "Creating and starting the WG-Easy app (web UI on port 51821, WireGuard UDP 51820)..."
  if sudo -u "$PANEL_USER" env PYTHONPATH="$PANEL_DIR" "$VENV_PY" - <<'PYEOF'
from backend.app.services import apps_service
apps_service.create_app({"name": "wg-easy", "kind": "docker", "template": "wg-easy", "port": 51821})
print(apps_service.app_action("wg-easy", "up"))
PYEOF
  then
    log "WG-Easy installed and started. Open the panel VPN page for the setup wizard; forward UDP 51820 on your router for outside access."
  else
    warn "WG-Easy creation failed — the base panel install is unaffected. Create it anytime from the panel VPN page."
  fi
fi

# Marker for the panel's in-panel updater: proves this installer run
# completed (the panel process itself may have been restarted mid-run by
# the service restart above, so it cannot always record success itself).
touch "$PANEL_DIR/data/.installer-completed" 2>/dev/null || true

# --- 7. Summary -------------------------------------------------------------------
progress "Finishing"
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
SERVER_IP="${SERVER_IP:-<server-ip>}"
cat <<EOF

======================================================================
 $PANEL_NAME installed successfully

 Open the panel : http://$SERVER_IP:$PANEL_PORT
 Login          : admin / admin   (change the password when prompted!)

 Useful commands:
   sudo systemctl status $SERVICE_NAME
   sudo systemctl restart $SERVICE_NAME
   sudo journalctl -u $SERVICE_NAME -f
   sudo ufw status

 After a PC restart everything (panel, Docker, libvirt) starts
 automatically. Firewall container-port rules also re-sync on boot.
======================================================================
EOF

printf '\nTotal install time: %s\n' "$(fmt_duration $(( SECONDS - START_TS )))"
