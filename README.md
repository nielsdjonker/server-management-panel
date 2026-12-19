# Server Management Pannel V0.0.1 (SMP)

A self-hosted web panel for managing a home/office Linux server (Ubuntu Server)
from a browser: websites & game servers, Docker containers, KVM virtual
machines, files, terminal, services, and the host firewall — in one place.

**Default login:** `admin` / `admin` — you will be forced to change it on first
login. Runs at `http://<server-ip>:8443`. Everything (panel, Docker, libvirt)
is enabled as systemd services, so it all comes back on its own after a reboot.

---

## Install (one command)

On a clean Ubuntu Server:

```bash
chmod +x install.sh
sudo ./install.sh            # add --port 9000 for a custom port
```

The installer (`install.sh`) **auto-detects the panel folder** —
put it anywhere inside (or just above) your panel folder, whatever that
folder is named, and run it from any directory. Override explicitly with
`--panel-dir /path/to/panel`; test detection with `--detect-only`.
(`install.sh` in the panel root is a symlink to it.) The installer sets up
everything: apt packages (Docker + Compose v2, `qemu-system-x86`, `qemu-utils`,
libvirt/virt-install, UFW, Avahi, Python venv), a Python virtualenv, user
groups (`docker`, `libvirt`, `kvm`), restricted sudo rules for exactly the
commands the panel runs, firewall sync for existing containers, and the
`server-panel` systemd service. It is **idempotent** — re-running it is the
supported update path (see *Updating* below).

## Updating an existing install

```bash
sudo ./install.sh --update   # git checkouts: pull latest code first
sudo ./install.sh            # manual copies: refresh deps/service, restart
sudo ./install.sh --skip-apt # code-only change, fastest
```

The installer never touches `data/` (your admin login, secret key, deployed
apps, uploads). When copying a new release over an old folder manually,
preserve `data/` (and `.venv`).

---

### Install from the private git repo (recommended for new servers)

```bash
git clone git@github.com:<your-user>/server-management-panel.git ~/server-panel
cd ~/server-panel
sudo ./install.sh
```

Updates on an installed server:

```bash
cd ~/server-panel && git pull && sudo ./install.sh --skip-apt   # or: sudo ./install.sh --update
```

`data/` (login secret, deployed apps, uploads) and `.venv/` are never
committed — a fresh clone starts with a clean `admin`/`admin` login.

---
## Features

### Dashboard
Live CPU / memory / disk / uptime / load, host details, top processes.
Auto-refreshes. Your browser remembers which page (and Files folder) you were
on, so a refresh or reopen returns you to the same place.

### Apps & Game Servers (containerized, Docker Compose)
One-click templates — each app gets its own folder under
`data/apps/<name>/` with an editable `docker-compose.yml`:

- **Websites:** Static HTML (Nginx), Python (Flask), Node.js (Express), File Server (Samba/SMB)
- **Game servers:** Minecraft (Paper), Valheim, Factorio, Counter-Strike 2,
  generic SteamCMD
- **Import compose:** paste a `docker-compose.yml`, upload a `.yml` from your
  device, or load one from a path on the server — validated, optionally
  auto-started. Published host port is detected automatically.

Manage: start/stop/restart, logs, edit compose (Save & restart), edit app
files in-place or via **Open in Files**, delete (containers + app folder).

> Connecting to a game server: use `<server-LAN-IP>:<host port from the app>`
> (e.g. Minecraft preset uses host `25566` → container `25565`). The internal
> container port is not the one you type.

### Docker
Containers: start/stop/restart/remove, logs, inspect — plus an **Edit**
button per container:
- *Plain containers* (e.g. `docker run`): edit image/ports/env/volumes/cmd/
  restart policy and **recreate** (bind mounts & named volumes keep data;
  network/privileges/devices preserved; env values may contain commas)
- *Compose containers*: edit the actual compose file, save & restart
- Mounts list with **Open in Files** — bind-mounted folders (e.g. Homey's
  data) are browsable/editable in the Files tab
- Images: pull/remove; **Run container** with presets (nginx/hello-world/ubuntu)
  and clear errors (bad image, port in use, name taken)
- Prune unused Docker data

### Virtual Machines (KVM/libvirt)
- Create from **ISO** (blank disk, CD-first boot) or **import an existing
  disk image**: `.qcow2`/`.img`/`.raw` are staged into the libvirt pool,
  `.vdi`/`.vmdk`/`.vhd(x)` are converted to qcow2 via `qemu-img`. Optional
  grow-only resize at import. Your original file is never modified.
  VM names: letters/numbers/`-_.` only (no spaces).
- **Edit** button: rename (shut off), memory/vCPUs (live + next boot),
  autostart, disk grow (grow the partition in the guest afterwards),
  ISO attach/eject (auto-staged so the hypervisor can read it), boot order,
  **boot type** (BIOS/SeaBIOS ⇄ UEFI/OVMF — shut the VM down first; switches
  i440fx ⇄ q35 + firmware and reassigns PCI slots, but does not convert the
  guest disk between MBR and GPT), and **network dropdown** (below)
- **Create** also has a **Boot type** dropdown: pick **UEFI** for GPT/EFI
  appliance images (e.g. Home Assistant OS) — under BIOS they hang at
  “Booting from Hard Disk…”. Default BIOS suits most ISO installs.
- **Network types:** NAT virtual networks, isolated networks, existing
  bridges, **macvtap on a physical NIC** (VM gets a real LAN IP from your
  router — pingable/SSH-able directly from your laptop), or none.
  Bridged/macvtap VMs bypass the host firewall by design.
- **Delete:** stops the VM, removes the definition, and cleans up its pool
  disk files. Original ISO/image files in your home folder and shared staged
  ISOs are kept.
- **Console:** in-browser VNC (noVNC is vendored locally — no CDN needed on
  the viewing device). VM must be running with VNC graphics.
- Networks/storage-pool overview; OS-variant picker (osinfo-db)

### Proxy (Caddy reverse proxy, or Traefik)

> **Traefik alternative (v0.1.7+):** on the Proxy page you can switch the backend to
> **Traefik** (`data/apps/traefik-proxy/`, template “Traefik Proxy” in Apps). The same
> proxy hosts are generated into Traefik’s file-provider config
> (`traefik.yml` + `dynamic/dynamic.yml`, hot-reloaded by file watch). Set your ACME
> email, an optional Cloudflare API token (Zone:DNS:Edit for your zone only; stored in
> `data/proxy_settings.json`, mode 600, never shown again) and an optional wildcard
> domain to get Let's Encrypt DNS-01 certificates incl. `*.yourdomain.com` — no port 80
> reachability needed. Traefik also watches Docker labels (`traefik.enable=true`, …)
> for auto-discovery. Trade-offs vs Caddy: Traefik has **no internal CA**, so `internal`
> hosts fall back to Let's Encrypt auto HTTPS (keep Caddy for LAN/IP names), and it
> needs the Docker socket mounted. **Only one proxy may own 80/443** — stop
> `caddy-proxy` before starting `traefik-proxy` and vice versa. Switching the backend
> back to Caddy on the Proxy page is the rollback; your `proxy_hosts.json` is shared.

### Rolling back an update

Code: `git -C server-panel tag -l` (e.g. `pre-traefik-v0.1.6-backup`, `v0.1.6`), then
`git checkout <tag> -- .` is **not** used — instead reset the checkout:
`cd server-panel && git fetch --tags && git checkout <tag>` (or `git pull` to go
forward again), then `sudo ./install.sh --skip-apt` to restart the service.
Data (`data/`, incl. `proxy_hosts.json`, `admin.json`, app folders) is never touched
by git — for a full data rollback keep tarball backups of `server-panel/` **and** the
Caddy certs under `data/apps/caddy-proxy/{data,config}` (root-owned; use
`docker cp caddy-proxy-app-1:/data …` if plain `tar` gets permission-denied), then
extract over the folder and `sudo ./install.sh --skip-apt`.

### Proxy (Caddy reverse proxy)
- **Proxy page:** map domains/IPs → backends (`host:port`) on ports 80/443 —
  a VM's LAN IP (e.g. Home Assistant), `127.0.0.1:<published port>` for
  containers/host services, or the panel itself (`127.0.0.1:8443`). CRUD with
  enable/disable; duplicates are rejected. Every change regenerates the
  Caddyfile, validates it with Caddy, and applies it live via Caddy's
  loopback-only admin API (`127.0.0.1:2019`) — no restart.
- **TLS modes:** Automatic HTTPS (Let's Encrypt; domain DNS must point at
  this host), Internal HTTPS (Caddy's local CA for LAN names/bare IPs —
  devices must trust that CA), or Plain HTTP.
- **Provisioning:** `install.sh` installs the native `caddy` systemd service
  when the distro has the package. The panel also supports Caddy running as
  the bundled `caddy-proxy` Docker app (host networking — binds host 80/443
  exactly like the native service), which is how the reference host runs it
  (it replaced a previous Nginx Proxy Manager app, whose data dir is kept
  untouched so it can be restarted to roll back — just stop one before
  starting the other, they share 80/443).
- The panel manages hosts/config only — DNS records themselves are yours
  (router, registrar, or split-DNS for LAN names).

### Files
Browse/upload/download/edit/rename/delete within configured roots
(default `/home,/srv,/var/www,/mnt`, `/tmp`, your home, and container
bind-mount sources). Includes **chunked big-file uploads** with a progress
popup (drag & drop supported), **zip/unzip**, and folders with apostrophes
work correctly.

### Terminal
Interactive web shell (PTY over WebSocket, xterm.js) as the panel user, plus
“open in new tab”.

### Services
View systemd services; start/stop/restart (via restricted sudo rules).

### Firewall (UFW)
Enable/disable the host firewall, see all rules (parsed live), add rules
(action/direction/port/protocol/source/comment), delete rules by number, and
quick **open/close port** controls. Container ports are opened automatically
when containers/apps start and re-synced on panel boot. Enabling auto-allows
SSH + the panel port first, so you can't lock yourself out from the UI.

---

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `PANEL_HOST` / `PANEL_PORT` | `0.0.0.0` / `8443` | Listen address |
| `PANEL_DATA_DIR` | `<panel>/data` | Admin config, secret key, apps, uploads |
| `PANEL_APPS_DIR` | `<data>/apps` | Managed compose projects |
| `PANEL_FILE_ROOTS` | `/home,/srv,/var/www,/mnt` | Files-tab roots (comma-separated) |
| `OPENCODE_SERVE_PORT` | — | Removed feature; ignored if set |

Key commands:
```bash
sudo systemctl status server-panel
sudo systemctl restart server-panel
sudo journalctl -u server-panel -f
sudo ufw status
```

---

## Security notes

- **Change the default password immediately.** Treat panel access as root
  access: anyone logged in can edit files, run a terminal, and control
  VMs/containers.
- Keep the panel on your LAN or behind a VPN. Don't expose `8443` directly
  to the internet; put it behind your existing reverse proxy (e.g. Nginx
  Proxy Manager on another host) with HTTPS if you need remote access.
  (SMPV2 has a built-in Caddy reverse proxy — see Proxy above. Use it, or
  your external NPM, but not both on 80/443 at once.)
- Sudo is restricted to the exact commands the panel runs
  (`/etc/sudoers.d/server-panel`, validated with `visudo`). Keep it narrow.
- Bridged/macvtap VMs sit directly on your LAN and bypass UFW — only bridge
  VMs you trust. Note the host itself may not reach its own macvtap guests
  (known same-NIC limitation); other LAN devices can, normally.
- Back up `data/` regularly — it holds your login, apps, and uploads.
  VM/app data backups are not built in yet.

## Troubleshooting

- **“No bootable device” in a VM:** the disk is blank (install never
  finished) or boot order is wrong. Edit → Boot order = CD-ROM first with an
  ISO attached to (re)install; after installation completes, switch to
  Hard-disk first. Verify with the console screenshot/logs.
- **VM stuck at “Booting from Hard Disk…” (SeaBIOS):** firmware mismatch —
  the image is UEFI/GPT (e.g. Home Assistant OS) but the VM is BIOS.
  Shut the VM down, then Edit → Boot type = **UEFI**, and start again.
  (Legacy MBR images conversely need BIOS. The toggle does not convert
  the guest disk, so the OS must have been installed in the chosen mode.)
- **Can't ping/sreach a VM from your laptop, but the VM can ping out:**
  it's on NAT (`192.168.122.x`, no inbound route). Switch Edit → Network to
  **Macvtap — `<your NIC>`** (shut the VM down first), start it, and use the
  `192.168.2.x` address your routerassigns (DHCP list / reserve by guest MAC).
- **Container creation fails:** error now says why (image pull, port in use,
  name taken). Check the Docker tab fields; ports are `host:container`, one
  per line.
- **VM console won't connect:** VM must be running with VNC graphics; status
  line in the console header shows library/connection state. Hard-refresh
  (Ctrl+F5) after panel updates.
- **Files folder missing:** it's outside the configured roots — bind-mount
  sources of running containers are auto-included.
- **Stats/pages stale after an update:** hard-refresh once (assets are
  version-bumped, e.g. `?v=21`).

## Project layout

```
server-panel/
  install.sh          # one-command installer (auto-detects panel root)
  README.md           # this file (V2)
  requirements.txt    # Python deps (FastAPI, Uvicorn, PyYAML, websockets)
  run.sh              # manual start without systemd
  backend/app/        # FastAPI backend (routers + services)
  frontend/           # static UI (+ vendored noVNC under vendor/)
  data/               # runtime data (created on first run; back this up!)
```
