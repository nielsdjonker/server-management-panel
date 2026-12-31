# Server Management Panel v1.4 (SMP)

![release](https://img.shields.io/github/v/release/nielsdjonker/server-management-panel) ![license](https://img.shields.io/github/license/nielsdjonker/server-management-panel)

A self-hosted web panel for managing a home/office Linux server (Ubuntu Server)
from a browser: websites & game servers, Docker containers, KVM virtual
machines, files, terminal, services, and the host firewall — in one place.
The layout follows TrueNAS: a full-width dark top toolbar (brand, page
title, host status), a collapsible dark left menu (hamburger button in
the toolbar toggles icons-only mode on desktop), flat slate cards/tables
and the TrueNAS blue accent, Inter typeface.

**Default login:** `admin` / `admin` — you will be forced to change it on first
login. Runs at `http://<server-ip>:8443` (changeable later on the Settings
page). Everything (panel, Docker, libvirt) is enabled as systemd services,
so it all comes back on its own after a reboot. Works on desktop and phone
(responsive TrueNAS-style layout).

---

## Install (one command)

On a clean **Ubuntu Server** or **Fedora Server**:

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

## Versions & releases

Releases are tagged in git and published as GitHub Releases:
<https://github.com/nielsdjonker/server-management-panel/releases>.
Versioning is semantic from **v1.0** onwards (the `v0.1.x` tags are
the pre-1.0 development history). To update an existing install:
`cd ~/server-panel && git pull && sudo ./install.sh --skip-apt`
(or `sudo ./install.sh --update`). To roll back, check out an older tag —
see *Rolling back an update* under Proxy.

### Install from GitHub (recommended for new servers)

```bash
git clone https://github.com/nielsdjonker/server-management-panel.git ~/.server-panel
cd ~/.server-panel
sudo ./install.sh
```

The panel installs into the **hidden folder `~/.server-panel`** so its
files aren't sitting next to everyday data (cloning to a visible folder
and running the installer moves it there for you and leaves only a
`README.md` stub behind). On a **fresh** install the installer asks
(multiple choice, or `--with-proxy` / `--without-proxy`) whether to also
install the Traefik proxy-manager app; base installs ship **without**
it. Updates skip that question, and Traefik can be enabled at any time
later from the panel's Settings page.

Releases are tagged on GitHub (`v1.1`, …) — see *Versions & releases* below.

**Fedora / RHEL-family notes:** the installer auto-detects the distro
from `/etc/os-release`. On Fedora it uses `dnf` (packages as mapped in
`install.sh`), installs Docker CE via Docker's official script (Fedora
ships Podman by default — the panel needs Docker + Compose), detects
UEFI firmware under `/usr/share/OVMF/OVMF_CODE.fd` (edk2-ovmf), and
replaces `firewalld` with **UFW**, which is what the panel's firewall
screen manages. SELinux stays enforcing by default; if a container
fails with permission errors on its bind-mounted data, relabel that
volume with `:z` in its compose file (or set SELinux permissive) —
home-directory mounts are the usual trigger.

Updates on an installed server:

```bash
cd ~/server-panel && git pull && sudo ./install.sh --skip-apt   # or: sudo ./install.sh --update
```

`data/` (login secret, deployed apps, uploads) and `.venv/` are never
committed — a fresh clone starts with a clean `admin`/`admin` login.

---
## Features

### Dashboard
Live CPU / memory / disk / uptime / load, host details, top processes, a
**24-hour history chart** (CPU/memory/disk sampled every minute), and
**Root Access**: enter your sudo password to elevate the panel session
for 15 minutes (root terminal + full-filesystem browsing in Files;
auto-expires, in-memory only). Auto-refreshes on every page (host status
pill in the top bar included). Your browser remembers which page (and
Files folder) you were on, so a refresh or reopen returns you to the
same place.

### Apps (containerized websites & game servers + Docker containers)
The **Apps** page merges the old Apps & Game Servers and Docker pages:
template apps and plain Docker containers merged into **one tile list**
(containers owned by a template app are not duplicated; the backend
now reports each app's container names for this) with a
Websites/Game servers/Docker containers filter, then the Docker
images table. `install.sh`/old `docker` bookmarks
redirect to Apps automatically. Compose import lives in the
**New app** popup (Type → *compose.yml*: paste, upload, or
load from a server path), and an app's classification
(Website/Game server/Docker container) can be reassigned any time in
its **Manage** popup (Type → Save type; metadata only).
One-click templates — each app gets its own folder under
`data/apps/<name>/` with an editable `docker-compose.yml`:

- **Websites:** Static HTML (Nginx), Python (Flask), Node.js (Express),
  WordPress (+MariaDB), Nextcloud (+MariaDB), Jellyfin, Vaultwarden,
  Uptime Kuma, File Browser, Gitea, Mealie (recipes), Syncthing
- **Game servers:** Valheim,
  Factorio, Counter-Strike 2, Satisfactory, Rust, Terraria,
  Crafty Controller (Minecraft server manager panel)
  generic SteamCMD
- **Docker / infrastructure:** Traefik Proxy, Samba file server,
  AdGuard Home (DNS), Watchtower (auto-updates), WG-Easy (WireGuard VPN),
  Cloudflare Tunnel (publish services via tunnel token, no open ports)
- **Import compose:** paste a `docker-compose.yml`, upload a `.yml` from your
  device, or load one from a path on the server — validated, optionally
  auto-started. Published host port is detected automatically.

Tiles show **Start · Restart · Stop · Manage**; **Rebuild & restart** lives
inside **Manage** (next to **Logs** and **Terminal**). Website tiles also
have an **Open site ↗** link: it opens the app's proxy host domain when an
enabled proxy host targets the app's published port, otherwise
`http://<server-IPv4>:<published-port>/` (never the hostname you happen to
be viewing the panel on).

Manage: start/stop/restart, logs, **container terminal** (interactive
`docker exec` shell in a modal), edit compose (Save & restart), edit app
files in-place or via **Open in Files**, delete (containers + app folder).
The Manage popup also edits the tile's **display name**, **description**
and **type** (Website/Game server/Docker container).

> Connecting to a game server: use `<server-LAN-IP>:<host port from the app>`
> (e.g. Minecraft preset uses host `25566` → container `25565`). The internal
> container port is not the one you type.

### Docker (now on the Apps page)
Plain Docker containers — including anything you start yourself with
`docker compose up -d` in your own folder — show up as tiles (image,
status, ports, short ID) with **Start · Restart · Stop · Manage**. The
Manage popup has **Logs**, **Terminal**, **Rebuild & restart**, **Template**,
**Edit** and **Remove**. For Compose-managed containers, **Rebuild &
restart** runs `docker compose -p <project> -f <files> up -d --build` via
their own project, and **Edit** shows their compose file (Save compose /
Save & restart). Plain `docker run` containers are rebuilt by pulling the
latest image and recreating with the same config. Container terminal
(xterm.js over WebSocket, `docker exec` under a PTY) is also available from
the container Logs popup and from an app's Manage → **Terminal** (multi-
container apps let you pick the container):
- *Plain containers* (e.g. `docker run`): edit image/ports/env/volumes/cmd/
  restart policy and **recreate** (bind mounts & named volumes keep data;
  network/privileges/devices preserved; env values may contain commas)
- *Compose containers*: edit the actual compose file, save & restart
- Mounts list with **Open in Files** — bind-mounted folders (e.g. Homey's
  data) are browsable/editable in the Files tab
- Images: pull/remove, prune unused; clear errors on failures
  (bad image, port in use, name taken)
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
- **Templates & clones:** shut a VM down → **Template** on its tile saves a
  full-copy disk template; *Use template* in Create VM clones it (template
  untouched). Containers/apps can likewise be saved as reusable templates.
- **Tiles:** VMs are shown as cards like apps/containers (state badge,
  vCPUs/memory/autostart, all actions on the tile).
- **Console:** in-browser VNC (noVNC is vendored locally — no CDN needed on
  the viewing device). VM must be running with VNC graphics.
- Networks/storage-pool overview; OS-variant picker (osinfo-db)

### Backups
Settings → **Backups**: one-click backups of apps (compose + files),
shut-off VMs (domain XML + disks) and panel config into
`data/backups/<timestamp>-<label>/`, with restore (a pre-restore safety
backup is created automatically) and delete. Running VMs are skipped
with a warning — shut them off to include their disks. Backups contain
secrets (proxy/WG credentials) — keep the folder private.

### Password recovery
Forgot the panel password? Use **“Forgot password?”** on the login
screen: if the username exists, a one-time temporary password is
generated, stored hashed, and **printed once to the service log**.
On the server run:

```bash
sudo journalctl -u server-panel | grep "Temporary password"
```

Sign in with it (you are forced to change it immediately). Requests
are throttled to once per minute per username. No-log-access fallback:
stop the service, move `data/admin.json` aside, start the service —
a fresh `admin`/`admin` login is created (change it at once), at the
cost of invalidating existing sessions/pairing tokens.

Your username can be changed in Settings → Account (current password
required); the temporary-password flow is the recovery path if that
password is also forgotten.

### Settings page (one-time setup)

Everything you set once and then forget lives on the **Settings** page:

- **Panel port** — change the port the panel itself listens on (see
  *Changing the panel port* below).
- **Updates** — *Check for updates* compares this install against the
  latest GitHub release and `origin/main`; **Update now** applies it
  (git pull --ff-only + pip install + panel restart). The
  **auto-update toggle** runs the same check daily in the background
  and installs automatically when the working tree is clean.
- **Traefik / HTTPS certificates** — ACME (Let's Encrypt) email, optional
  Cloudflare API token, optional wildcard domain. Email and token use
  "remember-if-unchanged": the fields are shown blank (the saved value is
  only hinted, e.g. `n***@pm.me` / `…73df`); leave them blank to keep the
  saved value, type a new one to replace it.

Systemd **services** management also lives at the bottom of this page.
Day-to-day operations stay on their own pages (Proxy *hosts* on the Proxy
page, containers on Apps, …).

#### Changing the panel port

Settings → *Panel port* → enter a free port (1024–65535; 80/443 and other
proxy/system ports are rejected, as are ports already in use) → **Apply &
restart panel**. The panel writes a systemd drop-in
(`/etc/systemd/system/server-panel.service.d/port.conf`) overriding the
unit's `Environment=PANEL_PORT` and `ExecStart --port`, opens the new
port in UFW (`allow <port>/tcp`), reloads systemd, and restarts itself —
reconnect at `http://<server-ip>:<newport>` a few seconds later. The
chosen port is also remembered in `data/panel_settings.json`, and
`install.sh` re-uses it when run without an explicit `--port`.

Roll back any time by setting the old port again on the Settings page, or
by hand: delete the drop-in file above, then
`sudo systemctl daemon-reload && sudo systemctl restart server-panel`
(the unit then falls back to the port from install time). The old UFW
rule is intentionally left in place.

### Proxy (Traefik reverse proxy)

The panel's reverse proxy is **Traefik**, running as the *Traefik Proxy*
Docker app (Apps page template; host networking, so it binds host ports
80/443 exactly like a native service and can reach LAN targets such as
VMs). Only one proxy can own 80/443 — stop anything else on those ports
(e.g. an old Nginx Proxy Manager) before starting Traefik.

**One-time setup (Settings page):**

1. Create the app: Apps → *Traefik Proxy* template (any app name works;
   the panel finds it by its compose file), then Start it.
2. On **Settings (⚙)**: enter the **ACME email** — an address you read.
   Traefik auto-creates the Let's Encrypt account with it (the account
   key lives in the app's `letsencrypt/acme.json`, mode 600); no separate
   Let's Encrypt signup exists or is needed. Expiry/recovery notices go
   to this address.
3. Optionally add a **Cloudflare API token** (Zone → DNS → Edit for your
   zone only; stored in `data/proxy_settings.json`, mode 600, never shown
   again) and/or a **wildcard domain** (`voidserver.nl` → one
   `*.voidserver.nl` certificate for every subdomain).
4. Restart the Traefik app once after changing email/token/wildcard
   (the *static* config only loads at startup). Host changes on the Proxy
   page apply live afterwards, no restart needed.

**How certificates work:** with email + Cloudflare token set, Traefik
uses the **DNS-01 challenge**: it creates the `_acme-challenge` TXT
record via the Cloudflare API, Let's Encrypt validates it, and the cert
(incl. wildcards) is issued and renewed automatically (~60–90 day
lifetime, renewal ~30 days before expiry). This works even when the name
only resolves on your LAN (private A record) and nothing needs to be
reachable from the internet. Without token+email, Traefik falls back to
the HTTP challenge, which requires the domain to be publicly reachable
on port 80 with a valid public A/AAAA record.

**How proxying works (Proxy page):**

- Map domains/IPs → backends (`host:port`): a VM's LAN IP (e.g. Home
  Assistant), `127.0.0.1:<published port>` for containers/host services,
  or the panel itself. CRUD with enable/disable; duplicates rejected.
- Every save regenerates Traefik's **dynamic config**
  (`dynamic/dynamic.yml` in the app folder: one router/service per host,
  `Host(...)` rules, `websecure`+TLS or plain `web`). Traefik's file
  provider watches the folder and reloads live — no restart, no proxy
  downtime. (Static config — entrypoints, certificate resolvers,
  providers — is `traefik.yml`, generated from the Settings page values.)
- **TLS modes per host:** *Automatic HTTPS* (Let's Encrypt via the
  resolver above) or *Plain HTTP*. The former Caddy-only "internal CA"
  mode is gone; legacy hosts saved with it fall back to Automatic HTTPS
  with a warning in the panel response.
- **HTTPS backends (e.g. Crafty Controller):** tick *“Backend itself is
  HTTPS”* on the proxy host — Traefik then forwards `https://` to the
  target and skips verifying its (typically self-signed) certificate,
  while still presenting your valid Let's Encrypt cert to clients.
  Without this, an HTTPS-only backend behind a plain-HTTP router
  404s/502s (the entrypoint redirects to HTTPS, where no router matches).
- **Docker-label discovery:** Traefik also watches Docker
  (`providers.docker`, `exposedByDefault=false`). Containers labelled
  `traefik.enable=true` plus `Host(...)`/entrypoint/port labels are
  routed automatically — no Proxy-page entry needed.
- **Strip X-Forwarded-For** per host (middleware that empties the
  header) for backends that reject forwarded headers before onboarding
  (e.g. the HAOS landing page); for a finished HA Core prefer adding the
  proxy to HA's `trusted_proxies` instead.
- The panel manages hosts/config only — DNS records themselves are yours
  (router, registrar/Cloudflare, or split-DNS for LAN names).

### Rolling back an update

Code: `git -C server-panel tag -l` (e.g. `pre-settings-v0.1.10-backup`,
`pre-traefik-v0.1.6-backup`, `v0.1.6`), then reset the checkout:
`cd server-panel && git fetch --tags && git checkout <tag>` (or `git pull`
to go forward again), then `sudo ./install.sh --skip-apt` to restart the
service. If you roll back past the Traefik change, the old Caddy proxy
app/configs are restored from your tarball backups (see below) — extract
them over `data/apps/` and start the `caddy-proxy` app again.

Data (`data/`, incl. `proxy_hosts.json`, `proxy_settings.json`,
`panel_settings.json`, `admin.json`, app folders) is never touched by
git — for a full data rollback keep tarball backups of `server-panel/`
in `~/backups/` (root-owned container cert dirs: use
`docker cp <container>:/data …` if plain `tar` gets permission-denied),
then extract over the folder and `sudo ./install.sh --skip-apt`.

### Schedules
Scheduled restarts on a server-side scheduler (survives reboots): host
reboot, containers, apps or VMs, by weekday + time, enable/disable and
**Run now**, with the last-run result shown.

### Servers (multi-server)
Register other servers running this panel and manage them from one
window: a server can become a **master** (Settings on that box: generate
a pairing token), register workers by URL + token, then switch servers
from the top-bar selector — the master proxies API calls to the worker
(workers also remain fully usable standalone). Terminal and VM console
are not proxied; open that server's own panel for those.

### Customs folders as app presets
Folders in `~/custom-docker-images/<name>/` (Dockerfile and/or
compose) appear as presets under the **Customs tab in the New app
popup** (same preset-card style as Website/Game/Docker). Creating
from one copies the folder into `data/apps/<name>/` as a managed app
(port/container-name/volume adapted) — manage it thereafter like any
other app tile (Manage popup: edit compose/files/entrypoint, Logs,
Terminal, **Rebuild & restart**, delete). There is no separate Customs
page or section anymore.

### VPN (WG-Easy)
Optional WireGuard VPN, integrated into this panel: the **VPN page**
manages WG-Easy clients **natively in the panel's own interface**
(list/create/enable/disable/delete clients, download `.conf`, show QR
codes) by talking to WG-Easy's local API with Basic Auth — save the
WG-Easy admin credentials once on that page (stored mode-600 in
`data/wg_credentials.json`; API access requires WG-Easy 2FA disabled).
The first-run setup wizard is also completed natively in this panel
(no embedded WG-Easy page anywhere — that avoids mixed-content/black
frames when the panel itself is served over HTTPS through a reverse
proxy on another machine), and an *Open WG-Easy panel* button remains
in the page header as a fallback.
Clients connect on **UDP 51820**; the web UI is on the app's port
(51821 by default) — forward UDP 51820 on your router for outside
access. Fresh installs can also opt in during installation
(`--with-wg`); updates skip that choice and never remove an existing
WG-Easy app.

### Files
Browse/upload/download/edit/rename/delete within configured roots
(default `/home,/srv,/var/www,/mnt`, `/tmp`, your home, and container
bind-mount sources). Includes **chunked big-file uploads** with a progress
popup (drag & drop supported), **zip/unzip**, and folders with apostrophes
work correctly.

### Terminal
Interactive web shell (PTY over WebSocket, xterm.js) as the panel user,
plus “open in new tab”. With Root Access elevated (Dashboard), a
separate **root terminal** opens a genuine root shell.

**Container terminal:** in an app's Manage popup or a plain container's
Manage popup, click **Terminal** (right next to **Logs**) to open an
interactive shell inside that container (`docker exec`, bash when present
else sh). It runs in a modal with its own Reconnect button; closing the
modal ends the session. Stopped containers show “Container is not running” —
start it first.

### Services (on the Settings page, bottom)
View systemd services; start/stop/restart (via restricted sudo rules).
Moved into the Settings page in v0.1.12 (old `services` bookmarks/state
redirect there automatically).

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
- Keep the panel on your LAN or behind a VPN. Don't expose the panel
  port directly to the internet; put it behind this panel's own Traefik
  proxy (Proxy + Settings pages) with HTTPS if you need remote access.
  Only one proxy may own 80/443 at a time.
- Sudo is restricted to the exact commands the panel runs
  (`/etc/sudoers.d/server-panel`, validated with `visudo`). Keep it narrow.
- Bridged/macvtap VMs sit directly on your LAN and bypass UFW — only bridge
  VMs you trust. Note the host itself may not reach its own macvtap guests
  (known same-NIC limitation); other LAN devices can, normally.
- Back up `data/` regularly — it holds your login, apps, uploads and
  proxy settings/tokens. VM/app data backups are not built in yet
  (Traefik certs in the traefik app's `letsencrypt/acme.json` are
  re-issued automatically, but back them up to avoid rate limits).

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
- **Container creation fails:** the error says why (image pull, port in
  use, name taken). Check name/port/image in the New app popup (or the
  compose file when importing).
- **VM console won't connect:** VM must be running with VNC graphics; status
  line in the console header shows library/connection state. Hard-refresh
  (Ctrl+F5) after panel updates.
- **Proxy returns 404:** the host is not in Traefik's dynamic config —
  check the domain matches exactly, the host is enabled, and the
  `traefik` app is running (Proxy page status line). Certificate problems
  show in the app's logs (Apps → traefik → Logs): common causes are a
  missing ACME email/token (Settings page) or `acme.json` not being
  mode 600.
- **Panel unreachable after changing its port:** reconnect at
  `http://<server-ip>:<newport>`; if the new port is wrong/unreachable,
  roll back by deleting
  `/etc/systemd/system/server-panel.service.d/port.conf` and running
  `sudo systemctl daemon-reload && sudo systemctl restart server-panel`
  from a shell on the server.
- **Files folder missing:** it's outside the configured roots — bind-mount
  sources of running containers are auto-included.
- **Stats/pages stale after an update:** hard-refresh once (assets are
  version-bumped on every release).

## Project layout

```
server-panel/
  install.sh          # one-command installer (auto-detects panel root)
  README.md           # this file
  requirements.txt    # Python deps (FastAPI, Uvicorn, PyYAML, websockets)
  run.sh              # manual start without systemd
  backend/app/        # FastAPI backend (routers + services)
  frontend/           # static UI (+ vendored noVNC under vendor/)
  data/               # runtime data (created on first run; back this up!)
```
