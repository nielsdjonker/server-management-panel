/* VoidServer Panel - frontend app */
const state = {
  token: localStorage.getItem('panel_token') || null,
  remoteId: localStorage.getItem('panel_remote_id') || null,
  serversCache: [],
  _metricsAt: 0,
  user: null,
  page: 'dashboard',
  statsTimer: null,
  apps: [],
  appsFilter: 'all',
  containers: [],
  images: [],
  vms: [],
  services: [],
  currentPath: null,
};

// ---------- Remember where the user was (survives refresh) ----------
const UI_STATE_KEY = 'panel.ui.v1';
const VALID_PAGES = ['dashboard','apps','proxy','vpn','vms','files','schedules','firewall','servers','terminal','settings'];
function loadUiState() {
  try { return JSON.parse(localStorage.getItem(UI_STATE_KEY) || '{}') || {}; } catch { return {}; }
}
function saveUiState(patch) {
  try {
    const cur = loadUiState();
    const next = Object.assign({}, cur, patch || {});
    if (!patch || !('page' in (patch||{}))) next.page = state.page;
    if (!patch || !('filesPath' in (patch||{}))) next.filesPath = currentPath || state.currentPath || next.filesPath;
    if (!patch || !('appsFilter' in (patch||{}))) next.appsFilter = state.appsFilter;
    next.scrollY = window.scrollY || 0;
    if (patch && patch.scrollY !== undefined) next.scrollY = patch.scrollY;
    localStorage.setItem(UI_STATE_KEY, JSON.stringify(next));
  } catch {}
}
let _scrollSaveTimer = null;

// ---------- Utilities ----------
function $(id) { return document.getElementById(id); }
function esc(s) {
  if (s === null || s === undefined) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
function fmtBytes(bytes) {
  if (bytes === null || bytes === undefined || isNaN(bytes)) return '-';
  const units = ['B','KB','MB','GB','TB','PB'];
  let i = 0, n = Number(bytes);
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  const decimals = n >= 100 || i === 0 ? 0 : n >= 10 ? 1 : 2;
  return n.toFixed(decimals) + ' ' + units[i];
}
function fmtUptime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d}d ${h}h ${m}m`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}
function fmtDate(ts) {
  if (!ts) return '-';
  const d = new Date(ts * 1000);
  if (isNaN(d.getTime())) return '-';
  return d.toLocaleString();
}
function shortId(id) { return (id || '').replace('sha256:', '').slice(0, 12); }
function toast(msg, type = 'info', ms = 3500) {
  const c = $('toast-container');
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  c.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity 200ms'; setTimeout(() => el.remove(), 220); }, ms);
}

function remotePath(path) {
  if (state.remoteId && path.startsWith('/api/') && !path.startsWith('/api/remote/')) {
    return `/api/remote/${state.remoteId}${path}`;
  }
  return path;
}

async function apiFetch(path, opts = {}) {
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
  const res = await fetch(path, { ...opts, headers });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const detail = (data && data.detail) ? data.detail : (typeof data === 'string' ? data : res.statusText);
    if (res.status === 401 && !state.remoteId) {
      handleLogout(true);
    }
    throw new Error(detail || 'Request failed');
  }
  return data;
}

async function api(path, opts = {}) {
  return apiFetch(remotePath(path), opts);
}

async function apiLocal(path, opts = {}) {
  return apiFetch(path, opts);
}

async function apiForm(path, formData) {
  const headers = {};
  if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
  const res = await fetch(remotePath(path), { method: 'POST', headers, body: formData });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || 'Request failed');
  return data;
}

// ---------- Auth ----------
async function handleLogin(e) {
  e.preventDefault();
  const username = $('login-username').value.trim();
  const password = $('login-password').value;
  const err = $('login-error');
  const btn = $('login-btn');
  err.style.display = 'none';
  btn.disabled = true;
  btn.textContent = 'Signing in...';
  try {
    const data = await api('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password })
    });
    state.token = data.token;
    localStorage.setItem('panel_token', data.token);
    state.user = { username: data.username, needs_password_change: data.needs_password_change };
    showShell();
    if (data.needs_password_change) {
      openChangePasswordModal(true);
    }
  } catch (e) {
    err.textContent = e.message;
    err.style.display = 'block';
  } finally {
    btn.disabled = false;
    btn.textContent = 'Sign in';
  }
}

function handleLogout(silent) {
  state.token = null;
  state.user = null;
  localStorage.removeItem('panel_token');
  if (state.statsTimer) { clearInterval(state.statsTimer); state.statsTimer = null; }
  $('shell').style.display = 'none';
  $('login-screen').style.display = 'flex';
  if (!silent) toast('Logged out');
}

async function checkAuth() {
  if (!state.token) {
    $('login-screen').style.display = 'flex';
    return;
  }
  try {
    const me = await api('/api/auth/me');
    state.user = me;
    showShell();
    if (me.needs_password_change) openChangePasswordModal(true);
  } catch {
    handleLogout(true);
  }
}

function showShell() {
  $('login-screen').style.display = 'none';
  $('shell').style.display = 'flex';
  $('user-name').textContent = state.user?.username || 'admin';
  $('user-avatar').textContent = (state.user?.username || 'A').slice(0,1).toUpperCase();
  const saved = loadUiState();
  if (saved.filesPath) { currentPath = saved.filesPath; state.currentPath = saved.filesPath; }
  if (saved.appsFilter) {
    state.appsFilter = saved.appsFilter;
    document.querySelectorAll('[data-app-tab]').forEach(tb => tb.classList.toggle('active', tb.dataset.appTab === saved.appsFilter));
  }
  loadServersState();
  // Page-top descriptions are one-liners (CSS ellipsis) — full text on hover.
  document.querySelectorAll('.page-header-row p, .topbar p').forEach(el => { if (!el.title) el.title = el.textContent.trim(); });
  const targetPage = VALID_PAGES.includes(saved.page) ? saved.page : 'dashboard';
  navigate(targetPage);
  startStatsPolling();
  if (saved.scrollY) {
    setTimeout(() => { try { window.scrollTo(0, parseInt(saved.scrollY,10) || 0); } catch {} }, 350);
  }
}

function openChangePasswordModal(required) {
  showModal('Change password', `
    ${required ? '<div class="notice notice-warn" style="margin-bottom:14px">You are using the default password. Please set a new password before continuing.</div>' : ''}
    <label class="field"><span>Current password</span><input type="password" id="pw-old" autocomplete="current-password" /></label>
    <label class="field"><span>New password</span><input type="password" id="pw-new" autocomplete="new-password" /></label>
    <label class="field"><span>Confirm new password</span><input type="password" id="pw-new2" autocomplete="new-password" /></label>
    <div id="pw-error" class="form-error" style="display:none"></div>
  `, `
    ${required ? '' : '<button class="btn btn-ghost" onclick="hideModal()">Cancel</button>'}
    <button class="btn btn-primary" onclick="submitChangePassword(${required ? 'true' : 'false'})">Update password</button>
  `);
}

async function submitChangePassword(required) {
  const old_password = $('pw-old').value;
  const new_password = $('pw-new').value;
  const new2 = $('pw-new2').value;
  const err = $('pw-error');
  err.style.display = 'none';
  if (new_password !== new2) { err.textContent = 'Passwords do not match.'; err.style.display = 'block'; return; }
  try {
    await api('/api/auth/change-password', { method: 'POST', body: JSON.stringify({ old_password, new_password }) });
    toast('Password updated', 'success');
    state.user.needs_password_change = false;
    hideModal(true);
  } catch (e) {
    err.textContent = e.message;
    err.style.display = 'block';
  }
}

// ---------- Navigation / modal ----------
const pageMeta = {
  dashboard: { title: 'Dashboard', sub: 'Overview of your server' },
  apps: { title: 'Apps', sub: 'Websites, game servers & Docker containers' },
  customs: { title: 'Customs', sub: 'Your Docker Compose projects (~/custom-docker-images)' },
  vms: { title: 'Virtual Machines', sub: 'KVM/libvirt virtual machines' },
  proxy: { title: 'Proxy (domains)', sub: 'Traefik reverse proxy: domains/IPs → backends' },
  files: { title: 'Files', sub: 'Browse and manage server files' },
  vpn: { title: 'VPN (WireGuard)', sub: 'WG-Easy management panel (embedded)' },
  firewall: { title: 'Firewall', sub: 'UFW host firewall rules and ports' },
  schedules: { title: 'Schedules', sub: 'Scheduled restarts (host, containers, apps, VMs)' },
  servers: { title: 'Servers', sub: 'Multi-server: master mode and registered workers' },
  terminal: { title: 'Terminal', sub: 'Interactive server shell' },
  settings: { title: 'Settings', sub: 'Panel port, Traefik HTTPS certificates — set once' },
};

const PAGE_INFO = {
  dashboard: [
    'Live host stats auto-refresh (the topbar status pill updates on every page too).',
    'The 24h history chart is sampled every minute and kept for 25 hours.',
    'Root Access (above) is a sudo-verified elevation for 15 minutes: root terminal + full-filesystem browsing in Files. It auto-expires.',
    'The setup line under Quick actions checks Docker + libvirt availability live.',
    'Your place is remembered: refreshing or reopening returns you to the same page and Files folder.',
  ],
  apps: [
    'One merged tile list: template apps/games and plain Docker containers together — a template app\'s own containers aren\'t shown twice.',
    'Filters: All / Websites / Game servers / Docker containers. Apps reassigned to type “Docker” show under Docker containers.',
    'Manage popup: edit display name, description and type (Website/Game/Docker), compose file and app files.',
    'New app also imports a compose file (Type → compose.yml: paste, upload, or load from a server path).',
    'Game servers: connect to the server LAN IP plus the host port shown on the tile — not the internal container port.',
    'Container ports are opened in UFW automatically when apps/containers start.',
    'Customs tab: your own compose projects from ~/custom-docker-images/ (or browsed folders) run in place — Start/Stop/Restart/Rebuild, Logs, Files, and Edit compose (edit + save, rebuild & restart).',
  ],
  vms: [
    'Network: NAT (private 192.168.122.x, unreachable inbound), Bridge (existing bridge like vmbr0 — VM gets a LAN IP), Macvtap direct LAN IP (free NICs only), Isolated (no LAN), or none.',
    'Boot type: UEFI for GPT/EFI images (e.g. HAOS), BIOS for legacy/MBR installs.',
    'Disk grow: shut the VM down first (offline resize); HAOS expands its data partition automatically on next boot.',
    'Shutdown/Reboot prefer the QEMU guest agent (added automatically if missing); Force off is a hard power cut.',
    'Templates: shut a VM down, then Template on its tile saves a full-copy template to clone from.',
    'Delete removes the VM and its pool disks; your original ISO/image files are kept.',
    'The console needs the VM running with VNC graphics.',
  ],
  proxy: [
    'Point each domain\'s DNS at this server (or use split-DNS on your LAN).',
    'HTTPS certificates are issued by Traefik via Let\'s Encrypt + Cloudflare DNS-01 — set the ACME email, token and optional wildcard once on the Settings page.',
    'Targets are host:port: a VM\'s LAN IP, 127.0.0.1:<published container/host port>, or the panel itself.',
    'Host changes apply live via Traefik\'s file watch — no restart.',
    'Tick “Backend itself is HTTPS” for HTTPS-only backends (e.g. Crafty) with self-signed certs.',
    'Strip X-Forwarded-For helps backends that reject forwarded headers (e.g. the HAOS landing page).',
  ],
  vpn: [
    'Clients connect on UDP 51820 — forward that port on your router for access from outside your LAN, and set the endpoint accordingly in WG-Easy.',
    'Download a client\'s .conf or scan its QR code from its tile to connect a device.',
    'Save the WG-Easy admin credentials once (Connect form) — the panel then manages clients natively via its local API. API access is disabled while WG-Easy 2FA is on.',
    'On a fresh WG-Easy the setup form above runs the same wizard steps natively.',
  ],
  files: [
    'Roots come from PANEL_FILE_ROOTS (default /home,/srv,/var/www,/mnt, /tmp, your home, and container bind-mount sources).',
    'Big uploads use the chunked uploader (drag & drop works); zip/unzip and move live in the ⋮ action menus.',
    'With Root Access elevated (Dashboard), the whole filesystem (/) becomes browsable.',
  ],
  schedules: [
    'Kinds: host reboot, containers, apps or VMs — by weekday checkboxes + time, enable/disable per schedule.',
    'Runs server-side and survives reboots; each schedule fires once per scheduled day.',
    'Run now executes immediately — handy for testing a schedule.',
  ],
  firewall: [
    'Container ports are opened automatically when apps/containers start and re-synced on panel boot; this page is for manual host firewall rules.',
    'Bridged/macvtap VMs bypass UFW by design — they sit directly on your LAN.',
    'Enabling the firewall auto-allows SSH + the panel port first, so you can\'t lock yourself out from here.',
  ],
  servers: [
    'Linking: (1) on the worker, generate a pairing token on this page; (2) on the master, enable master mode and register the worker (name, URL like http://192.168.2.105:8443, token); (3) pick it in the topbar selector.',
    'Switching re-points the whole UI through the master\'s API proxy; workers keep working standalone.',
    'Terminal & VM console are not proxied — open that server\'s own panel for those.',
  ],
  terminal: [
    'Interactive web shell as the panel user; with Root Access elevated a separate root terminal is available.',
    '“Open in new tab” gives a standalone terminal window.',
  ],
  settings: [
    'Panel port: applying writes a systemd drop-in, opens UFW, and restarts the panel — roll back by setting the old port here again.',
    'Updates: Check compares the latest GitHub release and origin/main commits; auto-update installs daily when the git tree is clean. If an update touches install.sh, you\'ll be prompted for the sudo password (banner).',
    'Traefik certificates: Cloudflare DNS-01 works for LAN-only names and wildcards; restart the Traefik app after changing email/token/wildcard.',
    'Systemd services are managed at the bottom of this page.',
  ],
};

function showPageInfo() {
  const page = state.page || 'dashboard';
  const meta = pageMeta[page] || { title: page };
  const items = PAGE_INFO[page] || ['No extra information for this page yet.'];
  let extra = '';
  if (page === 'dashboard') {
    const ss = $('setup-status-text');
    if (ss && ss.textContent.trim()) extra = `<p class="muted" style="margin-top:0">${esc(ss.textContent.trim())}</p>`;
  }
  showModal(`${esc(meta.title)} — information`, `
    ${extra}
    <ul style="margin:0; padding-left:18px; line-height:1.75">${items.map(i => `<li>${i}</li>`).join('')}</ul>
  `, `<button class="btn btn-primary" onclick="hideModal(true)">Got it</button>`);
}

function navigate(page) {
  if (page === 'customs') { page = 'apps'; _openCustomsTab = true; } // Customs is a tab on Apps (v1.3)
  if (page === 'services') page = 'settings'; // Services moved into Settings (v0.1.12)
  if (page === 'docker') page = 'apps'; // Docker merged into Apps (v0.1.15)
  if (!VALID_PAGES.includes(page)) page = 'dashboard';
  saveUiState({ page, scrollY: 0 });
  state.page = page;
  document.querySelectorAll('.nav-item').forEach(n => n.classList.toggle('active', n.dataset.page === page));
  document.querySelectorAll('.page').forEach(p => p.classList.toggle('active', p.id === 'page-' + page));
  const meta = pageMeta[page] || { title: page, sub: '' };
  $('page-title').textContent = meta.title;
  $('page-subtitle').textContent = meta.sub;
  const sb = $('sidebar'); if (sb) sb.classList.remove('open');
  // Global status (host pill + root access) must refresh on every page,
  // not only via the Dashboard. (Dashboard does it inside loadDashboard.)
  if (page !== 'dashboard') loadGlobalStatus();
  if (page !== 'apps') stopAppsStatsPolling();
  // load page
  if (page === 'dashboard') loadDashboard();
  if (page === 'apps') {
    loadApps(); loadDocker(); startAppsStatsPolling();
    setAppsMainTab(_openCustomsTab ? 'customs' : 'apps');
    _openCustomsTab = false;
  }
  if (page === 'vms') loadVMs();
  if (page === 'proxy') loadProxy();
  if (page === 'vpn') loadVPN();
  if (page === 'files') initFiles();
  if (page === 'schedules') loadSchedules();
  if (page === 'servers') loadServersPage();
  if (page === 'firewall') loadFirewall();
  if (page === 'terminal') loadTerminal();
  if (page === 'settings') { loadSettingsPage(); loadServices(); }
}

function showModal(title, bodyHtml, footerHtml, wide=false) {
  $('modal-title').textContent = title;
  $('modal-body').innerHTML = bodyHtml;
  $('modal-footer').innerHTML = footerHtml || '';
  const modal = document.querySelector('.modal');
  modal.classList.toggle('modal-wide', !!wide);
  $('modal-overlay').style.display = 'flex';
}
function hideModal(force) {
  // prevent closing required password modal by outside click
  if (!force && state.user && state.user.needs_password_change && $('modal-title').textContent === 'Change password') return;
  $('modal-overlay').style.display = 'none';
}
function closeModal(e) {
  if (e.target === $('modal-overlay')) hideModal(false);
}

// ---------- Dashboard ----------
async function loadHostPill() {
  try {
    const s = await api('/api/system/stats');
    $('host-pill-text').textContent = s.hostname || 'server';
    document.querySelector('#host-pill .dot').className = 'dot dot-ok';
    return s;
  } catch (e) {
    $('host-pill-text').textContent = 'connection error';
    document.querySelector('#host-pill .dot').className = 'dot dot-bad';
    // don't spam toast on polling
    console.error(e);
    return null;
  }
}

// Global (all-pages) status: host pill in the topbar + Root Access state.
// Previously these were only refreshed by loadDashboard(), so they stayed
// stale ("connecting...", expired root badge, wrong host after a server
// switch) until the user went back to the Dashboard.
function loadGlobalStatus() {
  loadHostPill();
  loadRootStatus();
  loadUpdateBanner();
}

async function loadDashboard() {
  loadRootStatus();
  loadUpdateBanner();
  loadMetrics();
  const s = await loadHostPill();
  if (s) {
    renderStats(s);
    renderSystemInfo(s);
  }
  try {
    const p = await api('/api/system/processes?limit=20');
    renderProcesses(p.processes || []);
  } catch (e) {
    console.error(e);
  }
  loadDashboardSummary();
}

async function loadDashboardSummary() {
  const set = (id, v) => { const el = $(id); if (el) el.textContent = v; };
  let dockerOk = false, libvirtOk = false;
  try {
    const d = await api('/api/apps');
    const apps = d.apps || [];
    set('dash-apps', `${apps.filter(a => a.status === 'running').length} / ${apps.length}`);
    set('dash-apps-sub', apps.length ? 'template apps (website / game / docker)' : 'no apps yet');
  } catch { set('dash-apps', '-'); set('dash-apps-sub', 'unavailable'); }
  try {
    const info = await api('/api/docker/info');
    dockerOk = !!info.available;
    set('dash-images', info.available ? (info.images ?? '-') : '-');
    const c = await api('/api/docker/containers?all=true');
    const conts = c.containers || [];
    set('dash-containers', `${conts.filter(x => (x.state || '').toLowerCase() === 'running').length} / ${conts.length}`);
    set('dash-containers-sub', 'all containers incl. app-owned');
  } catch { set('dash-containers', '-'); set('dash-containers-sub', dockerOk ? 'unavailable' : 'Docker not available'); set('dash-images', '-'); }
  try {
    const vinfo = await api('/api/vms/info');
    libvirtOk = !!vinfo.available;
    const d = await api('/api/vms');
    const vms = d.vms || [];
    set('dash-vms', `${vms.filter(v => (v.state || '').toLowerCase().includes('running')).length} / ${vms.length}`);
    set('dash-vms-sub', vms.map(v => v.name).join(', ') || 'no VMs');
  } catch { set('dash-vms', '-'); set('dash-vms-sub', libvirtOk ? 'unavailable' : 'libvirt not available'); }
  const ss = $('setup-status-text');
  if (ss) ss.innerHTML = `<strong>Setup status:</strong> Docker ${dockerOk ? '✓ available' : '✗ unavailable'} · libvirt/KVM ${libvirtOk ? '✓ available' : '✗ unavailable'} · panel service running` +
    ((dockerOk && libvirtOk) ? '' : ' — if a feature shows “unavailable”, check <code>sudo systemctl status docker libvirtd server-panel</code>');
  try {
    const dh = await api('/api/system/disks-health');
    const tbody = document.querySelector('#disk-health-table tbody');
    const disks = dh.disks || [];
    if (tbody) {
      tbody.innerHTML = disks.length ? disks.map(dk => {
        const smart = dk.smart === 'PASSED' ? '<span class="badge badge-green">PASSED</span>'
          : dk.smart === 'FAILED' ? '<span class="badge badge-red">FAILED</span>'
          : '<span class="badge badge-gray">unknown</span>';
        return `<tr><td><div style="font-weight:500">/dev/${esc(dk.name)}</div><div class="muted" style="font-size:11px">${esc(dk.model || '')} ${esc(dk.serial || '')}</div></td><td>${esc(dk.size || '-')}</td><td>${dk.used_percent != null ? esc(dk.used_percent) + '%' : '-'}</td><td class="mono" style="font-size:11px">${esc((dk.mounted_on || []).join(', ') || '-')}</td><td>${smart}</td><td>${dk.temperature_c != null ? esc(dk.temperature_c) + '°C' : '-'}</td></tr>`;
      }).join('') : '<tr><td colspan="6" class="table-empty">No physical disks found.</td></tr>';
    }
    const note = $('disk-health-note');
    if (note) note.textContent = dh.smartctl_available
      ? 'SMART verdicts via smartctl (sudo). A FAILED verdict means back up that disk now.'
      : 'smartmontools is not installed — disk list/usage only. Fresh installs include it; run sudo ./install.sh to add it here.';
  } catch (e) { /* best effort */ }
}

function renderStats(s) {
  const cpu = s.cpu?.percent ?? 0;
  $('stat-cpu').textContent = cpu.toFixed(1) + '%';
  $('stat-cpu-sub').textContent = `${s.cpu?.cores || '-'} cores / ${s.cpu?.threads || '-'} threads` + (s.cpu?.temp ? ` · ${s.cpu.temp.c}°C` : '');
  setMeter('meter-cpu', cpu);

  const memPct = s.memory?.percent ?? 0;
  $('stat-mem').textContent = memPct.toFixed(1) + '%';
  $('stat-mem-sub').textContent = `${fmtBytes(s.memory?.used)} / ${fmtBytes(s.memory?.total)}`;
  setMeter('meter-mem', memPct);

  const diskPct = s.disk_root?.percent ?? 0;
  $('stat-disk').textContent = diskPct.toFixed(1) + '%';
  $('stat-disk-sub').textContent = `${fmtBytes(s.disk_root?.used)} / ${fmtBytes(s.disk_root?.total)}`;
  setMeter('meter-disk', diskPct);

  $('stat-uptime').textContent = fmtUptime(s.uptime_seconds);
  $('stat-host').textContent = s.hostname || '-';
}

function setMeter(id, pct) {
  const el = $(id);
  el.style.width = Math.min(100, Math.max(0, pct)) + '%';
  el.classList.toggle('warn', pct >= 75 && pct < 90);
  el.classList.toggle('danger', pct >= 90);
}

function renderSystemInfo(s) {
  const rows = [
    ['Hostname', s.hostname],
    ['OS', s.os],
    ['Kernel', s.kernel],
    ['Architecture', s.arch],
    ['CPU', `${s.cpu?.cores || '-'} cores (${s.cpu?.threads || '-'} threads)` + (s.cpu?.freq_mhz ? ` @ ${s.cpu.freq_mhz} MHz` : '')],
    ['CPU temperature', s.cpu?.temp ? `${s.cpu.temp.c}°C (${s.cpu.temp.name})` : 'Unavailable'],
    ['Load average', s.load ? `${s.load['1'].toFixed(2)} / ${s.load['5'].toFixed(2)} / ${s.load['15'].toFixed(2)}` : '-'],
    ['Memory', `${fmtBytes(s.memory?.used)} / ${fmtBytes(s.memory?.total)} (${s.memory?.percent ?? '-'}%)`],
    ['Swap', `${fmtBytes(s.swap?.used)} / ${fmtBytes(s.swap?.total)} (${s.swap?.percent ?? '-'}%)`],
    ['Root disk', `${fmtBytes(s.disk_root?.used)} / ${fmtBytes(s.disk_root?.total)} (${s.disk_root?.percent ?? '-'}%)`],
    ['Network RX / TX', `${fmtBytes(s.network?.bytes_recv)} / ${fmtBytes(s.network?.bytes_sent)}`],
    ['Boot time', s.boot_time ? new Date(s.boot_time).toLocaleString() : '-'],
  ];
  const tbody = $('system-info-table').querySelector('tbody');
  tbody.innerHTML = rows.map(([k,v]) => `<tr><td>${esc(k)}</td><td>${esc(v ?? '-')}</td></tr>`).join('');
}

function renderProcesses(procs) {
  const tbody = $('process-table').querySelector('tbody');
  if (!procs.length) { tbody.innerHTML = `<tr><td colspan="7" class="table-empty">No process data</td></tr>`; return; }
  tbody.innerHTML = procs.map(p => `
    <tr>
      <td class="mono">${esc(p.pid)}</td>
      <td>${esc(p.name)}</td>
      <td>${esc(p.user || '-')}</td>
      <td>${Number(p.cpu).toFixed(1)}</td>
      <td>${Number(p.memory).toFixed(1)}</td>
      <td>${esc(p.status || '-')}</td>
      <td class="mono" style="max-width:420px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap" title="${esc(p.cmd || '')}">${esc(p.cmd || '')}</td>
    </tr>
  `).join('');
}

function startStatsPolling() {
  if (state.statsTimer) clearInterval(state.statsTimer);
  state.statsTimer = setInterval(() => {
    if (state.page === 'dashboard') loadDashboard();
    else loadGlobalStatus();
  }, 5000);
}

// ---------- Apps / Websites / Game servers ----------
let templatesCache = [];

async function loadApps() {
  try {
    const data = await api('/api/apps');
    state.apps = data.apps || [];
    renderApps();
  } catch (e) {
    toast('Failed to load apps: ' + e.message, 'error');
  }
}

function managedContainerNames(apps) {
  const names = new Set();
  (apps || []).forEach(a => {
    (a.containers || []).forEach(n => names.add(n));
    // Fallback for older API responses: conventional container names.
    if (a.name) { names.add('app-' + a.name); names.add('game-' + a.name); }
  });
  return names;
}

let _appsStatsTimer = null;
function _parseDockerSize(s) {
  const m = String(s || '').trim().match(/^([0-9.]+)\s*([KMGT]?i?B)/i);
  if (!m) return null;
  const mult = { '': 1, 'B': 1, 'KIB': 1024, 'KB': 1000, 'MIB': 1024**2, 'MB': 1000**2, 'GIB': 1024**3, 'GB': 1000**3, 'TIB': 1024**4 }[(m[2] || '').toUpperCase()] || 1;
  return parseFloat(m[1]) * mult;
}
async function updateAppsStats() {
  try {
    const d = await api('/api/docker/stats');
    const byName = {};
    (d.stats || []).forEach(s => { byName[String(s.Name || '').replace(/^\//, '')] = s; });
    document.querySelectorAll('[data-stats-for]').forEach(el => {
      const names = (el.getAttribute('data-stats-for') || '').split(',').filter(Boolean);
      let cpu = 0, memU = null, memL = null, found = false;
      names.forEach(n => {
        const s = byName[n]; if (!s) return; found = true;
        cpu += parseFloat(s.CPUPerc) || 0;
        const parts = String(s.MemUsage || '').split('/');
        const pu = _parseDockerSize(parts[0]), pl = _parseDockerSize(parts[1]);
        if (pu != null) { memU = (memU || 0) + pu; memL = (memL || 0) + (pl || 0); }
      });
      if (found) el.textContent = `CPU ${cpu.toFixed(1)}% · MEM ${fmtBytes(memU || 0)}${memL ? ' / ' + fmtBytes(memL) : ''}`;
    });
  } catch (e) { /* stats are best-effort */ }
}
function startAppsStatsPolling() {
  if (_appsStatsTimer) clearInterval(_appsStatsTimer);
  updateAppsStats();
  _appsStatsTimer = setInterval(() => { if (state.page === 'apps') updateAppsStats(); }, 5000);
}
function stopAppsStatsPolling() {
  if (_appsStatsTimer) { clearInterval(_appsStatsTimer); _appsStatsTimer = null; }
}

function renderApps() {
  const grid = $('apps-grid');
  if (!grid) return;
  const filter = state.appsFilter;
  const apps = state.apps || [];
  const managed = managedContainerNames(apps);
  const plainContainers = (state.containers || []).filter(c => c.name && !managed.has(c.name));

  const items = [];
  if (filter === 'all' || filter === 'website' || filter === 'game' || filter === 'docker') {
    apps.filter(a => {
        if (filter === 'all') return true;
        if (filter === 'docker') return a.kind === 'docker';
        return a.kind === filter;
      })
        .forEach(a => items.push({ type: 'app', app: a }));
  }
  if (filter === 'all' || filter === 'docker') {
    plainContainers.forEach(c => items.push({ type: 'container', container: c }));
  }

  if (!items.length) {
    const what = filter === 'game' ? 'game server' : filter === 'website' ? 'website' : filter === 'docker' ? 'plain Docker container' : 'app or container';
    grid.innerHTML = `
      <div class="empty-state" id="apps-empty">
        <div class="empty-icon">▣</div>
        <h3>No ${what}s yet</h3>
        <p class="muted">Create a ${what} to get started — it will be containerized automatically. Plain containers (docker run) show up here too.</p>
        <button class="btn btn-primary" onclick="openCreateAppModal()">Create app</button>
      </div>`;
    return;
  }
  grid.innerHTML = items.map(item => item.type === 'app' ? appCard(item.app) : containerCard(item.container)).join('');
}

function appStatusBadge(status) {
  const map = {
    running: ['badge-green', 'Running'],
    stopped: ['badge-gray', 'Stopped'],
    partial: ['badge-yellow', 'Partial'],
    unknown: ['badge-gray', 'Unknown'],
    'no-compose': ['badge-red', 'No compose'],
  };
  const [cls, label] = map[status] || ['badge-gray', status || 'Unknown'];
  return `<span class="badge ${cls}"><span class="status-dot ${esc(status)}"></span>${label}</span>`;
}

function containerCard(c) {
  const icon = (c.name || 'C').slice(0, 1).toUpperCase();
  return `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon">${esc(icon)}</div>
          <div>
            <h4>${esc(c.name || '-')}</h4>
            <div class="app-meta mono" style="font-size:11px">${esc((c.id || '').slice(0, 12))} · Docker container</div>
          </div>
        </div>
        ${containerStateBadge(c.state)}
      </div>
      <div class="app-card-desc">${esc(c.status || '')}</div>
      <div class="app-card-info">
        <span>Image: <span class="mono">${esc(c.image || '-')}</span></span>
        <span>Ports: <span class="mono">${esc(c.ports || '-')}</span></span>
        <span class="mono" data-stats-for="${esc(c.name || '')}" style="font-size:11px">CPU — · MEM —</span>
      </div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="containerAction('${esc(c.name)}','start')">Start</button>
        <button class="btn btn-small btn-ghost" onclick="containerAction('${esc(c.name)}','restart')">Restart</button>
        <button class="btn btn-small btn-ghost" onclick="containerAction('${esc(c.name)}','stop')">Stop</button>
        <button class="btn btn-small btn-ghost" onclick="openContainerManage('${esc(c.name)}')">Manage</button>
      </div>
    </div>
  `;
}

function appCard(app) {
  const icon = (app.name || 'A').slice(0,1).toUpperCase();
  const kindLabel = app.kind === 'game' ? 'Game server' : app.kind === 'docker' ? 'Docker container' : 'Website';
  const isWeb = app.kind === 'website';
  const url = isWeb ? `http://${location.hostname}:${app.port}/` : null;
  return `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon ${app.kind === 'game' ? 'game' : ''}">${esc(icon)}</div>
          <div>
            <h4>${esc(app.display_name || app.name)}</h4>
            <div class="app-meta">${esc(kindLabel)} · ${esc(app.template || 'custom')}${app.display_name && app.display_name !== app.name ? ' · ' + esc(app.name) : ''}</div>
          </div>
        </div>
        ${appStatusBadge(app.status)}
      </div>
      <div class="app-card-desc">${esc(app.description || 'No description')}</div>
      <div class="app-card-info">
        <span>Port: <span class="mono">${esc(app.port || '-')}</span></span>
        <span class="mono" data-stats-for="${esc((app.containers || []).join(','))}" style="font-size:11px">CPU — · MEM —</span>
        ${url ? `<span><a href="${esc(url)}" target="_blank" rel="noopener" style="color:#9fc2ff">Open site ↗</a></span>` : ''}
      </div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="appAction('${esc(app.name)}','up')">Start</button>
        <button class="btn btn-small btn-ghost" onclick="appAction('${esc(app.name)}','restart')">Restart</button>
        <button class="btn btn-small btn-ghost" onclick="appAction('${esc(app.name)}','down')">Stop</button>
        <button class="btn btn-small btn-ghost" onclick="openAppDetails('${esc(app.name)}')">Manage</button>
      </div>
    </div>
  `;
}

async function appAction(name, action) {
  try {
    toast(`${action} ${name}...`);
    const res = await api(`/api/apps/${encodeURIComponent(name)}/action`, { method: 'POST', body: JSON.stringify({ action }) });
    if (action === 'logs') {
      showLogsModal(name, res.logs || '');
      return;
    }
    toast(`App ${name}: ${action} OK`, 'success');
    loadApps();
  } catch (e) {
    toast(`Action failed: ${e.message}`, 'error');
  }
}

async function openAppDetails(name) {
  try {
    const app = await api(`/api/apps/${encodeURIComponent(name)}`);
    const composeEsc = esc(app.compose || '');
    showModal(`Manage: ${app.name}`, `
      <div style="display:flex; gap:10px; flex-wrap:wrap; margin-bottom:16px;">
        <span class="badge ${app.kind === 'game' ? 'badge-blue' : app.kind === 'docker' ? 'badge-gray' : 'badge-green'}">${app.kind === 'game' ? 'Game server' : app.kind === 'docker' ? 'Docker container' : 'Website'}</span>
        ${appStatusBadge(app.status)}
        <span class="badge badge-gray">Port ${esc(app.port)}</span>
      </div>
      <div class="field">
        <span>Display name</span>
        <input type="text" id="app-display-name" value="${esc(app.display_name || '')}" placeholder="${esc(app.name)}" maxlength="80" />
        <div class="field-hint">Shown on the tile instead of the slug name. Leave empty to use the slug.</div>
      </div>
      <div class="field">
        <span>Description</span>
        <textarea id="app-description" rows="2" maxlength="300" placeholder="What is this app for?">${esc(app.description || '')}</textarea>
        <div class="field-hint">Shown under the app name on its tile.</div>
      </div>
      <div class="field">
        <span>Type (reassign classification)</span>
        <div style="display:flex; gap:8px; align-items:flex-start;">
          <select id="app-kind-select" style="flex:1">
            <option value="website" ${app.kind === 'website' ? 'selected' : ''}>Website</option>
            <option value="game" ${app.kind === 'game' ? 'selected' : ''}>Game server</option>
            <option value="docker" ${app.kind === 'docker' ? 'selected' : ''}>Docker container</option>
          </select>
          <button type="button" class="btn btn-secondary" onclick="saveAppKind('${esc(name)}')">Save</button>
        </div>
        <div class="field-hint">Only changes how this tile is labelled/filtered on the Apps page (plain Docker containers are always “Docker”).</div>
      </div>
      <div class="field" id="app-entrypoint-field" style="display:none">
        <span>Python entrypoint (custom .py)</span>
        <div style="display:flex; gap:8px; align-items:flex-start;">
          <input type="text" id="app-entrypoint" placeholder="server.py" style="flex:1" />
          <button type="button" class="btn btn-secondary" onclick="saveAppEntrypoint('${esc(name)}', '${esc(app.dir)}')">Save &amp; restart</button>
        </div>
        <div class="field-hint">File inside the app/ folder that the container runs with <code>python &lt;file&gt;</code> — subfolders work too, e.g. <code>fortnite_clone/server.py</code> (leading / and app/ are optional). It runs from its own folder and must listen on 0.0.0.0:8000. Upload/unzip it into app/ via Open in Files first.</div>
      </div>
      <div class="field">
        <span>App directory</span>
        <input type="text" value="${esc(app.dir)}" readonly />
      </div>
      <div class="field">
        <span>docker-compose.yml</span>
        <textarea id="compose-editor" class="code-editor" style="min-height:280px">${composeEsc}</textarea>
        <div class="field-hint">Edit the compose file to change ports, environment variables, volumes, or image settings. Restart the app after saving.</div>
      </div>
      <div class="field">
        <span>Files</span>
        <div style="max-height:180px; overflow:auto; border:1px solid var(--border); border-radius:8px; background:#0a0f15;">
          <table class="data-table compact">
            <tbody>
              ${(app.files || []).map(f => `<tr><td class="mono">${esc(f.path)}</td><td style="width:100px; color:var(--text-muted)">${fmtBytes(f.size)}</td></tr>`).join('') || '<tr><td class="table-empty">No files</td></tr>'}
            </tbody>
          </table>
        </div>
        <div class="field-hint">You can also browse and edit these files in the Files page at <code>${esc(app.dir)}</code>.</div>
      </div>
    `, `
      <button class="btn btn-danger" onclick="deleteApp('${esc(name)}')">Delete</button>
      <div style="flex:1"></div>
      <button class="btn btn-ghost" onclick="openFilesAt(decodeURIComponent('${encArg(app.dir)}'))">Open in Files</button>
      <button class="btn btn-ghost" onclick="saveAppAsTemplate('${esc(name)}')">Save as template</button>
      <button class="btn btn-ghost" onclick="showAppLogs('${esc(name)}')">Logs</button>
      <button class="btn btn-ghost" onclick="rebuildApp('${esc(name)}')" title="Rebuild the image and recreate the containers (picks up Dockerfile/code/compose changes) without saving the compose editor first">Rebuild &amp; restart</button>
      <button class="btn btn-secondary" onclick="saveCompose('${esc(name)}')">Save compose</button>
      <button class="btn btn-primary" onclick="saveAndRestartApp('${esc(name)}')">Save & restart</button>
    `, true);
    fillAppEntrypoint(app);
  } catch (e) {
    toast('Failed to load app: ' + e.message, 'error');
  }
}

async function fillAppEntrypoint(app) {
  try {
    const df = await api('/api/files/read?path=' + encodeURIComponent(app.dir + '/Dockerfile'));
    const field = $('app-entrypoint-field');
    if (!field || !df || df.error) return;
    field.style.display = '';
    const content = df.content || '';
    const mShell = content.match(/CMD\s+cd\s+([A-Za-z0-9_.\/-]+)\s*&&\s*python["',\s]+([A-Za-z0-9_./-]+\.py)/);
    const m = content.match(/CMD[^\n]*python["',\s]+([A-Za-z0-9_.\/-]+\.py)/);
    let entry = mShell ? (mShell[1].replace(/^\.\//, '') + '/' + mShell[2].split('/').pop()) : (m ? m[1] : '');
    if (!entry) {
      const paths = (app.files || []).map(f => f.path || '');
      if (paths.includes('app/server.py')) entry = 'server.py';
      else if (paths.includes('server.py')) entry = 'server.py';
      else if (paths.includes('app/app.py')) entry = 'app.py';
      else entry = 'server.py';
    }
    const inp = $('app-entrypoint');
    if (inp) inp.value = entry;
  } catch (e) { /* no readable Dockerfile - leave section hidden */ }
}

async function saveAppEntrypoint(name, dir) {
  const raw = ($('app-entrypoint') || {}).value || '';
  let file = raw.trim().replace(/^\/+/, '').replace(/^\.\//, '').replace(/^app\//, '');
  if (!/^[A-Za-z0-9_.\/-]+\.py$/.test(file) || file.split('/').includes('..')) {
    toast('Entrypoint must be a .py path inside app/, e.g. server.py or fortnite_clone/server.py', 'error');
    return;
  }
  try {
    // Verify the file exists in the app folder before rebuilding.
    const probe = await api('/api/files/read?path=' + encodeURIComponent(dir + '/app/' + file));
    if (!probe || probe.error) throw new Error('not found');
  } catch (e) {
    toast(`Entrypoint file app/${file} not found — upload/unzip it into the app/ folder first (Open in Files).`, 'error');
    return;
  }
  try {
    const df = await api('/api/files/read?path=' + encodeURIComponent(dir + '/Dockerfile'));
    let content = df.content || '';
    const slash = file.lastIndexOf('/');
    const cmdLine = slash >= 0
      ? `CMD cd ${file.slice(0, slash)} && python ${file.slice(slash + 1)}`
      : `CMD ["python", "${file}"]`;
    if (/^\s*CMD.*$/m.test(content)) content = content.replace(/^\s*CMD.*$/m, cmdLine);
    else content = content.replace(/\s*$/, '') + '\n' + cmdLine + '\n';
    await api('/api/files/write', { method: 'POST', body: JSON.stringify({ path: dir + '/Dockerfile', content }) });
    toast('Entrypoint set to ' + file + ' — rebuilding…', 'success');
    await appAction(name, 'up');
    hideModal(true);
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function saveAppKind(name) {
  const kind = $('app-kind-select').value;
  const display_name = $('app-display-name') ? $('app-display-name').value.trim() : '';
  const description = $('app-description') ? $('app-description').value.trim() : '';
  try {
    await api(`/api/apps/${encodeURIComponent(name)}/kind`, { method: 'POST', body: JSON.stringify({ kind, display_name, description }) });
    toast('Saved' + (display_name ? ' display name “' + display_name + '”' : ''), 'success');
    loadApps();
    openAppDetails(name);
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function saveCompose(name) {
  const content = $('compose-editor').value;
  try {
    await api(`/api/apps/${encodeURIComponent(name)}/compose`, { method: 'PUT', body: JSON.stringify({ content }) });
    toast('Compose file saved', 'success');
  } catch (e) {
    toast('Save failed: ' + e.message, 'error');
  }
}

async function rebuildApp(name) {
  try {
    toast('Rebuilding ' + name + ' (compose up --build)…');
    await appAction(name, 'up');
    toast('Rebuilt and restarted: ' + name, 'success');
    hideModal(true);
  } catch (e) { toast('Rebuild failed: ' + e.message, 'error'); }
}

async function saveAndRestartApp(name) {
  await saveCompose(name);
  await appAction(name, 'up');
  hideModal(true);
}

async function showAppLogs(name) {
  try {
    const data = await api(`/api/apps/${encodeURIComponent(name)}/logs?tail=300`);
    showLogsModal(name, data.logs || '(no logs)');
  } catch (e) {
    toast('Failed to load logs: ' + e.message, 'error');
  }
}

function showLogsModal(name, logs) {
  showModal(`Logs: ${name}`, `
    <div class="log-view" id="logs-view">${esc(logs || '(no logs)')}</div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal()">Close</button>
    <button class="btn btn-secondary" onclick="showAppLogs('${esc(name)}')">Refresh</button>
  `, true);
}

async function deleteApp(name) {
  if (!confirm(`Delete app "${name}"? This will stop its containers and remove its files.`)) return;
  try {
    await api(`/api/apps/${encodeURIComponent(name)}/action`, { method: 'POST', body: JSON.stringify({ action: 'delete' }) });
    toast('App deleted', 'success');
    hideModal(true);
    loadApps();
  } catch (e) {
    toast('Delete failed: ' + e.message, 'error');
  }
}

async function openCreateAppModal() {
  try {
    if (!templatesCache.length) {
      const data = await api('/api/apps/templates');
      templatesCache = data.templates || [];
    }
  } catch (e) {
    toast('Failed to load templates: ' + e.message, 'error');
    return;
  }
  const web = templatesCache.filter(t => t.kind === 'website');
  const game = templatesCache.filter(t => t.kind === 'game');
  const docker = templatesCache.filter(t => t.kind === 'docker');
  const customs = templatesCache.filter(t => t.kind === 'custom');
  const renderTpl = (t) => `
    <div class="template-option" data-template="${esc(t.id)}" data-kind="${esc(t.kind)}" onclick="selectTemplate(this)">
      <span class="t-name">${esc(t.name)}</span>
      <span class="t-desc">${esc(t.description)}</span>
      <span class="t-kind">${esc(t.kind)}</span>
    </div>`;

  showModal('Create new app', `
    <div class="form-row">
      <label class="field"><span>App name</span><input type="text" id="new-app-name" placeholder="my-website" /></label>
      <label class="field" id="new-app-port-field"><span>Host port</span><input type="number" id="new-app-port" placeholder="8081" /></label>
    </div>
    <label class="field"><span>Description (optional)</span><input type="text" id="new-app-desc" placeholder="What is this app for?" /></label>
    <div class="field">
      <span>Type</span>
      <div class="tabs" style="margin-bottom:0">
        <button type="button" class="tab active" id="create-kind-website" onclick="setCreateKind('website')">Website</button>
        <button type="button" class="tab" id="create-kind-game" onclick="setCreateKind('game')">Game server</button>
        <button type="button" class="tab" id="create-kind-docker" onclick="setCreateKind('docker')">Docker</button>
        <button type="button" class="tab" id="create-kind-customs" onclick="setCreateKind('customs')">Customs</button>
        <button type="button" class="tab" id="create-kind-import" onclick="setCreateKind('import')">compose.yml</button>
      </div>
    </div>
    <div id="template-section-import" style="display:none">
      <p class="muted" style="margin-top:0">Paste a <code>docker-compose.yml</code>, upload one from this device, or load one already on the server. It becomes a managed app like any other (name/description above are reused; host port comes from the compose file).</p>
      <div class="field">
        <span>compose.yml</span>
        <textarea id="import-compose" class="code-editor" style="min-height:240px" placeholder="services:&#10;  web:&#10;    image: nginx:latest&#10;    ports:&#10;      - &quot;8080:80&quot;"></textarea>
      </div>
      <div style="display:flex; gap:10px; flex-wrap:wrap; align-items:flex-end; margin-bottom:10px;">
        <label class="btn btn-secondary" style="cursor:pointer">Upload compose.yml from this device
          <input type="file" id="import-file-input" accept=".yml,.yaml,text/yaml,application/yaml" style="display:none" onchange="onComposeFileChosen(this)" />
        </label>
        <span class="muted" id="import-file-name" style="font-size:12px;"></span>
      </div>
      <div class="form-row">
        <label class="field"><span>…or load from server path</span><input type="text" id="import-path" placeholder="/home/voidserver/docker-compose.yml" /></label>
        <div class="field"><span>&nbsp;</span><button type="button" class="btn btn-secondary" onclick="loadComposeFromServer()">Load from server</button></div>
      </div>
      <label style="display:flex; gap:10px; align-items:center; margin:4px 0 10px;">
        <input type="checkbox" id="import-autostart" /> Start it right after importing (docker compose up -d --build)
      </label>
    </div>
    <div id="template-section-website">
      <div class="field"><span>Website template</span></div>
      <div class="template-grid" id="templates-website">${web.map(renderTpl).join('')}</div>
    </div>
    <div id="template-section-game" style="display:none">
      <div class="field"><span>Game server template</span></div>
      <div class="template-grid" id="templates-game">${game.map(renderTpl).join('')}</div>
    </div>
    <div id="template-section-docker" style="display:none">
      <div class="field"><span>Docker / infrastructure template</span></div>
      <div class="template-grid" id="templates-docker">${docker.map(renderTpl).join('')}</div>
    </div>
    <div id="template-section-customs" style="display:none">
      <div class="field"><span>Custom folder preset (from ~/custom-docker-images/)</span></div>
      <div class="template-grid" id="templates-customs">${customs.map(renderTpl).join('') || '<p class="muted">No custom folders found in ~/custom-docker-images/ yet.</p>'}</div>
      <div class="field-hint">Creating from a folder preset copies it into a managed app (port/container/volume adapted). To run a folder in place instead, use the Customs tab on the Apps page.</div>
    </div>
    <div id="create-extra-fields"></div>
    <div id="create-app-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal()">Cancel</button>
    <button class="btn btn-primary" id="create-app-btn" onclick="submitCreateApp()">Create app</button>
  `, true);

  // default select first website
  const first = document.querySelector('#templates-website .template-option');
  if (first) selectTemplate(first);
}

let createKind = 'website';
function setCreateKind(kind) {
  createKind = kind;
  $('create-kind-website').classList.toggle('active', kind === 'website');
  $('create-kind-game').classList.toggle('active', kind === 'game');
  $('create-kind-docker').classList.toggle('active', kind === 'docker');
  $('create-kind-customs').classList.toggle('active', kind === 'customs');
  $('create-kind-import').classList.toggle('active', kind === 'import');
  $('template-section-website').style.display = kind === 'website' ? 'block' : 'none';
  $('template-section-game').style.display = kind === 'game' ? 'block' : 'none';
  $('template-section-docker').style.display = kind === 'docker' ? 'block' : 'none';
  $('template-section-customs').style.display = kind === 'customs' ? 'block' : 'none';
  $('template-section-import').style.display = kind === 'import' ? 'block' : 'none';
  const pf = $('new-app-port-field'); if (pf) pf.style.display = kind === 'import' ? 'none' : '';
  const btn = $('create-app-btn'); if (btn) btn.textContent = kind === 'import' ? 'Import & create app' : 'Create app';
  // Extra per-template fields belong to the previously selected preset —
  // clear them (and the selection) on every tab switch so e.g. Rust's
  // RCON field doesn't linger on the compose.yml/Docker tabs. Selecting
  // a template in the new tab below re-renders its own extras, if any.
  selectedTemplate = null;
  const extra = $('create-extra-fields'); if (extra) extra.innerHTML = '';
  document.querySelectorAll('.template-option.selected').forEach(o => o.classList.remove('selected'));
  if (kind === 'import') return;
  // select first of kind
  const first = document.querySelector(`#template-section-${kind} .template-option`);
  if (first) selectTemplate(first);
}

let selectedTemplate = null;
function selectTemplate(el) {
  document.querySelectorAll('.template-option').forEach(o => o.classList.remove('selected'));
  el.classList.add('selected');
  selectedTemplate = { id: el.dataset.template, kind: el.dataset.kind };
  renderCreateExtraFields();
}

function renderCreateExtraFields() {
  const box = $('create-extra-fields');
  if (!selectedTemplate) { box.innerHTML = ''; return; }
  const id = selectedTemplate.id;
  let html = '';
  if (id === 'minecraft') {
    html = `
      <div class="form-row">
        <label class="field"><span>Memory</span><input type="text" id="new-app-memory" value="2G" /><div class="field-hint">Example: 2G, 4G</div></label>
        <div class="field"><span>Note</span><div class="notice notice-info">Minecraft EULA will be accepted automatically in the template. Port maps to 25565.</div></div>
      </div>`;
  } else if (id === 'valheim') {
    html = `
      <label class="field"><span>Server password</span><input type="text" id="new-app-server-pass" placeholder="min 5 characters" />
      <div class="field-hint">Valheim requires a password (min 5 chars). Leave blank to auto-generate.</div></label>`;
  } else if (id === 'cs2') {
    html = `
      <label class="field"><span>Steam GSLT (optional)</span><input type="text" id="new-app-gslt" placeholder="Game Server Login Token" />
      <div class="field-hint">Optional but recommended for public listing. CS2 images are large and first start can take a while.</div></label>`;
  } else if (id === 'steamcmd-generic') {
    html = `
      <label class="field"><span>Steam App ID</span><input type="text" id="new-app-steamid" placeholder="e.g. 896660" />
      <div class="field-hint">You will likely need to edit docker-compose.yml after creation to set the correct command/ports for your game.</div></label>`;
  } else if (id === 'cloudflare-tunnel') {
    html = `
      <label class="field"><span>Cloudflare Tunnel token</span><input type="password" id="new-app-tunnel-token" placeholder="Paste connector token from Zero Trust -> Networks -> Tunnels" autocomplete="off" />
      <div class="field-hint">Stored in this app's docker-compose.yml (edit it later via Manage). Routes/hostnames are configured in the Cloudflare dashboard.</div></label>`;
  } else if (id === 'folder:minecraft-panel') {
    html = `
      <label class="field"><span>CurseForge API key (optional)</span><input type="password" id="new-app-cfkey" placeholder="Free key from console.curseforge.com" autocomplete="off" />
      <div class="field-hint">Enables the CurseForge tab in the Minecraft Panel Mod Center. Stored in this app's docker-compose.yml.</div></label>`;
  } else if (id === 'rust') {
    html = `
      <label class="field"><span>RCON password (optional)</span><input type="text" id="new-app-rconpass" placeholder="Leave empty to auto-generate" />
      <div class="field-hint">Used by the Rust RCON tool/API. Find it in docker-compose.yml after creation.</div></label>`;
  } else if (id === 'wordpress' || id === 'nextcloud') {
    html = `
      <label class="field"><span>Database password (optional)</span><input type="text" id="new-app-dbpass" placeholder="Leave empty to auto-generate" />
      <div class="field-hint">Used for both MariaDB and WordPress in the generated compose file.</div></label>`;
  } else if (id === 'samba-fileserver') {
    html = `
      <div class="form-row">
        <label class="field"><span>Share name</span><input type="text" id="new-app-share" value="share" /></label>
        <label class="field"><span>SMB port (host)</span><input type="number" id="new-app-port" placeholder="445" /></label>
      </div>
      <div class="form-row">
        <label class="field"><span>Username</span><input type="text" id="new-app-smb-user" value="void" /></label>
        <label class="field"><span>Password</span><input type="text" id="new-app-smb-pass" value="changeme" /></label>
      </div>
      <div class="notice notice-warn">SMB uses port 445 by default. If something else is using it, choose another port (you'll connect using that port). Change the default password.</div>`;
  }
  box.innerHTML = html;
}

async function submitCreateApp() {
  const name = $('new-app-name').value.trim();
  const portVal = $('new-app-port').value;
  const description = $('new-app-desc').value.trim();
  const err = $('create-app-error');
  err.style.display = 'none';
  if (!name) { err.textContent = 'App name is required.'; err.style.display = 'block'; return; }
  if (createKind === 'import') {
    const compose = $('import-compose') ? $('import-compose').value : '';
    if (!compose.trim()) { err.textContent = 'Compose content is empty - paste YAML, upload a file, or load one from the server.'; err.style.display = 'block'; return; }
    const btn = $('create-app-btn'); btn.disabled = true; btn.textContent = 'Importing…';
    try {
      const res = await api('/api/apps/import', { method: 'POST', body: JSON.stringify({
        name, compose, description, autostart: $('import-autostart').checked }) });
      toast(res.autostart_error ? ('Imported, but start failed: ' + res.autostart_error) : ('App imported: ' + (res.name || name)), res.autostart_error ? 'warn' : 'success');
      hideModal(true);
      loadApps(); loadDocker();
    } catch (e) { err.textContent = e.message; err.style.display = 'block'; }
    finally { btn.disabled = false; btn.textContent = 'Import & create app'; }
    return;
  }
  if (!selectedTemplate) { err.textContent = 'Select a template.'; err.style.display = 'block'; return; }
  const body = {
    name,
    kind: selectedTemplate.kind,
    template: selectedTemplate.id,
    description,
  };
  if (portVal) body.port = parseInt(portVal, 10);
  const mem = $('new-app-memory'); if (mem) body.memory = mem.value.trim();
  const sp = $('new-app-server-pass'); if (sp) body.server_pass = sp.value.trim();
  const gslt = $('new-app-gslt'); if (gslt) body.gslt = gslt.value.trim();
  const steamid = $('new-app-steamid'); if (steamid) body.steam_appid = steamid.value.trim();
  const dbpass = $('new-app-dbpass'); if (dbpass) body.db_pass = dbpass.value.trim();
  const rconpass = $('new-app-rconpass'); if (rconpass) body.rcon_pass = rconpass.value.trim();
  const tt = $('new-app-tunnel-token'); if (tt) body.tunnel_token = tt.value.trim();
  const cfk = $('new-app-cfkey'); if (cfk) body.curseforge_key = cfk.value.trim();
  const share = $('new-app-share'); if (share) body.share_name = share.value.trim();
  const smbUser = $('new-app-smb-user'); if (smbUser) body.smb_user = smbUser.value.trim();
  const smbPass = $('new-app-smb-pass'); if (smbPass) body.smb_pass = smbPass.value.trim();

  const btn = $('create-app-btn');
  btn.disabled = true; btn.textContent = 'Creating...';
  try {
    await api('/api/apps', { method: 'POST', body: JSON.stringify(body) });
    toast('App created', 'success');
    hideModal(true);
    loadApps();
  } catch (e) {
    err.textContent = e.message;
    err.style.display = 'block';
  } finally {
    btn.disabled = false; btn.textContent = 'Create app';
  }
}

// ---------- Import Docker Compose (inside the Create-app popup) ----------
async function onComposeFileChosen(input) {
  const file = input && input.files && input.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    $('import-compose').value = text;
    const fn = $('import-file-name'); if (fn) fn.textContent = file.name + ' (' + fmtBytes(file.size) + ')';
    const nameInput = $('import-name') || $('new-app-name');
    if (nameInput && !nameInput.value.trim()) {
      nameInput.value = file.name.replace(/\.ya?ml$/i, '').toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '');
    }
    toast('Compose file loaded: ' + file.name, 'success');
  } catch (e) {
    toast('Could not read that file: ' + e.message, 'error');
  } finally {
    input.value = '';
  }
}

async function loadComposeFromServer() {
  const path = $('import-path').value.trim();
  const err = $('create-app-error');
  if (err) err.style.display = 'none';
  if (!path) { toast('Enter a server path first', 'warn'); return; }
  try {
    const data = await api('/api/files/read?path=' + encodeURIComponent(path));
    $('import-compose').value = data.content || '';
    toast('Loaded ' + (data.path || path), 'success');
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  }
}



// ---------- Customs (~/custom-docker-images compose projects, in place) ----------
let _customBrowsePath = null;

async function openCustomBrowse() {
  showModal('Browse for a compose folder', `
    <p class="muted" style="margin-top:0">Navigate to a folder that contains a <code>docker-compose.yml</code> (or Dockerfile), then click <strong>Use this folder</strong>. It is registered in the Customs list and run in place — nothing is copied.</p>
    <div class="mono" id="custom-browse-current" style="font-size:12px; margin-bottom:10px; word-break:break-all"></div>
    <div id="custom-browse-note" class="field-hint" style="margin-bottom:8px"></div>
    <div id="custom-browse-list" style="display:flex; flex-direction:column; gap:4px; max-height:320px; overflow:auto"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" id="custom-browse-use" onclick="submitCustomBrowse()" disabled>Use this folder</button>
  `, true);
  let start = '/home/voidserver';
  try {
    const roots = (await api('/api/files/roots')).roots || [];
    if (!roots.some(r => r.path === start)) start = (roots.find(r => r.path.startsWith('/home')) || roots[0] || {}).path || start;
  } catch (e) {}
  loadCustomBrowse(start);
}

async function loadCustomBrowse(path) {
  const list = $('custom-browse-list'), cur = $('custom-browse-current'),
        note = $('custom-browse-note'), useBtn = $('custom-browse-use');
  if (!list) return;
  list.innerHTML = '<div class="muted">Loading…</div>';
  try {
    const d = await api('/api/files/list?path=' + encodeURIComponent(path));
    _customBrowsePath = d.path;
    const items = d.items || [];
    const eligible = items.some(i => !i.is_dir && /^(docker-compose|compose)\.ya?ml$/i.test(i.name) || !i.is_dir && i.name === 'Dockerfile');
    if (cur) cur.textContent = d.path;
    if (note) note.textContent = eligible ? '✓ docker-compose.yml / Dockerfile found here — ready to add.' : 'No docker-compose.yml or Dockerfile in this folder yet.';
    if (useBtn) useBtn.disabled = !eligible;
    const dirs = items.filter(i => i.is_dir);
    list.innerHTML = `
      ${d.parent ? `<button class="btn btn-ghost btn-small" style="justify-content:flex-start" onclick="loadCustomBrowse('${esc(d.parent)}')">↑ .. (parent)</button>` : ''}
      ${dirs.map(i => `<button class="btn btn-ghost btn-small" style="justify-content:flex-start" onclick="loadCustomBrowse(decodeURIComponent('${encArg(i.path)}'))">▸ ${esc(i.name)}/</button>`).join('') || '<div class="muted">No subfolders.</div>'}`;
  } catch (e) {
    list.innerHTML = `<div class="form-error" style="display:block">${esc(e.message)}</div>`;
    if (useBtn) useBtn.disabled = true;
  }
}

async function submitCustomBrowse() {
  if (!_customBrowsePath) return;
  try {
    const d = await api('/api/customs', { method: 'POST', body: JSON.stringify({ path: _customBrowsePath }) });
    toast('Added: ' + ((d.custom && d.custom.name) || _customBrowsePath), 'success');
    hideModal(true);
    loadCustoms();
  } catch (e) { toast('Add failed: ' + e.message, 'error'); }
}

async function removeCustom(slug) {
  if (!confirm(`Remove "${slug}" from the Customs list? Files on disk are NOT deleted — it just stops showing here.`)) return;
  try {
    await api(`/api/customs/${encodeURIComponent(slug)}`, { method: 'DELETE', body: '{}' });
    toast('Removed from Customs list', 'success');
    loadCustoms();
  } catch (e) { toast('Remove failed: ' + e.message, 'error'); }
}

let _openCustomsTab = false;
function setAppsMainTab(tab) {
  const isCustoms = tab === 'customs';
  const a = $('apps-main-apps'), c = $('apps-main-customs');
  if (a) a.style.display = isCustoms ? 'none' : '';
  if (c) c.style.display = isCustoms ? '' : 'none';
  const ta = $('apps-main-tab-apps'), tc = $('apps-main-tab-customs');
  if (ta) ta.classList.toggle('active', !isCustoms);
  if (tc) tc.classList.toggle('active', isCustoms);
  if (isCustoms) loadCustoms();
}

async function loadCustoms() {
  const grid = $('customs-grid'), st = $('customs-status');
  if (!grid) return;
  try {
    const d = await api('/api/customs');
    const items = d.customs || [];
    if (st) st.textContent = items.length ? `${items.length} custom project(s) — running in place from ~/custom-docker-images/` : 'No custom compose folders found yet.';
    grid.innerHTML = items.length ? items.map(customCard).join('') : `
      <div class="empty-state">
        <div class="empty-icon">▣</div>
        <h3>No custom projects yet</h3>
        <p class="muted">Drop a folder with a <code>docker-compose.yml</code> into <code>~/custom-docker-images/&lt;name&gt;/</code> on the server, then Refresh — it shows up here ready to Start.</p>
      </div>`;
  } catch (e) {
    if (st) st.textContent = 'Could not load customs: ' + e.message;
  }
}

function customCard(c) {
  const icon = (c.name || 'C').slice(0, 1).toUpperCase();
  const badge = c.status === 'running' ? '<span class="badge badge-green"><span class="status-dot running"></span>Running</span>'
    : c.status === 'partial' ? '<span class="badge badge-yellow"><span class="status-dot partial"></span>Partial</span>'
    : `<span class="badge badge-gray"><span class="status-dot stopped"></span>${esc(c.status || 'Stopped')}</span>`;
  const ports = (c.containers || []).map(x => x.ports).filter(Boolean).join(', ');
  const firstPort = (ports.match(/:(\d+)\s*(?:->|$)/) || [])[1];
  const desc = (c.containers && c.containers[0] && c.containers[0].status_text) || c.description || 'Custom Docker Compose project';
  const statNames = (c.containers || []).map(x => x.name).filter(Boolean).join(',');
  return `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon">${esc(icon)}</div>
          <div>
            <h4>${esc(c.name)}</h4>
            <div class="app-meta">Custom compose · ${esc(c.slug)}</div>
            <div class="app-meta mono" style="font-size:11px">${esc(c.path)}</div>
          </div>
        </div>
        ${badge}
      </div>
      <div class="app-card-desc">${esc(desc)}</div>
      <div class="app-card-info">
        <span>Project: <span class="mono">${esc(c.project)}</span></span>
        ${ports ? `<span>Ports: <span class="mono">${esc(ports)}</span></span>` : ''}
        ${statNames ? `<span class="mono" data-stats-for="${esc(statNames)}" style="font-size:11px">CPU — · MEM —</span>` : ''}
        ${!c.has_compose ? '<span class="badge badge-yellow">Dockerfile only — add docker-compose.yml to start</span>' : ''}
      </div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="customAction('${esc(c.slug)}','up')">Start</button>
        <button class="btn btn-small btn-ghost" onclick="customAction('${esc(c.slug)}','restart')">Restart</button>
        <button class="btn btn-small btn-ghost" onclick="customAction('${esc(c.slug)}','down')">Stop</button>
        <button class="btn btn-small btn-ghost" onclick="openCustomManage('${esc(c.slug)}')">Manage</button>
      </div>
    </div>`;
}

async function customAction(slug, action) {
  try {
    toast(`${action} custom project ${slug}…`);
    await api(`/api/customs/${encodeURIComponent(slug)}/action`, { method: 'POST', body: JSON.stringify({ action }) });
    toast(`Custom project ${slug}: ${action} OK`, 'success');
    loadCustoms();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

let _customEdit = null;
async function openCustomManage(slug) {
  try {
    const d = await api('/api/customs');
    const c = (d.customs || []).find(x => x.slug === slug);
    if (!c) { toast('Custom project not found', 'error'); return; }
    _customEdit = c.has_compose ? { slug, path: c.path + '/' + c.compose_file, name: c.name } : null;
    let composeHtml = '';
    if (c.has_compose) {
      const f = await api('/api/files/read?path=' + encodeURIComponent(c.path + '/' + c.compose_file));
      composeHtml = `
      <div class="field">
        <span>${esc(c.compose_file)} — ${esc(c.path)}</span>
        <textarea id="custom-compose-editor" class="code-editor" style="min-height:300px">${esc(f.content || '')}</textarea>
        <div class="field-hint">Changes are written to the project's own folder. Save, rebuild &amp; restart rebuilds and recreates the containers.</div>
      </div>`;
    } else {
      composeHtml = `<div class="notice notice-warn">This folder has no docker-compose.yml yet — add one via Files (open the folder), then it can be started here.</div>`;
    }
    showModal(`Manage: ${esc(c.name)}`, composeHtml, `
      <button class="btn btn-danger" onclick="removeCustom('${esc(c.slug)}')">Remove</button>
      <div style="flex:1"></div>
      <button class="btn btn-ghost" onclick="showCustomLogs('${esc(c.slug)}')">Logs</button>
      <button class="btn btn-ghost" onclick="customAction('${esc(c.slug)}','rebuild')">Rebuild &amp; restart</button>
      ${c.has_compose ? `<button class="btn btn-primary" onclick="saveCustomCompose()">Save, rebuild &amp; restart</button>` : `
      <button class="btn btn-ghost" onclick="openFilesAt(decodeURIComponent('${encArg(c.path)}'))">Open in Files</button>`}
    `, true);
  } catch (e) { toast('Could not open manage: ' + e.message, 'error'); }
}
async function openCustomCompose(slug) {
  try {
    const d = await api('/api/customs');
    const c = (d.customs || []).find(x => x.slug === slug);
    if (!c || !c.compose_file) { toast('No compose file for this project', 'error'); return; }
    const f = await api('/api/files/read?path=' + encodeURIComponent(c.path + '/' + c.compose_file));
    _customEdit = { slug, path: c.path + '/' + c.compose_file, name: c.name };
    showModal(`Edit compose: ${esc(c.name)}`, `
      <div class="field">
        <span>${esc(c.compose_file)} — ${esc(c.path)}</span>
        <textarea id="custom-compose-editor" class="code-editor" style="min-height:340px">${esc(f.content || '')}</textarea>
        <div class="field-hint">Changes are written to the project's own folder. Save &amp; restart rebuilds and recreates the containers.</div>
      </div>
    `, `
      <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
      <button class="btn btn-primary" onclick="saveCustomCompose()">Save, rebuild &amp; restart</button>
    `, true);
  } catch (e) { toast('Could not open compose editor: ' + e.message, 'error'); }
}

async function saveCustomCompose() {
  if (!_customEdit) return;
  const content = $('custom-compose-editor').value;
  try {
    await api('/api/files/write', { method: 'POST', body: JSON.stringify({ path: _customEdit.path, content }) });
    toast('Compose saved — rebuilding…', 'success');
    await customAction(_customEdit.slug, 'up');
    hideModal(true);
    loadCustoms();
  } catch (e) { toast('Save failed: ' + e.message, 'error'); }
}

async function showCustomLogs(slug) {
  try {
    const d = await api(`/api/customs/${encodeURIComponent(slug)}/logs?tail=300`);
    showLogsModal(slug, d.logs || '(no logs)');
  } catch (e) { toast('Failed to load logs: ' + e.message, 'error'); }
}

// ---------- Docker ----------
async function loadDocker() {
  try {
    const info = await api('/api/docker/info');
    if (!info.available) {
      $('docker-unavailable').style.display = 'block';
      renderApps();
      renderImages([]);
      return;
    }
    $('docker-unavailable').style.display = 'none';
  } catch (e) {
    $('docker-unavailable').style.display = 'block';
    $('docker-unavailable').innerHTML = `<strong>Docker error.</strong> ${esc(e.message)}`;
  }
  try {
    const c = await api('/api/docker/containers?all=true');
    state.containers = c.containers || [];
    renderApps();
  } catch (e) {
    renderApps();
  }
  try {
    const i = await api('/api/docker/images');
    state.images = i.images || [];
    renderImages(state.images);
  } catch (e) {
    renderImages([]);
  }
}

function containerStateBadge(stateStr) {
  const s = (stateStr || '').toLowerCase();
  const dot = cls => `<span class="status-dot ${cls}"></span>`;
  if (s === 'running') return `<span class="badge badge-green">${dot('running')}Running</span>`;
  if (s === 'exited') return `<span class="badge badge-gray">${dot('stopped')}Exited</span>`;
  if (s === 'paused') return `<span class="badge badge-yellow">${dot('partial')}Paused</span>`;
  if (s === 'created') return `<span class="badge badge-blue">${dot('stopped')}Created</span>`;
  if (s === 'restarting') return `<span class="badge badge-yellow">${dot('partial')}Restarting</span>`;
  return `<span class="badge badge-gray">${dot('stopped')}${esc(stateStr || 'unknown')}</span>`;
}

function renderImages(images) {
  const tbody = $('images-table').querySelector('tbody');
  if (!images.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="table-empty">No images found.</td></tr>';
    return;
  }
  tbody.innerHTML = images.map(img => `
    <tr>
      <td>${esc(img.repository || '<none>')}</td>
      <td class="mono">${esc(img.tag || '-')}</td>
      <td class="mono">${esc(shortId(img.id))}</td>
      <td>${esc(img.size || '-')}</td>
      <td class="muted">${esc(img.created || '-')}</td>
      <td class="actions-cell">
        <button class="btn btn-small btn-danger" onclick="removeImage('${esc((img.repository && img.repository !== '<none>') ? (img.repository + ':' + img.tag) : img.id)}')">Remove</button>
      </td>
    </tr>
  `).join('');
}

function openContainerManage(name) {
  const c = (state.containers || []).find(x => x.name === name) || {};
  showModal(`Manage: ${esc(name)}`, `
    <div style="display:flex; gap:10px; flex-wrap:wrap; margin-bottom:16px;">
      ${containerStateBadge(c.state || '')}
      <span class="badge badge-gray">${esc(c.image || '-')}</span>
      <span class="badge badge-gray">Ports ${esc(c.ports || '-')}</span>
    </div>
    <div class="field-hint" style="margin-top:0">Logs, edit/recreate config, save as template, or remove this container. Config changes recreate the container (brief restart); bind mounts and named volumes keep their data.</div>
  `, `
    <button class="btn btn-danger" onclick="containerAction('${esc(name)}','remove')">Remove</button>
    <div style="flex:1"></div>
    <button class="btn btn-ghost" onclick="showContainerLogs('${esc(name)}')">Logs</button>
    <button class="btn btn-ghost" onclick="saveContainerAsTemplate('${esc(name)}')">Template</button>
    <button class="btn btn-secondary" onclick="openEditContainer('${esc(name)}')">Edit</button>
  `);
}

async function containerAction(name, action) {
  if (action === 'remove' && !confirm(`Remove container "${name}"?`)) return;
  try {
    await api(`/api/docker/containers/${encodeURIComponent(name)}/action`, { method: 'POST', body: JSON.stringify({ action }) });
    toast(`Container ${action}: ${name}`, 'success');
    loadDocker();
  } catch (e) { toast('Action failed: ' + e.message, 'error'); }
}

async function showContainerLogs(name) {
  try {
    const data = await api(`/api/docker/containers/${encodeURIComponent(name)}/logs?tail=300`);
    showModal(`Container logs: ${name}`, `<div class="log-view">${esc(data.logs || '(no logs)')}</div>`, `
      <button class="btn btn-ghost" onclick="hideModal()">Close</button>
      <button class="btn btn-secondary" onclick="showContainerLogs('${esc(name)}')">Refresh</button>
    `, true);
  } catch (e) { toast('Failed to load logs: ' + e.message, 'error'); }
}

async function pullImage() {
  const image = $('pull-image-input').value.trim();
  if (!image) { toast('Enter an image name', 'warn'); return; }
  try {
    toast('Pulling image... this may take a while');
    await api('/api/docker/pull', { method: 'POST', body: JSON.stringify({ image }) });
    toast('Image pulled: ' + image, 'success');
    $('pull-image-input').value = '';
    loadDocker();
  } catch (e) { toast('Pull failed: ' + e.message, 'error'); }
}

async function removeImage(image) {
  if (!confirm(`Remove image "${image}"?`)) return;
  try {
    await api(`/api/docker/images/${encodeURIComponent(image)}`, { method: 'DELETE' });
    toast('Image removed', 'success');
    loadDocker();
  } catch (e) { toast('Remove failed: ' + e.message, 'error'); }
}

async function dockerPrune() {
  if (!confirm('Prune unused Docker data (stopped containers, dangling images/networks)?')) return;
  try {
    const r = await api('/api/docker/prune', { method: 'POST' });
    toast('Docker prune completed', 'success');
    loadDocker();
  } catch (e) { toast('Prune failed: ' + e.message, 'error'); }
}

function openFilesAt(path) {
  currentPath = path;
  state.currentPath = path;
  saveUiState({ page: 'files', filesPath: path });
  navigate('files');
  // initFiles() was triggered by navigate(); make sure we land on the exact folder
  setTimeout(() => loadFiles(path), 60);
}

async function openEditContainer(name) {
  let s = null;
  try {
    s = await api('/api/docker/containers/' + encodeURIComponent(name) + '/summary');
  } catch (e) {
    toast('Could not load container: ' + e.message, 'error');
    return;
  }
  const isCompose = !!(s.compose && s.compose.project);
  const mountsHtml = (s.mounts || []).length ? (s.mounts || []).map(m => {
    const srcPath = m.type === 'bind' ? m.source : '';
    const btn = (m.type === 'bind' && srcPath)
      ? `<button class="btn btn-small btn-secondary" onclick="openFilesAt(decodeURIComponent('${encArg(srcPath)}'))">Open in Files</button>`
      : `<span class="badge badge-gray">${esc(m.type || 'mount')}</span>`;
    return `<tr><td class="mono" style="font-size:12px">${esc(m.source || m.name || '-')}</td><td class="mono" style="font-size:12px">${esc(m.destination || '-')}</td><td>${esc(m.type || '')}${m.rw === false ? ' (ro)' : ''}</td><td class="actions-cell">${btn}</td></tr>`;
  }).join('') : '<tr><td colspan="4" class="table-empty">No mounts</td></tr>';

  const escJoin = (arr) => esc((arr || []).join('\n'));
  let configSection = '';
  if (isCompose) {
    configSection = `
      <div class="notice notice-info" style="margin-bottom:12px">This container is managed by Docker Compose.
      Edit the compose file below and click <strong>Save &amp; restart</strong>. Files live in:
      <div class="mono" style="margin-top:6px; word-break:break-all;">${esc(s.compose.working_dir || '')}</div></div>
      <label class="field"><span>docker-compose.yml</span>
        <textarea id="edit-compose-content" class="code-editor" style="min-height:260px">Loading…</textarea>
      </label>
      <div id="edit-error" class="form-error" style="display:none"></div>`;
  } else {
    configSection = `
      <div class="notice notice-info" style="margin-bottom:12px">Plain container: config changes are applied by recreating it (brief restart).
      Bind mounts &amp; named volumes keep their data. Network/privileges/devices are preserved.</div>
      <div class="form-row">
        <label class="field"><span>Image</span><input type="text" id="edit-image" value="${esc(s.image || '')}" /></label>
        <label class="field"><span>Restart policy</span>
          <select id="edit-restart">
            ${['no','unless-stopped','always','on-failure'].map(r => `<option value="${r}" ${r === (s.restart || 'no') ? 'selected' : ''}>${r}</option>`).join('')}
          </select>
        </label>
      </div>
      <label class="field"><span>Ports (one per line, host:container)</span><textarea id="edit-ports" rows="2">${escJoin(s.ports)}</textarea></label>
      <label class="field"><span>Environment (one KEY=value per line)</span><textarea id="edit-env" rows="4">${escJoin(s.env)}</textarea></label>
      <label class="field"><span>Volumes (one per line, host:container)</span><textarea id="edit-volumes" rows="2">${escJoin(s.volumes)}</textarea></label>
      <label class="field"><span>Command</span><input type="text" id="edit-cmd" value="${esc(s.cmd || '')}" /></label>
      <div id="edit-error" class="form-error" style="display:none"></div>`;
  }

  const footer = isCompose ? `
      <button class="btn btn-ghost" onclick="hideModal(true)">Close</button>
      <button class="btn btn-secondary" id="edit-save-btn" onclick="saveEditCompose('${esc(name)}', false)">Save compose</button>
      <button class="btn btn-primary" id="edit-save-restart-btn" onclick="saveEditCompose('${esc(name)}', true)">Save &amp; restart</button>`
    : `
      <button class="btn btn-ghost" onclick="hideModal(true)">Close</button>
      <button class="btn btn-primary" id="edit-save-btn" onclick="submitEditContainer('${esc(name)}')">Save &amp; recreate</button>`;

  showModal(`Edit container: ${name}`, `
    <div style="display:flex; gap:10px; flex-wrap:wrap; margin-bottom:14px;">
      <span class="badge badge-blue">${esc(s.image || 'image')}</span>
      <span class="badge badge-gray">${esc(s.status || '')}</span>
      ${isCompose ? '<span class="badge badge-green">Compose</span>' : '<span class="badge badge-yellow">Plain container</span>'}
    </div>
    ${configSection}
    <h4 class="subheading" style="margin-top:18px;">Files &amp; mounts</h4>
    <div class="table-wrap" style="border:1px solid var(--border-soft); border-radius:8px;">
      <table class="data-table compact"><thead><tr><th>Host source</th><th>Container path</th><th>Type</th><th></th></tr></thead><tbody>${mountsHtml}</tbody></table>
    </div>
    <div class="field-hint" style="margin-top:6px;">Bind mounts open in the Files tab where you can edit/create files directly. Files inside the container without a bind mount are reset when it is recreated.</div>
  `, footer, true);

  if (isCompose) {
    try {
      const comp = await api('/api/docker/containers/' + encodeURIComponent(name) + '/compose');
      const ta = $('edit-compose-content');
      if (ta) ta.value = comp.content || '';
    } catch (e) {
      const ta = $('edit-compose-content');
      if (ta) ta.value = 'Could not load compose file: ' + e.message;
    }
  }
}

async function submitEditContainer(name) {
  const err = $('edit-error');
  if (err) err.style.display = 'none';
  const split = (id) => { const el = $(id); return el ? el.value.split(/[\n,]+/).map(x => x.trim()).filter(Boolean) : []; };
  const splitEnv = (id) => { const el = $(id); return el ? el.value.split(/\n+/).map(x => x.trim()).filter(Boolean) : []; };
  const body = {
    image: $('edit-image').value.trim(),
    restart: $('edit-restart').value,
    ports: split('edit-ports'),
    env: splitEnv('edit-env'),
    volumes: split('edit-volumes'),
    cmd: $('edit-cmd').value.trim(),
  };
  if (!body.image) { if (err) { err.textContent = 'Image is required.'; err.style.display = 'block'; } return; }
  if (!confirm(`Recreate container "${name}" with the new settings?\n\nIt will restart briefly. Bind mounts and named volumes keep their data.`)) return;
  const btn = $('edit-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Recreating…'; }
  try {
    await api('/api/docker/containers/' + encodeURIComponent(name) + '/recreate', { method: 'POST', body: JSON.stringify(body) });
    toast('Container recreated: ' + name, 'success');
    hideModal(true);
    loadDocker();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Save & recreate'; }
  }
}

async function saveEditCompose(name, restart) {
  const err = $('edit-error');
  if (err) err.style.display = 'none';
  const content = $('edit-compose-content').value;
  try {
    await api('/api/docker/containers/' + encodeURIComponent(name) + '/compose', { method: 'PUT', body: JSON.stringify({ content }) });
    if (restart) {
      toast('Compose saved — restarting…');
      await api('/api/docker/containers/' + encodeURIComponent(name) + '/compose/restart', { method: 'POST' });
      toast('Container restarted from compose', 'success');
    } else {
      toast('Compose file saved', 'success');
    }
    hideModal(true);
    loadDocker();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  }
}

// ---------- VMs ----------
async function loadVMs() {
  loadVMTemplates();
  try {
    const info = await api('/api/vms/info');
    if (!info.available) {
      $('vm-unavailable').style.display = 'block';
      renderVMs([]);
      return;
    }
    $('vm-unavailable').style.display = 'none';
    $('vms-sub').textContent = info.uri ? `Connected to ${info.uri}` : 'Libvirt available';
  } catch (e) {
    $('vm-unavailable').style.display = 'block';
    $('vm-unavailable').innerHTML = `<strong>VM management error.</strong> ${esc(e.message)}`;
  }
  try {
    const data = await api('/api/vms');
    state.vms = data.vms || [];
    renderVMs(state.vms);
  } catch (e) {
    renderVMs([]);
  }
  // networks/pools (best effort)
  try {
    const nets = await api('/api/vms/networks');
    renderSimpleTable('vm-networks-table', (nets.networks||[]).map(n => [n.name, n.active, n.autostart]), 3);
  } catch { renderSimpleTable('vm-networks-table', [], 3); }
  try {
    const pools = await api('/api/vms/pools');
    renderSimpleTable('vm-pools-table', (pools.pools||[]).map(p => [p.name, p.active, p.autostart]), 3);
  } catch { renderSimpleTable('vm-pools-table', [], 3); }
}

function renderSimpleTable(id, rows, cols) {
  const tbody = $(id).querySelector('tbody');
  if (!rows.length) { tbody.innerHTML = `<tr><td colspan="${cols}" class="table-empty">None</td></tr>`; return; }
  tbody.innerHTML = rows.map(r => `<tr>${r.map(c => `<td>${esc(c ?? '-')}</td>`).join('')}</tr>`).join('');
}

function vmStateBadge(stateStr) {
  const s = (stateStr || '').toLowerCase();
  if (s.includes('running')) return '<span class="badge badge-green">Running</span>';
  if (s.includes('shut')) return '<span class="badge badge-gray">Shut off</span>';
  if (s.includes('paused')) return '<span class="badge badge-yellow">Paused</span>';
  if (s.includes('crashed')) return '<span class="badge badge-red">Crashed</span>';
  return `<span class="badge badge-gray">${esc(stateStr || 'unknown')}</span>`;
}

function renderVMs(vms) {
  const grid = $('vms-grid');
  if (!grid) return;
  if (!vms.length) {
    grid.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">▣</div>
        <h3>No virtual machines found</h3>
        <p class="muted">Create a VM from an ISO, or import an existing disk image (.qcow2/.vdi/…).</p>
        <button class="btn btn-primary" onclick="openCreateVMModal()">+ New VM</button>
      </div>`;
    return;
  }
  grid.innerHTML = vms.map(vm => {
    const name = esc(vm.name);
    const running = (vm.state || '').toLowerCase().includes('running');
    const icon = (vm.name || 'V').slice(0, 1).toUpperCase();
    return `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon">${esc(icon)}</div>
          <div>
            <h4>${name}</h4>
            <div class="app-meta mono" style="font-size:11px">${esc(vm.uuid || '')}</div>
          </div>
        </div>
        ${vmStateBadge(vm.state)}
      </div>
      <div class="app-card-info">
        <span>vCPUs: <span class="mono">${esc(vm.cpus || '-')}</span></span>
        <span>Memory: <span class="mono">${esc(vm.max_memory || vm.used_memory || '-')}</span></span>
        <span>Autostart: <span class="mono">${esc(vm.autostart || '-')}</span></span>
      </div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="openEditVM('${name}')">Edit</button>
        <button class="btn btn-small btn-ghost" onclick="makeVmTemplate('${name}')">Template</button>
        <button class="btn btn-small btn-danger" onclick="deleteVM('${name}')">Delete</button>
        ${running
          ? `<button class="btn btn-small btn-secondary" onclick="openVMConsole('${name}')">Console</button>
             <button class="btn btn-small btn-ghost" onclick="vmAction('${name}','shutdown')">Shutdown</button>
             <button class="btn btn-small btn-ghost" onclick="vmAction('${name}','reboot')">Reboot</button>
             <button class="btn btn-small btn-danger" onclick="vmAction('${name}','destroy')">Force off</button>`
          : `<button class="btn btn-small btn-secondary" onclick="vmAction('${name}','start')">Start</button>
             <button class="btn btn-small btn-ghost" onclick="vmAction('${name}','autostart')">Autostart</button>`
        }
      </div>
    </div>`;
  }).join('');
}

async function vmAction(name, action) {
  if (action === 'destroy' && !confirm(`Force power off VM "${name}"?`)) return;
  try {
    const res = await api(`/api/vms/${encodeURIComponent(name)}/action`, { method: 'POST', body: JSON.stringify({ action }) });
    toast(`VM ${name}: ${action}`, 'success');
    if ((res.warnings || []).length) toast(res.warnings.join(' '), 'error');
    loadVMs();
  } catch (e) { toast('VM action failed: ' + e.message, 'error'); }
}

async function deleteVM(name) {
  const ok = confirm(
    `Delete VM "${name}" permanently?\n\n` +
    `This stops the VM (if running), removes the VM definition, and deletes its virtual disk(s) in the libvirt pool.\n\n` +
    `Kept on purpose: your original ISO/image files in your home folder, and shared staged ISOs in the pool.\n\n` +
    `This cannot be undone.`
  );
  if (!ok) return;
  try {
    toast(`Deleting VM ${name}…`);
    const res = await api('/api/vms/' + encodeURIComponent(name) + '/delete', { method: 'POST' });
    const removed = res.removed_files || [];
    const kept = res.kept_files || [];
    const warns = res.warnings || [];
    const parts = (res.results || []).map(r => '✓ ' + r);
    if (removed.length) parts.push('', 'Removed files:', ...removed.map(f => '• ' + f));
    if (kept.length) parts.push('', 'Kept:', ...kept.map(f => '• ' + f));
    if (warns.length) parts.push('', 'Warnings:', ...warns.map(w => '⚠ ' + w));
    if (!removed.length && !kept.length) parts.push('No extra disk files were left behind.');
    showModal(`VM deleted: ${name}`, `<div class="notice ${warns.length ? 'notice-warn' : 'notice-info'}" style="white-space:pre-wrap; word-break:break-word;">${parts.map(esc).join('\n')}</div>`,
      `<button class="btn btn-primary" onclick="hideModal(true)">Done</button>`);
    toast('VM deleted: ' + name, 'success');
    loadVMs();
  } catch (e) {
    toast('Delete failed: ' + e.message, 'error');
  }
}

// ---------- VM network dropdown ----------
async function fetchNetworkData() {
  let nets = [];
  let ifaces = { interfaces: [], bridges: [] };
  try { const d = await api('/api/vms/networks'); nets = d.networks || []; } catch {}
  try { ifaces = await api('/api/vms/host-interfaces'); } catch {}
  return { nets, ifaces };
}

function networkOptionsHtml(selected, nets, ifaces) {
  const sel = selected || 'nat:default';
  const opts = [];
  const opt = (val, label) => `<option value="${esc(val)}" ${val === sel ? 'selected' : ''}>${esc(label)}</option>`;
  const natNets = [], isoNets = [];
  (nets || []).forEach(n => {
    if (!n.name) return;
    if (n.forward === 'none') isoNets.push(n); else natNets.push(n);
  });
  if (!natNets.length && !(nets || []).length) natNets.push({ name: 'default' });
  if (natNets.length) {
    opts.push('<optgroup label="NAT">');
    natNets.forEach(n => opts.push(opt(`nat:${n.name}`, `NAT — ${n.name}${n.active === 'active' ? ' (active)' : ''}`)));
    opts.push('</optgroup>');
  }
  if (isoNets.length) {
    opts.push('<optgroup label="Isolated (no LAN)">');
    isoNets.forEach(n => opts.push(opt(`isolated:${n.name}`, `Isolated — ${n.name}`)));
    opts.push('</optgroup>');
  }
  const bridges = (ifaces && ifaces.bridges) || [];
  if (bridges.length) {
    opts.push('<optgroup label="Bridge">');
    bridges.forEach(b => opts.push(opt(`bridge:${b}`, `Bridge — ${b}`)));
    opts.push('</optgroup>');
  }
  const phys = (ifaces && ifaces.interfaces) || [];
  if (phys.length) {
    opts.push('<optgroup label="Macvtap (direct LAN IP)">');
    phys.forEach(i => opts.push(opt(`macvtap:${i.name}`, `Macvtap — ${i.name}${i.mac ? ' (' + i.mac + ')' : ''}${i.up ? '' : ' (down)'}`)));
    opts.push('</optgroup>');
  }
  opts.push('<optgroup label="Other">');
  opts.push(opt('none', 'No network interface'));
  opts.push('</optgroup>');
  const html = opts.join('');
  if (sel && !html.includes(`value="${esc(sel)}"`)) {
    return `<option value="${esc(sel)}" selected>${esc(sel)}</option>` + html;
  }
  return html;
}

function currentCodedNetwork(summary) {
  const ifaces = (summary && summary.networks) || [];
  if (!ifaces.length) return 'none';
  const f = ifaces[0];
  if (f.type === 'bridge') return `bridge:${f.bridge || f.network || ''}`;
  if (f.type === 'hostdev' || f.type === 'direct') return `macvtap:${f.source || ''}`;
  if (f.type === 'network' && f.network) return `nat:${f.network}`; // refined by caller with forward mode when available
  return 'nat:default';
}

async function openEditVM(name) {
  let s = null;
  try {
    s = await api('/api/vms/' + encodeURIComponent(name) + '/summary');
  } catch (e) {
    toast('Could not load VM details: ' + e.message, 'error');
    return;
  }
  const running = (s.state || '').includes('running');
  const netData = await fetchNetworkData();
  let currentNetCoded = currentCodedNetwork(s);
  {
    const f = (s.networks || [])[0];
    if (f && f.type === 'network' && f.network) {
      const nn = netData.nets.find(x => x.name === f.network);
      if (nn && nn.forward === 'none') currentNetCoded = `isolated:${f.network}`;
    }
  }
  const netOptions = networkOptionsHtml(currentNetCoded, netData.nets, netData.ifaces);
  window._editVmNetInitial = currentNetCoded;
  const currentBootType = (s.boot_type === 'uefi') ? 'uefi' : 'bios';
  window._editVmBootTypeInitial = currentBootType;
  const mainDisk = (s.disks || []).find(d => d.device !== 'cdrom') || {};
  const diskGb = mainDisk.size_bytes ? Math.round(mainDisk.size_bytes / (1024**3) * 10) / 10 : '';
  const isoCurrent = (s.cdrom && s.cdrom.source) || '';
  showModal(`Edit VM: ${name}`, `
    <div style="display:flex; gap:10px; flex-wrap:wrap; margin-bottom:14px;">
      <span class="badge ${running ? 'badge-green' : 'badge-gray'}">${esc(s.state || '')}</span>
      <span class="badge badge-blue">${esc((s.graphics && s.graphics.type) || 'no graphics')}${s.graphics && s.graphics.port ? ':' + esc(s.graphics.port) : ''}</span>
      <span class="badge badge-blue">${esc(s.boot_type === 'uefi' ? 'UEFI' : 'BIOS')}</span>
      ${s.autostart ? '<span class="badge badge-green">autostart</span>' : ''}
    </div>
    <div class="notice notice-info" style="margin-bottom:14px">CPU/memory changes apply live (and for next boot) where possible. Rename requires the VM to be shut down. Disk can only grow here — grow the partition inside the guest afterwards.</div>
    <div class="form-row">
      <label class="field"><span>VM name ${running ? '(shut down to rename)' : ''}</span><input type="text" id="editvm-name" value="${esc(s.name || '')}" ${running ? 'disabled' : ''} /></label>
      <label class="field"><span>Autostart on boot</span>
        <select id="editvm-autostart">
          <option value="true" ${s.autostart ? 'selected' : ''}>Enabled</option>
          <option value="false" ${!s.autostart ? 'selected' : ''}>Disabled</option>
        </select>
      </label>
    </div>
    <div class="form-row">
      <label class="field"><span>Memory (MB)</span><input type="number" id="editvm-mem" value="${esc(s.memory_mb ?? '')}" min="128" /></label>
      <label class="field"><span>vCPUs</span><input type="number" id="editvm-cpus" value="${esc(s.vcpus ?? '')}" min="1" max="64" /></label>
    </div>
<label class="field"><span>Network</span>
        <select id="editvm-net">${netOptions}</select>
        <div class="field-hint">NAT = private virtual network · Bridge/macvtap = VM sits on your real LAN with its own IP (bypasses host firewall). Changing this replaces the first interface.</div></label>
    <div class="form-row">
      <label class="field"><span>Main disk size (GB)</span><input type="number" id="editvm-disk" value="${esc(diskGb)}" min="1" step="1" />
        <div class="field-hint">Current: ${mainDisk.size_bytes ? fmtBytes(mainDisk.size_bytes) : 'unknown'} (${esc(mainDisk.source || '')}) — grow only</div></label>
    </div>
        <label class="field"><span>Boot order</span>
      <select id="editvm-boot">
        <option value="cdrom,hd,network" ${(s.boot_order || []).join(',') === 'cdrom,hd,network' ? 'selected' : ''}>CD-ROM first (installing)</option>
        <option value="hd,cdrom,network" ${(s.boot_order || []).join(',') === 'hd,cdrom,network' ? 'selected' : ''}>Hard disk first (installed OS)</option>
        <option value="hd" ${(s.boot_order || []).join(',') === 'hd' ? 'selected' : ''}>Hard disk only</option>
        <option value="cdrom,hd" ${(s.boot_order || []).join(',') === 'cdrom,hd' ? 'selected' : ''}>CD-ROM, then hard disk</option>
      </select>
      <div class="field-hint">Current: ${esc((s.boot_order || []).join(' → ') || 'unknown')}. Use CD-ROM first while installing, hard disk first once Ubuntu is installed.</div></label>
    <label class="field"><span>Boot type (firmware)</span>
      <select id="editvm-boottype" ${running ? 'disabled' : ''}>
        <option value="bios" ${currentBootType === 'bios' ? 'selected' : ''}>BIOS (legacy SeaBIOS)</option>
        <option value="uefi" ${currentBootType === 'uefi' ? 'selected' : ''}>UEFI (OVMF)</option>
      </select>
      <div class="field-hint">Current: ${currentBootType === 'uefi' ? 'UEFI' : 'BIOS'}${s.machine ? ' (' + esc(s.machine) + ')' : ''}. ${running ? 'Shut the VM down to change this.' : 'UEFI is required for GPT/EFI images like Home Assistant OS (under BIOS they hang at “Booting from Hard Disk…”). BIOS is for legacy MBR installs. Changing this does not convert the installed OS between BIOS/GPT and UEFI — the guest must have been installed in the matching mode.'}</div></label>
    <label class="field"><span>ISO path (CD-ROM)</span><input type="text" id="editvm-iso" value="${esc(isoCurrent)}" />
      <div class="field-hint">Leave unchanged to keep the current ISO. Clear the field completely to eject/detach. A new path is staged automatically so the hypervisor can read it.</div></label>
    <div id="editvm-error" class="form-error" style="display:none"></div>
    <div id="editvm-result" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Close</button>
    <button class="btn btn-primary" id="editvm-save-btn" onclick="submitEditVM('${esc(name)}', ${running ? 'true' : 'false'}, '${encArg(isoCurrent)}')">Save changes</button>
  `);
}

async function submitEditVM(origName, running, isoCurrentEnc) {
  const err = $('editvm-error');
  if (err) err.style.display = 'none';
  const isoCurrent = decodeURIComponent(isoCurrentEnc || '');
  const isoVal = $('editvm-iso').value.trim();
  const body = {
    new_name: $('editvm-name').value.trim(),
    memory_mb: parseInt($('editvm-mem').value, 10) || null,
    vcpus: parseInt($('editvm-cpus').value, 10) || null,
    autostart: $('editvm-autostart').value === 'true',
    disk_gb: parseInt($('editvm-disk').value, 10) || null,
    boot_order: ($('editvm-boot').value || '').split(',').map(x => x.trim()).filter(Boolean),
    // Only send the network when the dropdown was actually changed - an
    // untouched dropdown must never re-apply (e.g. flip macvtap back to NAT).
    network: (() => { const v = $('editvm-net') ? $('editvm-net').value : null; return (v && v !== window._editVmNetInitial) ? v : null; })(),
    // Same for boot type: only send when changed (backend also requires shut-off).
    boot_type: (() => { const v = $('editvm-boottype') ? $('editvm-boottype').value : null; return (v && v !== window._editVmBootTypeInitial) ? v : null; })(),
  };
  // Only send iso changes: null = keep (handled by backend when key present but null), "" = detach
  if (isoVal === '') body.iso_path = isoCurrent ? '' : null;
  else if (isoVal !== isoCurrent) body.iso_path = isoVal;
  else body.iso_path = null;

  if (!confirm('Apply these changes to VM "' + origName + '"?' + (body.boot_type ? '\n\nBoot type will change to ' + body.boot_type.toUpperCase() + '. The VM must be shut down (it is not running now) and the guest OS must have been installed in that boot mode, otherwise it will not boot.' : ''))) return;
  const btn = $('editvm-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }
  try {
    const res = await api('/api/vms/' + encodeURIComponent(origName) + '/edit', { method: 'POST', body: JSON.stringify(body) });
    const parts = [];
    (res.results || []).forEach(r => parts.push('✓ ' + r));
    (res.warnings || []).forEach(w => parts.push('⚠ ' + w));
    const box = $('editvm-result');
    if (box && parts.length) {
      box.style.display = 'block';
      box.className = 'notice ' + ((res.warnings || []).length ? 'notice-warn' : 'notice-info');
      box.innerHTML = parts.map(esc).join('<br>');
    }
    toast('VM updated: ' + (res.name || origName), 'success');
    loadVMs();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Save changes'; }
  }
}

function openVMConsole(name) {
  // Embed noVNC via an iframe pointing to our VNC page which uses noVNC from CDN.
  // The VNC websocket is proxied by our backend at /api/vms/ws/vnc/<name>?token=...
  const token = encodeURIComponent(state.token || '');
  const url = `/static/vnc.html?name=${encodeURIComponent(name)}&token=${token}`;
  showModal(`Console: ${name}`, `
    <div style="background:#0a0f15; border:1px solid var(--border); border-radius:8px; overflow:hidden;">
      <iframe src="${url}" style="width:100%; height:70vh; border:0; display:block; background:#000;"></iframe>
    </div>
    <div class="field-hint" style="margin-top:10px">If the console is blank, make sure the VM is running and has a VNC display (graphics = VNC). For SPICE-only VMs, switch graphics to VNC.</div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal()">Close</button>
    <a class="btn btn-secondary" href="${url}" target="_blank" rel="noopener">Open in new tab</a>
  `, true);
}

async function populateVmIsos() {
  const sel = $('vm-iso-select');
  if (!sel) return;
  try {
    const d = await api('/api/vms/isos');
    const isos = d.isos || [];
    sel.innerHTML = isos.map(i => `<option value="${esc(i.path)}">${esc(i.name)} (${fmtBytes(i.size || 0)})</option>`).join('') +
      '<option value="__custom">Custom path…</option>';
    if (!isos.length) sel.value = '__custom';
  } catch (e) {
    sel.innerHTML = '<option value="__custom">Custom path…</option>';
  }
  onVmIsoSelectChange();
}

function onVmIsoSelectChange() {
  const sel = $('vm-iso-select'), wrap = $('vm-iso-custom-wrap');
  if (!sel || !wrap) return;
  wrap.style.display = sel.value === '__custom' ? '' : 'none';
}

async function openCreateVMModal() {
  // fetch os variants (best effort)
  let variants = [];
  try { const d = await api('/api/vms/os-variants'); variants = d.variants || []; } catch {}
  const options = variants.slice(0, 300).map(v => `<option value="${esc(v.id)}">${esc(v.id)} — ${esc(v.name)}</option>`).join('');
  try { const _td = await api('/api/vms/templates'); _vmTemplates = _td.templates || []; } catch {}
  const netDataCreate = await fetchNetworkData();
  const netOptionsCreate = networkOptionsHtml('nat:default', netDataCreate.nets, netDataCreate.ifaces);
  showModal('Create virtual machine', `
    <div class="form-row">
      <label class="field"><span>VM name *</span><input type="text" id="vm-name" placeholder="ubuntu-vm" /></label>
      <label class="field"><span>OS variant</span>
        <input type="text" id="vm-os" list="os-variant-list" placeholder="ubuntu24.04 / generic" value="generic" />
        <datalist id="os-variant-list">${options}</datalist>
      </label>
    </div>
    <div class="form-row">
      <label class="field"><span>Memory (MB)</span><input type="number" id="vm-mem" value="2048" min="256" /></label>
      <label class="field"><span>vCPUs</span><input type="number" id="vm-cpus" value="2" min="1" /></label>
    </div>
    <label class="field"><span>Network</span>
        <select id="vm-net">${netOptionsCreate}</select>
        <div class="field-hint">NAT for normal use. Bridged/macvtap puts the VM directly on your LAN with its own IP (bypasses host firewall). Isolated has no outside network.</div></label>
    <label class="field"><span>Boot type (firmware)</span>
      <select id="vm-boottype">
        <option value="bios" selected>BIOS (legacy SeaBIOS) — most ISO installs</option>
        <option value="uefi">UEFI (OVMF) — Home Assistant OS &amp; other GPT/appliance images</option>
      </select>
      <div class="field-hint">Match this to the image: UEFI images hang at “Booting from Hard Disk…” under BIOS. You can change it later via Edit VM → Boot type (VM must be shut down).</div></label>
    <label class="field"><span>Source</span>
      <div class="tabs" style="margin-bottom:0">
        <button type="button" class="tab active" id="vm-mode-iso-tab" onclick="setVmCreateMode('iso')">Install from ISO</button>
        <button type="button" class="tab" id="vm-mode-import-tab" onclick="setVmCreateMode('import')">Existing disk image (.qcow2 / .vdi)</button>
        <button type="button" class="tab" id="vm-mode-template-tab" onclick="setVmCreateMode('template')">From VM template</button>
      </div>
    </label>
    <div class="notice notice-info" id="vm-mode-iso-note" style="margin-bottom:14px">This uses <code>virt-install</code> and libvirt. You need an ISO image already on the server (upload it via the Files page, e.g. to <code>/home/voidserver/isos</code>). A new blank disk of the chosen size is created.</div>
    <div class="notice notice-info" id="vm-mode-import-note" style="display:none; margin-bottom:14px">Boots an existing disk image you already have. <code>.qcow2</code> / <code>.raw</code> / <code>.img</code> are copied into the libvirt pool; <code>.vdi</code> / <code>.vmdk</code> are converted to qcow2 first. Upload the image via the Files page (big-file upload popup) if it isn't on the server yet. The image must contain a bootable OS.</div>
    <div class="form-row">
      <label class="field" id="field-vm-disk"><span>New disk size (GB)</span><input type="number" id="vm-disk" value="20" min="5" /></label>
    </div>
    <div class="notice notice-info" id="vm-mode-template-note" style="display:none; margin-bottom:14px">Clone a template disk to a new full copy. Memory, vCPUs, network and boot type are pre-filled from the template (adjustable below/above).</div>
    <div id="field-vm-template-wrap" style="display:none">
      <label class="field"><span>VM template *</span><select id="vm-template-select" onchange="applyVmTemplatePreset()"><option value="">Loading templates…</option></select>
        <div class="field-hint">Templates are made from a shut-down VM via its Template button. The clone is a full disk copy (template stays untouched).</div></label>
      <label class="field"><span>Resize cloned disk to at least (GB, optional)</span><input type="number" id="vm-template-resize-gb" min="1" step="1" placeholder="Leave empty to keep template size" /></label>
    </div>
    <div id="field-vm-iso-wrap">
      <label class="field"><span>Installer ISO *</span>
        <select id="vm-iso-select" onchange="onVmIsoSelectChange()"><option value="">Loading ISO library…</option></select>
        <div class="field-hint">Found in ~/isos and other ISO folders on the server. Choose “Custom path…” to type a path anywhere.</div></label>
      <label class="field" id="vm-iso-custom-wrap" style="display:none"><span>Custom ISO path</span><input type="text" id="vm-iso" placeholder="/home/voidserver/isos/ubuntu.iso" /></label>
    </div>
    <div id="field-vm-image-wrap" style="display:none">
      <label class="field"><span>Disk image path on server *</span><input type="text" id="vm-image" placeholder="/home/voidserver/isos/my-vm.qcow2 or .vdi" />
        <div class="field-hint">Existing .qcow2 / .vdi / .vmdk / .img / .raw image with a bootable OS inside. It is staged into the libvirt pool (VDI/VMDK are converted to qcow2); your original file is left untouched. The image's own size is used unless you resize below.</div></label>
      <label class="field"><span>Resize disk to at least (GB, optional)</span><input type="number" id="vm-resize-gb" min="1" step="1" placeholder="Leave empty to keep image size" />
        <div class="field-hint">Grow-only: e.g. type 40 to enlarge a 20 GB image to 40 GB before first boot. Shrinking isn't supported. You can also grow it later anytime via Edit VM → Main disk size.</div></label>
    </div>
    <div id="vm-create-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal()">Cancel</button>
    <button class="btn btn-primary" id="vm-create-btn" onclick="submitCreateVM()">Create VM</button>
  `);
  setVmCreateMode('iso');
  populateVmIsos();
}

let _vmCreateMode = 'iso';
function setVmCreateMode(mode) {
  _vmCreateMode = mode;
  const isIso = mode === 'iso';
  const isTpl = mode === 'template';
  const tabIso = $('vm-mode-iso-tab'); if (tabIso) tabIso.classList.toggle('active', isIso);
  const tabImp = $('vm-mode-import-tab'); if (tabImp) tabImp.classList.toggle('active', mode === 'import');
  const tabTpl = $('vm-mode-template-tab'); if (tabTpl) tabTpl.classList.toggle('active', isTpl);
  const nIso = $('vm-mode-iso-note'); if (nIso) nIso.style.display = isIso ? '' : 'none';
  const nImp = $('vm-mode-import-note'); if (nImp) nImp.style.display = mode === 'import' ? '' : 'none';
  const nTpl = $('vm-mode-template-note'); if (nTpl) nTpl.style.display = isTpl ? '' : 'none';
  const wIso = $('field-vm-iso-wrap'); if (wIso) wIso.style.display = isIso ? '' : 'none';
  const wImg = $('field-vm-image-wrap'); if (wImg) wImg.style.display = mode === 'import' ? '' : 'none';
  const wTpl = $('field-vm-template-wrap'); if (wTpl) wTpl.style.display = isTpl ? '' : 'none';
  const fd = $('field-vm-disk'); if (fd) fd.style.display = isIso ? '' : 'none';
  if (isTpl) {
    const sel = $('vm-template-select');
    if (sel) {
      sel.innerHTML = _vmTemplates.length
        ? _vmTemplates.map(tp => `<option value="${esc(tp.slug)}">${esc(tp.name)} (${esc(tp.source_vm || '')}${tp.size_bytes ? ', ' + fmtBytes(tp.size_bytes) : ''})</option>`).join('')
        : '<option value="">No VM templates yet — shut a VM down and use its Template button</option>';
      applyVmTemplatePreset();
    }
  }
}

async function submitCreateVM() {
  const err = $('vm-create-error');
  err.style.display = 'none';
  const mode = _vmCreateMode || 'iso';
  const body = {
    name: $('vm-name').value.trim(),
    memory_mb: parseInt($('vm-mem').value, 10) || 2048,
    vcpus: parseInt($('vm-cpus').value, 10) || 2,
    disk_gb: parseInt($('vm-disk').value, 10) || 20,
    mode,
    os_variant: $('vm-os').value.trim() || 'generic',
    boot_type: ($('vm-boottype') && $('vm-boottype').value) || 'bios',
    network: $('vm-net').value || 'nat:default',
    graphics: 'vnc,listen=0.0.0.0',
  };
  if (mode === 'template') {
    body.template_slug = $('vm-template-select').value;
    body.iso_path = null;
    body.disk_image_path = null;
    const trg = parseInt($('vm-template-resize-gb').value, 10);
    body.target_disk_gb = trg > 0 ? trg : null;
  } else if (mode === 'import') {
    body.disk_image_path = $('vm-image').value.trim();
    body.iso_path = null;
    const rg = parseInt($('vm-resize-gb').value, 10);
    body.target_disk_gb = rg > 0 ? rg : null;
  } else {
    { const _s = $('vm-iso-select'); body.iso_path = (_s && _s.value && _s.value !== '__custom') ? _s.value : $('vm-iso').value.trim(); }
    body.disk_image_path = null;
  }
  if (!body.name) { err.textContent = 'VM name is required.'; err.style.display = 'block'; return; }
  if (mode === 'import' && !body.disk_image_path) { err.textContent = 'Disk image path is required (e.g. /home/voidserver/isos/my-vm.qcow2).'; err.style.display = 'block'; return; }
  if (mode === 'template' && !body.template_slug) { err.textContent = 'Pick a VM template first (create one from a shut-down VM).'; err.style.display = 'block'; return; }
  if (mode === 'iso' && !body.iso_path) { err.textContent = 'ISO path is required.'; err.style.display = 'block'; return; }
  const btn = $('vm-create-btn');
  btn.disabled = true; btn.textContent = mode === 'import' ? 'Importing disk…' : 'Creating...';
  try {
    await api('/api/vms/create', { method: 'POST', body: JSON.stringify(body) });
    toast(mode === 'import' ? 'VM created from disk image' : 'VM creation started', 'success');
    hideModal(true);
    loadVMs();
  } catch (e) {
    err.textContent = e.message;
    err.style.display = 'block';
  } finally {
    btn.disabled = false; btn.textContent = 'Create VM';
  }
}


// ---------- VPN (WG-Easy, native management via its API) ----------
let _vpnPort = 51821;

function _vpnShow(id, show) { const el = $(id); if (el) el.style.display = show ? '' : 'none'; }

async function loadVPN() {
  const status = $('vpn-status');
  if (!status) return;
  let st;
  try {
    st = (await api('/api/vpn/status')).status;
  } catch (e) {
    status.className = 'notice notice-warn'; status.style.marginBottom = '14px';
    status.textContent = 'Could not load VPN status: ' + e.message;
    return;
  }
  _vpnPort = st.port || 51821;
  const url = `http://${location.hostname}:${_vpnPort}/`;
  const openBtn = $('vpn-open-btn');
  if (openBtn) {
    openBtn.href = url;
    openBtn.style.display = st.installed && st.running ? '' : 'none';
  }
  _vpnShow('vpn-not-installed', false);
  _vpnShow('vpn-setup-panel', false);
  _vpnShow('vpn-creds-panel', false);
  _vpnShow('vpn-clients-panel', false);
  status.className = 'muted'; status.style.marginBottom = '14px'; status.style.fontSize = '13px';

  if (!st.installed) {
    status.className = 'notice notice-warn';
    status.innerHTML = '<strong>WG-Easy is not installed.</strong> Create it below (or in New app → Docker tab) and manage WireGuard clients right here.';
    _vpnShow('vpn-not-installed', true);
    return;
  }
  if (!st.running) {
    status.className = 'notice notice-warn';
    status.innerHTML = `<strong>WG-Easy is ${esc(st.status || 'stopped')}</strong> — start the “${esc(st.display_name || st.app_name)}” app on the Apps page, then Refresh.`;
    return;
  }
  if (!st.authenticated) {
    status.className = 'notice notice-warn';
    if (st.setup_pending) {
      status.innerHTML = '<strong>WG-Easy setup not finished yet.</strong> Create the admin user below — no embedded page needed, and it works behind any reverse proxy.';
      _vpnShow('vpn-setup-panel', true);
      const hostEl = $('vpn-setup-host');
      if (hostEl && !hostEl.value.trim()) hostEl.value = st.lan_host || location.hostname;
      return;
    }
    status.innerHTML = st.has_credentials
      ? '<strong>Saved WG-Easy credentials were rejected.</strong> Re-enter the admin username/password below (API access requires WG-Easy 2FA to be disabled).'
      : '<strong>WG-Easy is running but not connected.</strong> Save its admin credentials below to manage clients natively on this page — no embedded WG-Easy page is loaded anymore.';
    _vpnShow('vpn-creds-panel', true);
    const hint = $('vpn-creds-hint');
    if (hint) hint.textContent = st.has_credentials ? 'A credential set is saved but was rejected — saving again replaces it.' : 'Nothing saved yet.';
    return;
  }
  status.innerHTML = `<strong>Connected to WG-Easy</strong> (app “${esc(st.display_name || st.app_name)}”, port ${esc(st.port)}) — clients below are managed natively; WireGuard listens on UDP 51820.`;
  _vpnShow('vpn-clients-panel', true);
  loadVpnClients();
}

async function submitVpnSetup() {
  const username = $('vpn-setup-username').value.trim();
  const password = $('vpn-setup-password').value;
  const confirm = $('vpn-setup-password2').value;
  const host = $('vpn-setup-host').value.trim();
  if (!username || !password) { toast('Enter username and password', 'error'); return; }
  if (password !== confirm) { toast('Passwords do not match', 'error'); return; }
  if (!host) { toast('Endpoint host is required (the IP/domain clients use to reach this server)', 'error'); return; }
  try {
    await api('/api/vpn/setup', { method: 'POST', body: JSON.stringify({ username, password, confirm_password: confirm, host, port: 51820 }) });
    $('vpn-setup-password').value = ''; $('vpn-setup-password2').value = '';
    toast('WG-Easy setup finished and connected', 'success');
    loadVPN();
  } catch (e) { toast('Setup failed: ' + e.message, 'error'); }
}

function openForgotModal() {
  showModal('Forgot password', `
    <p class="muted" style="margin-top:0">Enter your panel username. If it exists, a one-time temporary password is generated and printed to the panel service log on the server — you must be able to read the server log (SSH/sudo) to recover access:</p>
    <p class="mono" style="font-size:12px">sudo journalctl -u server-panel | grep 'Temporary password'</p>
    <p class="muted">Sign in with the temporary password (you will be forced to change it immediately). Requests are throttled to once per minute.</p>
    <label class="field"><span>Username</span><input type="text" id="forgot-username" value="${esc(($('login-username') || {}).value || '')}" /></label>
    <div id="forgot-result" class="field-hint" style="margin-top:6px"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" onclick="submitForgot()">Generate temporary password</button>
  `);
  setTimeout(() => { const el = $('forgot-username'); if (el) el.focus(); }, 50);
}

async function submitForgot() {
  const username = $('forgot-username').value.trim();
  const out = $('forgot-result');
  if (!username) { toast('Enter your username', 'error'); return; }
  try {
    const res = await api('/api/auth/forgot-password', { method: 'POST', body: JSON.stringify({ username }) });
    if (out) out.textContent = res.message || 'Done — check the service log.';
    toast('Temporary password written to the service log (if the user exists)', 'success');
  } catch (e) { if (out) out.textContent = e.message; }
}

async function saveUsername() {
  const new_username = $('account-new-username').value.trim();
  const current_password = $('account-password').value;
  if (!new_username || !current_password) { toast('Enter a new username and your current password', 'error'); return; }
  try {
    const res = await api('/api/auth/username', { method: 'POST', body: JSON.stringify({ current_password, new_username }) });
    if (res.token) { state.token = res.token; localStorage.setItem('panel_token', res.token); }
    if (state.user) state.user.username = res.username;
    const un = $('user-name'), av = $('user-avatar');
    if (un) un.textContent = res.username;
    if (av) av.textContent = (res.username || 'A').slice(0, 1).toUpperCase();
    $('account-password').value = '';
    toast('Username changed to ' + res.username, 'success');
    loadSettingsPage();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function createBackup() {
  const btn = $('backup-create-btn');
  const label = $('backup-label').value.trim();
  const body = {
    label,
    include_apps: $('backup-inc-apps').checked,
    include_vms: $('backup-inc-vms').checked,
    include_config: $('backup-inc-config').checked,
  };
  if (btn) { btn.disabled = true; btn.textContent = 'Creating…'; }
  try {
    const m = await api('/api/backups', { method: 'POST', body: JSON.stringify(body) });
    const MB = Math.round((m.size_bytes || 0) / 1048576 * 10) / 10;
    toast(`Backup created: ${m.name} (${MB} MB)`, 'success');
    if ((m.skipped_vms_running || []).length) toast('Skipped running VMs: ' + m.skipped_vms_running.join(', ') + ' — shut them off to include their disks', 'warn');
    if ((m.warnings || []).length) toast(m.warnings.join(' '), 'error');
    loadBackups();
  } catch (e) { toast('Backup failed: ' + e.message, 'error'); }
  finally { if (btn) { btn.disabled = false; btn.textContent = 'Create backup now'; } }
}

async function loadBackups() {
  const st = $('backup-status');
  try {
    const d = await api('/api/backups');
    const list = d.backups || [];
    if (st) st.textContent = list.length ? `${list.length} backup(s) in data/backups/` : 'No backups yet — create your first one above.';
    const tbody = document.querySelector('#backups-table tbody');
    if (!tbody) return;
    tbody.innerHTML = list.length ? list.map(b => `
      <tr>
        <td><div style="font-weight:500">${esc(b.name)}</div>${b.label ? `<div class="muted" style="font-size:11px">${esc(b.label)}</div>` : ''}</td>
        <td class="muted">${b.created_at ? esc(new Date(b.created_at).toLocaleString()) : '-'}</td>
        <td>${esc(fmtBytes(b.size_bytes || 0))}</td>
        <td class="muted" style="font-size:12px">apps: ${esc((b.apps || []).join(', ') || '—')}<br/>vms: ${esc((b.vms || []).map(v => v.name || v).join(', ') || '—')}${(b.skipped_vms_running || []).length ? `<br/>skipped (running): ${esc(b.skipped_vms_running.join(', '))}` : ''}</td>
        <td class="actions-cell">
          <button class="btn btn-small btn-secondary" onclick="restoreBackup('${esc(b.name)}')">Restore</button>
          <button class="btn btn-small btn-danger" onclick="deleteBackup('${esc(b.name)}')">Delete</button>
        </td>
      </tr>`).join('') : '<tr><td colspan="5" class="table-empty">No backups yet.</td></tr>';
  } catch (e) {
    if (st) st.textContent = 'Could not load backups: ' + e.message;
  }
}

async function restoreBackup(name) {
  if (!confirm(`Restore backup "${name}"?\n\nApps and panel config will be replaced (a pre-restore safety backup is created first). Running apps get restarted; VMs must be shut off to restore their disks.`)) return;
  try {
    const res = await api(`/api/backups/${encodeURIComponent(name)}/restore`, { method: 'POST', body: JSON.stringify({ restore_apps: true, restore_vms: true, restore_config: true }) });
    toast('Restore finished', 'success');
    if ((res.warnings || []).length) toast(res.warnings.join(' '), 'error');
    if ((res.results || []).length) toast(res.results.join(' · '), 'success');
    loadBackups();
    setTimeout(() => location.reload(), 3000);
  } catch (e) { toast('Restore failed: ' + e.message, 'error'); }
}

async function deleteBackup(name) {
  if (!confirm(`Delete backup "${name}"? This cannot be undone.`)) return;
  try {
    await api(`/api/backups/${encodeURIComponent(name)}`, { method: 'DELETE', body: '{}' });
    toast('Backup deleted', 'success');
    loadBackups();
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

async function saveVpnCredentials() {
  const username = $('vpn-username').value.trim();
  const password = $('vpn-password').value;
  if (!username || !password) { toast('Enter username and password', 'error'); return; }
  try {
    await api('/api/vpn/credentials', { method: 'POST', body: JSON.stringify({ username, password }) });
    $('vpn-password').value = '';
    toast('Connected to WG-Easy', 'success');
    loadVPN();
  } catch (e) { toast('Connect failed: ' + e.message, 'error'); }
}

async function clearVpnCredentials() {
  try {
    await api('/api/vpn/credentials', { method: 'DELETE', body: '{}' });
    $('vpn-username').value = ''; $('vpn-password').value = '';
    toast('Saved WG-Easy credentials forgotten', 'success');
    loadVPN();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

function vpnClientCard(c) {
  const icon = (c.name || 'C').slice(0, 1).toUpperCase();
  const when = c.latestHandshakeAt ? new Date(c.latestHandshakeAt).toLocaleString() : 'never';
  return `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon">${esc(icon)}</div>
          <div>
            <h4>${esc(c.name || '-')}</h4>
            <div class="app-meta mono" style="font-size:11px">${esc(c.ipv4Address || '-')}</div>
          </div>
        </div>
        <span class="badge ${c.enabled ? 'badge-green' : 'badge-gray'}">${c.enabled ? 'Enabled' : 'Disabled'}</span>
      </div>
      <div class="app-card-desc">Endpoint: ${esc(c.endpoint || 'not connected')}<br/>Last handshake: ${esc(when)}</div>
      <div class="app-card-info">
        <span>↓ <span class="mono">${esc(fmtBytes(c.transferRx || 0))}</span></span>
        <span>↑ <span class="mono">${esc(fmtBytes(c.transferTx || 0))}</span></span>
        ${c.ipv6Address ? `<span class="mono" style="font-size:11px">${esc(c.ipv6Address)}</span>` : ''}
      </div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="downloadVpnConfig(${c.id}, '${esc(c.name || 'client')}')">Download config</button>
        <button class="btn btn-small btn-ghost" onclick="showVpnQr(${c.id}, '${esc(c.name || 'client')}')">QR code</button>
        <button class="btn btn-small btn-ghost" onclick="toggleVpnClient(${c.id}, ${!c.enabled})">${c.enabled ? 'Disable' : 'Enable'}</button>
        <button class="btn btn-small btn-danger" onclick="deleteVpnClient(${c.id}, '${esc(c.name || 'client')}')">Delete</button>
      </div>
    </div>`;
}

async function loadVpnClients() {
  const grid = $('vpn-clients-grid');
  try {
    const d = await api('/api/vpn/clients');
    const clients = d.clients || [];
    $('vpn-clients-sub').textContent = `${clients.filter(c => c.enabled).length} enabled · ${clients.length} total`;
    grid.innerHTML = clients.length ? clients.map(vpnClientCard).join('') : `
      <div class="empty-state">
        <div class="empty-icon">🔒</div>
        <h3>No WireGuard clients yet</h3>
        <p class="muted">Create one above, then download its config or scan its QR code on your device.</p>
      </div>`;
  } catch (e) {
    grid.innerHTML = `<div class="empty-state"><h3>Could not load clients</h3><p class="muted">${esc(e.message)}</p></div>`;
  }
}

async function createVpnClient() {
  const name = $('vpn-new-client').value.trim();
  if (!name) { toast('Enter a client name', 'error'); return; }
  try {
    await api('/api/vpn/clients', { method: 'POST', body: JSON.stringify({ name }) });
    $('vpn-new-client').value = '';
    toast('Client created: ' + name, 'success');
    loadVpnClients();
  } catch (e) { toast('Create failed: ' + e.message, 'error'); }
}

async function toggleVpnClient(id, enabled) {
  try {
    await api(`/api/vpn/clients/${id}/enabled`, { method: 'POST', body: JSON.stringify({ enabled }) });
    loadVpnClients();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function deleteVpnClient(id, name) {
  if (!confirm(`Delete WireGuard client "${name}"? Its config/keys will stop working.`)) return;
  try {
    await api(`/api/vpn/clients/${id}`, { method: 'DELETE', body: '{}' });
    toast('Client deleted', 'success');
    loadVpnClients();
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

async function _vpnBlob(path) {
  const res = await fetch(path, { headers: state.token ? { 'Authorization': 'Bearer ' + state.token } : {} });
  if (!res.ok) throw new Error('Request failed (' + res.status + ')');
  return await res.blob();
}

async function downloadVpnConfig(id, name) {
  try {
    const blob = await _vpnBlob(`/api/vpn/clients/${id}/configuration`);
    let fname = String(name || 'wg-client').trim().replace(/\.conf$/i, '').replace(/[^a-zA-Z0-9_-]+/g, '-').replace(/^-+|-+$/g, '');
    if (!fname) fname = 'wg-client';
    fname += '.conf';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  } catch (e) { toast('Download failed: ' + e.message, 'error'); }
}

async function showVpnQr(id, name) {
  try {
    const blob = await _vpnBlob(`/api/vpn/clients/${id}/qrcode.svg`);
    const url = URL.createObjectURL(blob);
    showModal(`QR code: ${name}`, `<div style="text-align:center"><img src="${url}" alt="WireGuard QR code for ${esc(name)}" style="width:min(300px,100%);background:#fff;border-radius:4px" /><div class="field-hint">Scan with your WireGuard app to import this client.</div></div>`,
      `<button class="btn btn-primary" onclick="hideModal(true)">Done</button>`);
  } catch (e) { toast('QR code failed: ' + e.message, 'error'); }
}

async function createWgApp() {
  if (!confirm('Create and start the WG-Easy VPN app now?\n\nWeb panel on port 51821, WireGuard on UDP 51820. You will complete the WG-Easy setup wizard on this page, then connect it here to manage clients natively.')) return;
  try {
    const existing = (await api('/api/apps')).apps.find(a => a.template === 'wg-easy');
    if (!existing) {
      await api('/api/apps', { method: 'POST', body: JSON.stringify({ name: 'wg-easy', kind: 'docker', template: 'wg-easy', port: 51821 }) });
    }
    await api(`/api/apps/${encodeURIComponent((existing && existing.name) || 'wg-easy')}/action`, { method: 'POST', body: JSON.stringify({ action: 'up' }) });
    toast('WG-Easy created and starting', 'success');
    setTimeout(loadVPN, 4000);
  } catch (e) { toast('Failed to create WG-Easy: ' + e.message, 'error'); }
}

// ---------- Proxy (Traefik) ----------
let _proxyHosts = [];

function traefikStatusText(status) {
  const t = (status && status.traefik) || {};
  const tText = t.mode === 'docker' ? `running (container ${esc(t.container || 'traefik-proxy')})`
    : t.mode === 'installed' ? `app installed but not running — start the <code>${esc((t.app_dir || '').split('/').pop() || 'traefik')}</code> app on the Apps page`
    : 'not installed — base installs ship without the proxy manager; enable it here or on the Apps page (Traefik Proxy template)' +
      ` <button class="btn btn-small btn-primary" onclick="createTraefikApp()">Create &amp; start Traefik</button>`;
  return `<strong>Traefik:</strong> ${tText}` +
    (status.settings && status.settings.cloudflare_token_set ? ' · Cloudflare DNS-01 token saved' : ' · no Cloudflare token yet (HTTP challenge fallback)') +
    (status.settings && status.settings.acme_email_set ? '' : ' · no ACME email yet');
}

async function loadProxy() {
  let status = null;
  try {
    status = await api('/api/proxy/status');
  } catch (e) {
    $('proxy-status').innerHTML = '<strong>Could not load proxy status:</strong> ' + esc(e.message);
  }
  if (status) {
    const t = status.traefik || {};
    $('proxy-status').className = 'muted';
    $('proxy-status').style.marginBottom = '14px';
    $('proxy-status').style.fontSize = '13px';
    $('proxy-status').innerHTML = traefikStatusText(status);
  }
  try {
    const data = await api('/api/proxy/hosts');
    _proxyHosts = data.hosts || [];
  } catch { _proxyHosts = []; }
  $('proxy-sub').textContent = _proxyHosts.length + ' host(s)';
  renderProxyHosts(_proxyHosts);
}

// ---------- Settings (one-time / set-and-forget) ----------
let _lastUpdateResult = null;
let _lastBannerFetch = 0;

function renderUpdateBanner(st) {
  const banner = $('update-banner');
  if (!banner || !st || !st.last_result) return;
  _lastUpdateResult = st.last_result;
  const r = st.last_result;
  const sha = (r.git && r.git.origin_sha) || '';
  const dismissed = localStorage.getItem('panel.update.dismissed_sha') || '';
  if (!r.update_available || (sha && dismissed === sha)) { banner.style.display = 'none'; return; }
  const txt = $('update-banner-text');
  if (txt) txt.innerHTML = `<strong>Update available</strong> — current v${esc(r.current_version)}` +
    (r.latest_version ? `, latest v${esc(r.latest_version)}` : '') +
    (r.git && r.git.behind ? ` (${r.git.behind} commit(s) behind)` : '') +
    (r.requires_sudo ? ' · this update changes installer/system settings and needs your sudo password' : '');
  banner.style.display = 'flex';
}

async function loadUpdateBanner(force) {
  const now = Date.now();
  if (!force && now - _lastBannerFetch < 3600000) return;
  _lastBannerFetch = now;
  try {
    const d = await api('/api/settings/updates');
    renderUpdateBanner(d.status);
  } catch (e) { /* banner is best-effort */ }
}

function dismissUpdateBanner() {
  const sha = (_lastUpdateResult && _lastUpdateResult.git && _lastUpdateResult.git.origin_sha) || '';
  if (sha) localStorage.setItem('panel.update.dismissed_sha', sha);
  const b = $('update-banner'); if (b) b.style.display = 'none';
}

function renderUpdateStatus(st) {
  if (!st) return;
  _lastUpdateResult = st.last_result || _lastUpdateResult;
  renderUpdateBanner(st);
  const tg = $('auto-update-toggle'); if (tg) tg.checked = !!st.auto_update;
  const box = $('updates-status'), det = $('updates-detail'), btn = $('updates-apply-btn');
  if (!box) return;
  const r = st.last_result;
  const fmtT = ts => ts ? new Date(ts * 1000).toLocaleString() : 'never';
  if (!r) {
    box.innerHTML = `<strong>Current version:</strong> ${esc(st.current_version)} — no update check yet.`;
    det.textContent = st.is_git_repo ? '' : 'Not a git checkout: update manually with git pull && sudo ./install.sh --update.';
    if (btn) btn.style.display = 'none';
    return;
  }
  const latest = r.latest_version ? 'v' + r.latest_version : 'unknown';
  if (r.update_available) {
    box.className = 'notice notice-warn'; box.style.marginBottom = '14px';
    box.innerHTML = `<strong>Update available:</strong> current v${esc(r.current_version)} → latest ${esc(latest)}` +
      (r.git && r.git.behind ? ` (${r.git.behind} commit(s) behind origin/main)` : '') + ` — click Update now.`;
    if (btn) btn.style.display = '';
  } else {
    box.className = 'notice notice-info'; box.style.marginBottom = '14px';
    box.innerHTML = `<strong>Up to date:</strong> v${esc(r.current_version)} is the latest version${r.latest_version ? ' (latest release v' + esc(r.latest_version) + ')' : ''}.`;
    if (btn) btn.style.display = 'none';
  }
  det.textContent = `Last checked: ${fmtT(r.checked_at)}` +
    (r.published_at ? ` · latest release published ${r.published_at}` : '') +
    (r.git && r.git.is_repo ? ` · git: ${r.git.behind ?? 0} behind, ${r.git.ahead ?? 0} ahead of origin/main` : ' · not a git checkout') +
    (r.error ? ` · ${r.error}` : '');
}

async function loadUpdateStatus() {
  try {
    const d = await api('/api/settings/updates');
    renderUpdateStatus(d.status);
  } catch (e) {
    const b = $('updates-status'); if (b) b.textContent = 'Could not load update status: ' + e.message;
  }
}

async function checkUpdates() {
  const btn = $('updates-check-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Checking…'; }
  try {
    const d = await api('/api/settings/updates/check', { method: 'POST', body: '{}' });
    renderUpdateStatus({ current_version: d.result.current_version, auto_update: d.result.auto_update, last_result: d.result, is_git_repo: (d.result.git || {}).is_repo });
    toast(d.result.update_available ? 'Update available!' : 'You are up to date', d.result.update_available ? 'warn' : 'success');
  } catch (e) { toast('Update check failed: ' + e.message, 'error'); }
  finally { if (btn) { btn.disabled = false; btn.textContent = 'Check for updates'; } }
}

function openUpdatePasswordModal() {
  showModal('Sudo password required', `
    <div class="notice notice-warn" style="margin-bottom:14px">This update changes installer/system settings (systemd unit / sudoers), so it must run <code>sudo ./install.sh --skip-apt</code>. Enter your server sudo password to continue — it is used once for this update and never stored.</div>
    <label class="field"><span>Sudo password</span><input type="password" id="update-sudo-password" autocomplete="current-password" placeholder="Your sudo password" /></label>
    <div id="update-pw-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" onclick="submitUpdateWithPassword()">Start update</button>
  `);
  setTimeout(() => { const el = $('update-sudo-password'); if (el) el.focus(); }, 50);
}

async function submitUpdateWithPassword() {
  const pw = $('update-sudo-password').value;
  const err = $('update-pw-error');
  if (!pw) { err.textContent = 'Enter your sudo password.'; err.style.display = 'block'; return; }
  hideModal(true);
  doApplyUpdate(pw, true);
}

async function doApplyUpdate(sudoPassword, viaInstaller) {
  try {
    const res = await api('/api/settings/updates/apply', { method: 'POST', body: JSON.stringify({ sudo_password: sudoPassword || undefined }) });
    if (res.needs_password) {
      toast('This update needs your sudo password for the installer changes.', 'warn');
      openUpdatePasswordModal();
      return;
    }
    toast(res.note || 'Updating…', 'success');
    setTimeout(() => location.reload(), viaInstaller ? 45000 : 20000);
  } catch (e) { toast('Update failed to start: ' + e.message, 'error'); }
}

async function startUpdate() {
  const r = _lastUpdateResult;
  if (r && r.requires_sudo) { openUpdatePasswordModal(); return; }
  if (!confirm('Update the panel now?\n\nThis pulls the latest code (git pull --ff-only), installs Python dependencies, and restarts the panel. The page will reload in a few seconds.')) return;
  doApplyUpdate(null, false);
}

async function applyUpdate() {
  startUpdate();
}

async function setAutoUpdate(enabled) {
  try {
    const d = await api('/api/settings/updates/auto', { method: 'POST', body: JSON.stringify({ enabled }) });
    toast(enabled ? 'Auto-update ON — checks daily and installs updates automatically' : 'Auto-update OFF', 'success');
    renderUpdateStatus(d.status);
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function loadSettingsPage() {
  // Panel port
  try {
    const d = await api('/api/settings');
    const s = d.settings || {};
    const inp = $('settings-panel-port');
    if (inp && document.activeElement !== inp) inp.value = s.port || '';
    $('panel-port-status').innerHTML =
      `<strong>Current panel port:</strong> ${esc(s.port)} on ${esc(s.host || '0.0.0.0')}` +
      (s.dropin_active ? ` · customised via drop-in <code>${esc(s.dropin_path)}</code>` : ' · default from the systemd unit (no drop-in)') +
      (s.saved_port && s.saved_port !== s.port ? ` · saved desired port ${esc(s.saved_port)} (applies on next restart)` : '');
  } catch (e) {
    $('panel-port-status').textContent = 'Could not load panel settings: ' + e.message;
  }
  // Traefik / HTTPS
  try {
    const status = await api('/api/proxy/status');
    const st = status.settings || {};
    $('settings-traefik-status').innerHTML = traefikStatusText(status);
    $('settings-traefik-status').className = 'notice ' + ((status.traefik || {}).mode === 'docker' ? 'notice-info' : 'notice-warn');
    $('settings-traefik-status').style.marginBottom = '14px';
    const w = $('settings-wildcard');
    if (w && document.activeElement !== w) w.value = st.wildcard_domain || '';
    $('settings-email-hint').textContent = st.acme_email_set
      ? `Saved email (${st.acme_email_hint}). Leave blank to keep it, type a new address to change it.`
      : 'No email saved yet. Enter the address Traefik should register with Let\'s Encrypt.';
    $('settings-cf-token-hint').textContent = st.cloudflare_token_set
      ? `Saved token (${st.cloudflare_token_hint}). Leave blank to keep it. Scoped token: Zone → DNS → Edit only.`
      : 'Scoped token: Zone → DNS → Edit for your zone only. Stored in data/proxy_settings.json (600), never shown again.';
  } catch (e) {
    $('settings-traefik-status').textContent = 'Could not load proxy status: ' + e.message;
  }
  loadUpdateStatus();
  try {
    const me = await api('/api/auth/me');
    const cur = $('account-current'); if (cur) cur.textContent = me.username || '';
  } catch (e) {}
  loadBackups();
}

async function savePanelPort() {
  const port = parseInt($('settings-panel-port').value, 10);
  if (!port || port < 1024 || port > 65535) { toast('Enter a port between 1024 and 65535', 'error'); return; }
  if (!confirm(`Change the panel port to ${port} and restart the panel now?\n\nYou will be disconnected; reconnect at http://<server-ip>:${port} in a few seconds.`)) return;
  try {
    const res = await api('/api/settings/port', { method: 'POST', body: JSON.stringify({ port }) });
    toast(res.note || ('Panel port set to ' + port + ' — restarting…'), 'success');
    if ((res.warnings || []).length) toast(res.warnings.join(' '), 'error');
    if (res.restart_scheduled) {
      setTimeout(() => {
        const host = location.hostname || '<server-ip>';
        location.href = `http://${host}:${port}/`;
      }, 2500);
    }
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function createTraefikApp() {
  if (!confirm('Create and start the Traefik proxy app now?\n\nIt binds ports 80/443 — stop any other proxy on those ports first. Certificates/email/token are configured in this Settings panel; hosts on the Proxy page.')) return;
  try {
    await api('/api/apps', { method: 'POST', body: JSON.stringify({ name: 'traefik-proxy', kind: 'docker', template: 'traefik-proxy' }) });
    await api('/api/apps/traefik-proxy/action', { method: 'POST', body: JSON.stringify({ action: 'up' }) });
    toast('Traefik proxy created and started', 'success');
    loadSettingsPage();
  } catch (e) { toast('Failed to create Traefik: ' + e.message, 'error'); }
}

async function saveTraefikSettings(clearToken) {
  const body = {
    backend: 'traefik',
    wildcard_domain: $('settings-wildcard').value.trim(),
  };
  // Like the Cloudflare token: blank email = keep the saved one, only send
  // it when the user actually typed a (new) address.
  const email = $('settings-acme-email').value.trim();
  if (email) body.acme_email = email;
  if (clearToken) body.clear_cloudflare_token = true;
  else {
    const tok = $('settings-cf-token').value.trim();
    if (tok) body.cloudflare_token = tok;
  }
  try {
    const res = await api('/api/proxy/settings', { method: 'POST', body: JSON.stringify(body) });
    $('settings-cf-token').value = '';
    $('settings-acme-email').value = '';
    toast('HTTPS settings saved' + (res.applied ? ' — Traefik config applied (restart the Traefik app if email/token/wildcard changed)' : ''), 'success');
    if ((res.warnings || []).length) toast(res.warnings.join(' '), 'error');
    loadSettingsPage();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

function renderProxyHosts(hosts) {
  const tbody = $('proxy-table').querySelector('tbody');
  if (!hosts.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No proxy hosts yet. Click “+ New proxy host”, e.g. home.example.com → 192.168.2.55:8123 for Home Assistant.</td></tr>';
    return;
  }
  const tlsLabel = { auto: 'Automatic HTTPS', internal: 'Automatic HTTPS (legacy internal)', off: 'Plain HTTP' };
  tbody.innerHTML = hosts.map(h => `
      <tr>
        <td><div style="font-weight:500">${esc((h.domains || []).join(', '))}</div><div class="mono muted" style="font-size:11px">${esc(h.name || '')}</div></td>
        <td class="mono">${esc(h.target || '-')}</td>
        <td>${esc(tlsLabel[h.tls_mode] || h.tls_mode || 'auto')}</td>
        <td>${h.enabled === false ? '<span class="badge badge-gray">Disabled</span>' : '<span class="badge badge-green">Enabled</span>'}</td>
        <td class="actions-cell">
          <button class="btn btn-small btn-secondary" onclick="openProxyHostModal('${esc(h.id)}')">Edit</button>
          <button class="btn btn-small btn-ghost" onclick="toggleProxyHost('${esc(h.id)}', ${h.enabled === false ? 'true' : 'false'})">${h.enabled === false ? 'Enable' : 'Disable'}</button>
          <button class="btn btn-small btn-danger" onclick="deleteProxyHost('${esc(h.id)}')">Delete</button>
        </td>
      </tr>`).join('');
}

function openProxyHostModal(id) {
  const h = id ? (_proxyHosts.find(x => x.id === id) || {}) : {};
  const isEdit = !!id;
  showModal(isEdit ? 'Edit proxy host' : 'New proxy host', `
    <label class="field"><span>Label (optional)</span><input type="text" id="proxy-name" value="${esc(h.name || '')}" placeholder="Home Assistant" />
      <div class="field-hint">Just a name for the list; defaults to the first domain.</div></label>
    <label class="field"><span>Domains / IPs *</span><input type="text" id="proxy-domains" value="${esc((h.domains || []).join(', '))}" placeholder="home.example.com, 192.168.2.55" />
      <div class="field-hint">One or more, comma/space separated. Public names need DNS pointing at this server for automatic HTTPS; bare IPs/LAN names use Internal HTTPS.</div></label>
    <label class="field"><span>Target (host:port) *</span><input type="text" id="proxy-target" value="${esc(h.target || '')}" placeholder="192.168.2.55:8123" />
      <div class="field-hint">Backend to proxy to: a VM IP, 127.0.0.1:&lt;published port&gt; for containers/host services, or 127.0.0.1:8443 for this panel.</div></label>
    <div class="form-row">
      <label class="field"><span>TLS mode</span>
        <select id="proxy-tls">
          <option value="auto" ${(h.tls_mode || 'auto') === 'auto' ? 'selected' : ''}>Automatic HTTPS (Let's Encrypt)</option>
          <option value="off" ${h.tls_mode === 'off' ? 'selected' : ''}>Plain HTTP</option>
        </select></label>
      <label class="field"><span>Enabled</span>
        <select id="proxy-enabled">
          <option value="true" ${h.enabled === false ? '' : 'selected'}>Enabled</option>
          <option value="false" ${h.enabled === false ? 'selected' : ''}>Disabled</option>
        </select></label>
      <label class="field"><span>X-Forwarded-For</span>
        <select id="proxy-strip">
          <option value="false" ${h.strip_forwarded ? '' : 'selected'}>Send real client IP</option>
          <option value="true" ${h.strip_forwarded ? 'selected' : ''}>Strip it (HAOS landing page)</option>
        </select>
        <div class="field-hint">Strip only if the backend returns 400 for forwarded headers (HAOS before onboarding).</div></label>
    </div>
    <label style="display:flex; gap:10px; align-items:center; margin:4px 0 10px;">
      <input type="checkbox" id="proxy-backend-https" ${h.backend_https ? 'checked' : ''} /> Backend itself is HTTPS (e.g. Crafty/Syncthing panel with self-signed cert — Traefik will skip verifying it)
    </label>
    <div id="proxy-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" id="proxy-save-btn" onclick="submitProxyHost(${isEdit ? "'" + id + "'" : 'null'})">${isEdit ? 'Save changes' : 'Create & apply'}</button>
  `);
}

async function submitProxyHost(id) {
  const err = $('proxy-error');
  if (err) err.style.display = 'none';
  const body = {
    name: $('proxy-name').value.trim() || null,
    domains: $('proxy-domains').value.trim(),
    target: $('proxy-target').value.trim(),
    tls_mode: $('proxy-tls').value,
    enabled: $('proxy-enabled').value === 'true',
    strip_forwarded: $('proxy-strip') ? $('proxy-strip').value === 'true' : false,
    backend_https: $('proxy-backend-https') ? $('proxy-backend-https').checked : false,
  };
  if (!body.domains || !body.target) {
    if (err) { err.textContent = 'Domains/IPs and target (host:port) are required.'; err.style.display = 'block'; }
    return;
  }
  const btn = $('proxy-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Applying…'; }
  try {
    const res = await api(id ? '/api/proxy/hosts/' + encodeURIComponent(id) + '/edit' : '/api/proxy/hosts',
      { method: 'POST', body: JSON.stringify(body) });
    toast('Proxy host ' + (id ? 'updated' : 'created') + ' — proxy reloaded', 'success');
    hideModal(true);
    loadProxy();
    if ((res.warnings || []).length) toast(res.warnings.join(' '), 'error');
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = id ? 'Save changes' : 'Create & apply'; }
  }
}

async function toggleProxyHost(id, enabled) {
  try {
    await api('/api/proxy/hosts/' + encodeURIComponent(id) + '/edit', { method: 'POST', body: JSON.stringify({ enabled }) });
    toast('Proxy host ' + (enabled ? 'enabled' : 'disabled'), 'success');
    loadProxy();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function deleteProxyHost(id) {
  const h = _proxyHosts.find(x => x.id === id);
  if (!confirm('Delete proxy host "' + ((h && h.name) || id) + '"? The domain will stop being proxied on next apply.')) return;
  try {
    await api('/api/proxy/hosts/' + encodeURIComponent(id) + '/delete', { method: 'POST', body: '{}' });
    toast('Proxy host deleted', 'success');
    loadProxy();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

// ---------- Files ----------
let currentPath = null;
const FILE_ROOT_FALLBACKS = ['/home/voidserver', '/home', '/srv', '/mnt', '/tmp', '/'];


async function initFiles() {
  try {
    let roots = [];
    try {
      const data = await api('/api/files/roots');
      roots = data.roots || [];
    } catch (e) {
      // fallback so UI still works
      roots = FILE_ROOT_FALLBACKS.map(p => ({ path: p, name: p.split('/').pop() || p }));
    }
    const sel = $('file-root-select');
    sel.innerHTML = roots.map(r => `<option value="${esc(r.path)}">${esc(r.path)}</option>`).join('');
    if (!currentPath) {
      currentPath = roots.find(r => r.path === '/home/voidserver')?.path || roots[0]?.path || '/home';
    }
    // make sure the select contains the path
    if (![...sel.options].some(o => o.value === currentPath)) {
      const opt = document.createElement('option');
      opt.value = currentPath;
      opt.textContent = currentPath;
      sel.appendChild(opt);
    }
    sel.value = currentPath;
    const ok = await loadFiles(currentPath);
    if (!ok) {
      currentPath = roots.find(r => r.path === '/home/voidserver')?.path || roots[0]?.path || '/home';
      sel.value = currentPath;
      await loadFiles(currentPath);
    }
  } catch (e) {
    toast('Failed to load files: ' + e.message, 'error');
    renderFiles([], null);
  }
}

function jumpToRoot(path) {
  loadFiles(path);
}

async function loadFiles(path) {
  if (!path) return;
  try {
    const data = await api('/api/files/list?path=' + encodeURIComponent(path));
    currentPath = data.path;
    state.currentPath = currentPath;
    const sel = $('file-root-select');
    if (sel && ![...sel.options].some(o => o.value === currentPath)) {
      // keep select usable when navigating outside listed roots
      const opt = document.createElement('option');
      opt.value = currentPath;
      opt.textContent = currentPath;
      sel.appendChild(opt);
      sel.value = currentPath;
    }
    renderBreadcrumbs(currentPath);
    renderFiles(data.items || [], data.parent);
    saveUiState({ filesPath: currentPath, page: 'files' });
    return true;
  } catch (e) {
    toast('Failed to load directory: ' + e.message, 'error');
    renderBreadcrumbs(path);
    renderFiles([], null);
    return false;
  }
}

function encArg(s) {
  return encodeURIComponent(String(s ?? '')).replace(/'/g, '%27');
}

function renderBreadcrumbs(path) {
  const parts = path.split('/').filter(Boolean);
  let acc = '';
  let html = `<a href="#" onclick="loadFiles('/'); return false;">/</a>`;
  parts.forEach((part, i) => {
    acc += '/' + part;
    const p = encArg(acc);
    html += `<span class="sep">/</span><a href="#" onclick="loadFiles(decodeURIComponent('${p}')); return false;">${esc(part)}</a>`;
  });
  $('breadcrumbs').innerHTML = html;
}

function renderFiles(items, parent) {
  const tbody = $('files-table').querySelector('tbody');
  const rows = [];
  if (parent) {
    const p = encArg(parent);
    rows.push(`
      <tr>
        <td><span class="file-name"><span class="file-icon dir">↩</span><a class="file-link" href="#" onclick="loadFiles(decodeURIComponent('${p}')); return false;">..</a></span></td>
        <td class="muted">-</td><td class="muted">-</td><td class="muted">-</td><td></td>
      </tr>`);
  }
  for (const it of items) {
    const isDir = it.is_dir;
    const icon = isDir ? '📁' : '📄';
    const p = encArg(it.path);
    const n = encArg(it.name);
    const nameHtml = isDir
      ? `<a class="file-link" href="#" onclick="loadFiles(decodeURIComponent('${p}')); return false;">${esc(it.name)}</a>`
      : `<a class="file-link" href="#" onclick="openFileEditor(decodeURIComponent('${p}')); return false;">${esc(it.name)}</a>`;
    rows.push(`
      <tr>
        <td><span class="file-name"><span class="file-icon ${isDir ? 'dir' : ''}">${icon}</span>${nameHtml}</span></td>
        <td class="mono">${isDir ? '-' : fmtBytes(it.size)}</td>
        <td class="muted">${fmtDate(it.mtime)}</td>
        <td class="mono muted" style="font-size:11px">${esc(it.mode || '')}</td>
        <td class="actions-cell">
          <div class="menu-wrap">
            <button class="menu-btn" onclick="toggleActionMenu(event)" aria-label="Actions" title="Actions">⋮</button>
            <div class="menu">
              ${!isDir ? `<button class="menu-item" onclick="closeActionMenus(); downloadFile(decodeURIComponent('${p}'))">Download</button>` : ''}
              ${!isDir ? `<button class="menu-item" onclick="closeActionMenus(); openFileEditor(decodeURIComponent('${p}'))">Edit</button>` : ''}
              <button class="menu-item" onclick="closeActionMenus(); zipPath(decodeURIComponent('${p}'), decodeURIComponent('${n}'), ${isDir ? 'true' : 'false'})">Zip</button>
              ${(!isDir && it.name.toLowerCase().endsWith('.zip')) ? `<button class="menu-item" onclick="closeActionMenus(); unzipPath(decodeURIComponent('${p}'), decodeURIComponent('${n}'))">Unzip</button>` : ''}
              <button class="menu-item" onclick="closeActionMenus(); renamePath(decodeURIComponent('${p}'), decodeURIComponent('${n}'))">Rename</button>
              <button class="menu-item" onclick="closeActionMenus(); openMoveModal(decodeURIComponent('${p}'), decodeURIComponent('${n}'))">Move…</button>
              <div class="menu-sep"></div>
              <button class="menu-item danger" onclick="closeActionMenus(); deletePath(decodeURIComponent('${p}'))">Delete</button>
            </div>
          </div>
        </td>
      </tr>`);
  }
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Empty directory</td></tr>';
    return;
  }
  tbody.innerHTML = rows.join('');
}

async function openFileEditor(path) {
  try {
    const data = await api('/api/files/read?path=' + encodeURIComponent(path));
    const name = path.split('/').pop();
    const p = encArg(path);
    showModal(`Edit: ${name}`, `
      <div class="muted" style="margin-bottom:10px; font-size:12px; word-break:break-all">${esc(path)}</div>
      ${data.truncated ? '<div class="notice notice-warn" style="margin-bottom:10px">File is large; showing first 1MB only. Saving will overwrite the file with this content.</div>' : ''}
      <textarea id="file-editor" class="code-editor">${esc(data.content || '')}</textarea>
    `, `
      <button class="btn btn-ghost" onclick="hideModal()">Cancel</button>
      <button class="btn btn-primary" onclick="saveFile(decodeURIComponent('${p}'))">Save file</button>
    `, true);
  } catch (e) {
    toast('Could not open file: ' + e.message, 'error');
  }
}

async function saveFile(path) {
  const content = $('file-editor').value;
  try {
    await api('/api/files/write', { method: 'POST', body: JSON.stringify({ path, content }) });
    toast('File saved', 'success');
    hideModal(true);
    loadFiles(currentPath);
  } catch (e) {
    toast('Save failed: ' + e.message, 'error');
  }
}

function openMkdirModal() {
  showModal('New folder', `
    <label class="field"><span>Folder name</span><input type="text" id="mkdir-name" placeholder="new-folder" /></label>
    <div id="mkdir-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal()">Cancel</button>
    <button class="btn btn-primary" onclick="submitMkdir()">Create folder</button>
  `);
}

async function submitMkdir() {
  const name = $('mkdir-name').value.trim();
  const err = $('mkdir-error');
  if (!name) { err.textContent = 'Name is required.'; err.style.display = 'block'; return; }
  const path = (currentPath.replace(/\/$/, '')) + '/' + name;
  try {
    await api('/api/files/mkdir', { method: 'POST', body: JSON.stringify({ path }) });
    toast('Folder created', 'success');
    hideModal(true);
    loadFiles(currentPath);
  } catch (e) { err.textContent = e.message; err.style.display = 'block'; }
}

async function deletePath(path) {
  if (!confirm(`Delete "${path}"?`)) return;
  try {
    await api('/api/files/delete', { method: 'POST', body: JSON.stringify({ path }) });
    toast('Deleted', 'success');
    loadFiles(currentPath);
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

async function renamePath(path, oldName) {
  const newName = prompt('New name:', oldName);
  if (!newName || newName === oldName) return;
  const parent = path.substring(0, path.lastIndexOf('/')) || '/';
  const dst = parent + '/' + newName;
  try {
    await api('/api/files/rename', { method: 'POST', body: JSON.stringify({ src: path, dst }) });
    toast('Renamed', 'success');
    loadFiles(currentPath);
  } catch (e) { toast('Rename failed: ' + e.message, 'error'); }
}

// ---------- Upload popup (chunked, for big files) ----------
const UPLOAD_CHUNK_SIZE = 256 * 1024; // 256 KB chunks: small enough for restrictive reverse proxies (body-size limits) in front of the panel
let _uploadFiles = [];
let _uploadCancelled = false;
let _activeXhr = null;
let _activeUploadId = null;

function openUploadModal() {
  _uploadFiles = [];
  _uploadCancelled = false;
  showModal('Upload files', `
    <p class="muted" style="margin-top:0">Uploading to: <code id="upload-dest">${esc(currentPath || '/')}</code></p>
    <div id="upload-dropzone" style="border:2px dashed var(--border); padding:28px 18px; text-align:center; cursor:pointer; background:var(--input);border-radius:var(--radius);">
      <div style="font-size:28px; margin-bottom:6px;">⬆</div>
      <div style="font-weight:600">Drag &amp; drop files here</div>
      <div class="muted" style="font-size:12px; margin-top:4px">or click to browse — big files are uploaded in chunks with progress</div>
      <input type="file" id="upload-input" multiple style="display:none" />
    </div>
    <div id="upload-list" style="margin-top:14px; display:flex; flex-direction:column; gap:10px;"></div>
    <div id="upload-overall-wrap" style="display:none; margin-top:16px;">
      <div style="display:flex; justify-content:space-between; font-size:12px;" class="muted">
        <span id="upload-overall-label">Overall</span><span id="upload-overall-pct">0%</span>
      </div>
      <div class="meter" style="margin-top:6px;"><div class="meter-bar" id="upload-overall-bar" style="width:0%"></div></div>
    </div>
    <div id="upload-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" id="upload-cancel-btn" onclick="cancelUploads()" style="display:none">Cancel upload</button>
    <div style="flex:1"></div>
    <button class="btn btn-ghost" onclick="hideModal(true)">Close</button>
    <button class="btn btn-primary" id="upload-start-btn" onclick="startUploads()" disabled>Start upload</button>
  `, true);

  const dz = $('upload-dropzone');
  const input = $('upload-input');
  dz.addEventListener('click', () => input.click());
  input.addEventListener('change', () => { addUploadFiles([...input.files]); input.value=''; });
  ['dragover','dragenter'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.style.borderColor = '#4f8cff'; }));
  ['dragleave','drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.style.borderColor = ''; }));
  dz.addEventListener('drop', e => { if (e.dataTransfer && e.dataTransfer.files.length) addUploadFiles([...e.dataTransfer.files]); });
  renderUploadList();
}

function addUploadFiles(files) {
  for (const f of files) _uploadFiles.push({ file: f, status: 'queued', sent: 0 });
  renderUploadList();
  const btn = $('upload-start-btn');
  if (btn) btn.disabled = !_uploadFiles.some(x => x.status === 'queued');
}

function renderUploadList() {
  const list = $('upload-list');
  if (!list) return;
  if (!_uploadFiles.length) { list.innerHTML = '<div class="muted" style="text-align:center; padding:10px 0;">No files selected yet.</div>'; return; }
  list.innerHTML = '';
  _uploadFiles.forEach((item, idx) => {
    const row = document.createElement('div');
    row.style.cssText = 'border:1px solid var(--border-soft); border-radius:10px; padding:12px 14px; background:var(--input);border-radius:var(--radius);';
    const pct = item.file.size ? Math.min(100, Math.round((item.sent / item.file.size) * 100)) : 0;
    row.innerHTML = `
      <div style="display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap;">
        <span style="font-weight:600; word-break:break-all;">${esc(item.file.name)}</span>
        <span class="muted" style="font-size:12px;">${esc(item.status)}${item.status==='done' ? ' ✓' : ''}</span>
      </div>
      <div class="muted" style="font-size:12px; margin-top:3px;">${fmtBytes(item.file.size)} &nbsp;·&nbsp; <span id="up-sent-${idx}">${fmtBytes(item.sent)}</span> sent (${pct}%)</div>
      <div class="meter" style="margin-top:8px;"><div class="meter-bar" id="up-bar-${idx}" style="width:${pct}%"></div></div>`;
    list.appendChild(row);
  });
  updateUploadOverall();
}

function updateUploadOverall() {
  const wrap = $('upload-overall-wrap');
  if (!wrap || !_uploadFiles.length) return;
  wrap.style.display = 'block';
  const total = _uploadFiles.reduce((a,x) => a + x.file.size, 0);
  const sent = _uploadFiles.reduce((a,x) => a + (x.status==='done' ? x.file.size : x.sent), 0);
  const pct = total ? Math.min(100, Math.round((sent/total)*100)) : 0;
  const bar = $('upload-overall-bar'); if (bar) bar.style.width = pct + '%';
  const pctEl = $('upload-overall-pct'); if (pctEl) pctEl.textContent = pct + '%';
  const lbl = $('upload-overall-label'); if (lbl) lbl.textContent = `${fmtBytes(sent)} of ${fmtBytes(total)}`;
}

function setUploadProgress(idx, sentBytes) {
  const item = _uploadFiles[idx];
  if (!item) return;
  item.sent = sentBytes;
  const bar = document.getElementById('up-bar-' + idx);
  const pct = item.file.size ? Math.min(100, (sentBytes/item.file.size)*100) : 0;
  if (bar) bar.style.width = pct + '%';
  const s = document.getElementById('up-sent-' + idx);
  if (s) s.textContent = fmtBytes(sentBytes);
  updateUploadOverall();
}

function uploadChunkXHR(uploadId, index, blob, onProgress) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append('upload_id', uploadId);
    fd.append('index', String(index));
    fd.append('chunk', blob);
    const xhr = new XMLHttpRequest();
    _activeXhr = xhr;
    xhr.upload.addEventListener('progress', e => { if (e.lengthComputable) onProgress(e.loaded); });
    xhr.addEventListener('load', () => {
      _activeXhr = null;
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else {
        let msg = 'Chunk upload failed (' + xhr.status + ')';
        try { const d = JSON.parse(xhr.responseText); if (d.detail) msg += ': ' + d.detail; else if (xhr.responseText) msg += ': ' + xhr.responseText.slice(0, 160); } catch { if (xhr.responseText) msg += ': ' + xhr.responseText.slice(0, 160); }
        reject(new Error(msg));
      }
    });
    xhr.addEventListener('error', () => { _activeXhr = null; reject(new Error('Network error during upload')); });
    xhr.addEventListener('abort', () => { _activeXhr = null; reject(new Error('Upload cancelled')); });
    xhr.open('POST', '/api/files/upload/chunk');
    if (state.token) xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
    xhr.send(fd);
  });
}

async function startUploads() {
  const startBtn = $('upload-start-btn');
  const cancelBtn = $('upload-cancel-btn');
  const errBox = $('upload-error');
  if (errBox) errBox.style.display = 'none';
  if (startBtn) startBtn.disabled = true;
  if (cancelBtn) cancelBtn.style.display = '';
  _uploadCancelled = false;
  let anyDone = false;
  try {
    for (let idx = 0; idx < _uploadFiles.length; idx++) {
      if (_uploadCancelled) break;
      const item = _uploadFiles[idx];
      if (item.status === 'done') continue;
      item.status = 'uploading'; renderUploadList();
      const init = await api('/api/files/upload/init', { method: 'POST', body: JSON.stringify({ path: currentPath, filename: item.file.name }) });
      _activeUploadId = init.upload_id;
      const totalChunks = Math.max(1, Math.ceil(item.file.size / UPLOAD_CHUNK_SIZE));
      for (let c = 0; c < totalChunks; c++) {
        if (_uploadCancelled) throw new Error('Upload cancelled');
        const startB = c * UPLOAD_CHUNK_SIZE;
        const blob = item.file.slice(startB, startB + UPLOAD_CHUNK_SIZE);
        let attempt = 0;
        while (true) {
          try {
            await uploadChunkXHR(init.upload_id, c, blob, (loaded) => setUploadProgress(idx, startB + loaded));
            break;
          } catch (e) {
            if (_uploadCancelled || attempt >= 1) throw e;
            attempt++; await new Promise(r => setTimeout(r, 800));
          }
        }
        setUploadProgress(idx, Math.min(item.file.size, startB + blob.size));
      }
      await api('/api/files/upload/complete', { method: 'POST', body: JSON.stringify({ upload_id: init.upload_id }) });
      _activeUploadId = null;
      item.status = 'done'; item.sent = item.file.size; anyDone = true;
      renderUploadList();
    }
    if (!_uploadCancelled) {
      toast(anyDone ? 'Upload complete' : 'Nothing to upload', 'success');
      if (anyDone) loadFiles(currentPath);
    }
  } catch (e) {
    if (errBox) { errBox.textContent = e.message; errBox.style.display = 'block'; }
    toast('Upload failed: ' + e.message, 'error');
    renderUploadList();
  } finally {
    if (cancelBtn) cancelBtn.style.display = 'none';
    if (startBtn) startBtn.disabled = !_uploadFiles.some(x => x.status === 'queued' || x.status === 'error');
    _activeXhr = null;
  }
}

async function cancelUploads() {
  _uploadCancelled = true;
  try { if (_activeXhr) _activeXhr.abort(); } catch {}
  if (_activeUploadId) {
    try { await api('/api/files/upload/cancel', { method: 'POST', body: JSON.stringify({ upload_id: _activeUploadId }) }); } catch {}
    _activeUploadId = null;
  }
  _uploadFiles.forEach(x => { if (x.status === 'uploading') x.status = 'queued'; });
  renderUploadList();
  const btn = $('upload-start-btn'); if (btn) btn.disabled = !_uploadFiles.length;
  const cb = $('upload-cancel-btn'); if (cb) cb.style.display = 'none';
}

// kept for compatibility (old hidden input, no longer used by page)
async function uploadFile(input) {
  const files = input && input.files ? [...input.files] : [];
  if (files.length) { openUploadModal(); addUploadFiles(files); }
  if (input) input.value = '';
}

let _moveSrc = null;

function openMoveModal(path, name) {
  _moveSrc = path;
  showModal(`Move: ${name}`, `
    <div class="muted" style="margin-bottom:12px; font-size:12px; word-break:break-all;">${esc(path)}</div>
    <label class="field"><span>Destination folder</span>
      <input type="text" id="move-dest" value="${esc(currentPath || '/')}" />
      <div class="field-hint">Full path of the folder to move it into (the name stays the same, e.g. <span class="mono">${esc(name)}</span>). Must be inside an allowed file root. Trailing slash is optional.</div>
    </label>
    <div id="move-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" id="move-submit-btn" onclick="submitMove()">Move here</button>
  `);
  setTimeout(() => { const el = $('move-dest'); if (el) { el.focus(); el.select(); } }, 50);
}

async function submitMove() {
  const err = $('move-error');
  if (err) err.style.display = 'none';
  if (!_moveSrc) return;
  const destDir = ($('move-dest').value.trim().replace(/\/+$/, '')) || '/';
  const base = _moveSrc.split('/').filter(Boolean).pop() || _moveSrc;
  const dst = destDir + '/' + base;
  if (dst === _moveSrc) {
    if (err) { err.textContent = 'That is already its current location.'; err.style.display = 'block'; }
    return;
  }
  const btn = $('move-submit-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Moving…'; }
  try {
    await api('/api/files/rename', { method: 'POST', body: JSON.stringify({ src: _moveSrc, dst }) });
    toast(`Moved ${base} → ${destDir}`, 'success');
    hideModal(true);
    loadFiles(currentPath);
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Move here'; }
  }
}

function downloadFile(path) {
  const token = encodeURIComponent(state.token || '');
  const url = remotePath(`/api/files/download?path=${encodeURIComponent(path)}&token=${token}`);
  window.open(url, '_blank');
}

async function zipPath(path, name, isDir) {
  const defaultDest = path + '.zip';
  const dest = prompt(`Create zip for "${name}".\n\nDestination (.zip):`, defaultDest);
  if (dest === null) return;
  try {
    toast('Creating zip...');
    const res = await api('/api/files/zip', { method: 'POST', body: JSON.stringify({ path, dest: dest.trim() || null }) });
    toast('Zip created: ' + (res.name || 'archive.zip'), 'success');
    loadFiles(currentPath);
  } catch (e) {
    toast('Zip failed: ' + e.message, 'error');
  }
}

async function unzipPath(path, name) {
  const base = name.toLowerCase().endsWith('.zip') ? name.slice(0, -4) : (name + '_extracted');
  const parent = path.substring(0, path.lastIndexOf('/')) || '/';
  const defaultDest = parent + '/' + base;
  const dest = prompt(`Extract "${name}" to folder:`, defaultDest);
  if (dest === null) return;
  try {
    toast('Extracting zip...');
    const res = await api('/api/files/unzip', { method: 'POST', body: JSON.stringify({ path, dest: dest.trim() || null }) });
    toast('Extracted to: ' + (res.name || 'folder'), 'success');
    loadFiles(currentPath);
  } catch (e) {
    toast('Unzip failed: ' + e.message, 'error');
  }
}

// ---------- Services ----------
async function loadServices() {
  try {
    const data = await api('/api/system/services');
    if (!data.available) {
      $('services-sub').textContent = 'systemctl not available on this system';
      renderServices([]);
      return;
    }
    state.services = data.services || [];
    $('services-sub').textContent = `${state.services.length} services`;
    renderServices(state.services);
  } catch (e) {
    $('services-sub').textContent = 'Failed to load services';
    renderServices([]);
  }
}

function renderServices(list) {
  const tbody = $('services-table').querySelector('tbody');
  if (!list.length) { tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No services to show.</td></tr>'; return; }
  tbody.innerHTML = list.map(s => {
    const activeBadge = s.active === 'active' ? '<span class="badge badge-green">active</span>'
      : s.active === 'failed' ? '<span class="badge badge-red">failed</span>'
      : s.active === 'inactive' ? '<span class="badge badge-gray">inactive</span>'
      : `<span class="badge badge-gray">${esc(s.active)}</span>`;
    return `
      <tr>
        <td class="mono" style="font-size:12px">${esc(s.name)}</td>
        <td>${activeBadge}</td>
        <td class="muted">${esc(s.sub || '')}</td>
        <td class="muted" style="max-width:380px">${esc(s.description || '')}</td>
        <td class="actions-cell">
          <button class="btn btn-small btn-secondary" onclick="serviceAction('${esc(s.name)}','start')">Start</button>
          <button class="btn btn-small btn-ghost" onclick="serviceAction('${esc(s.name)}','restart')">Restart</button>
          <button class="btn btn-small btn-ghost" onclick="serviceAction('${esc(s.name)}','stop')">Stop</button>
        </td>
      </tr>`;
  }).join('');
}

function filterServices() {
  const q = $('service-filter').value.toLowerCase().trim();
  const filtered = state.services.filter(s =>
    !q || s.name.toLowerCase().includes(q) || (s.description || '').toLowerCase().includes(q) || (s.active || '').toLowerCase().includes(q)
  );
  renderServices(filtered);
}

async function serviceAction(name, action) {
  try {
    await api(`/api/system/services/${encodeURIComponent(name)}`, { method: 'POST', body: JSON.stringify({ action }) });
    toast(`Service ${name}: ${action}`, 'success');
    loadServices();
  } catch (e) {
    toast('Service action failed: ' + e.message, 'error');
  }
}

let _openMenu = null;
let _openMenuHome = null;

function toggleActionMenu(e) {
  e.preventDefault();
  e.stopPropagation();
  const btn = e.currentTarget;
  const menu = btn.parentElement ? btn.parentElement.querySelector('.menu') : null;
  if (!menu) return;
  const wasOpen = menu.classList.contains('open');
  closeActionMenus();
  if (wasOpen) return;

  // Portal the menu to <body> so position:fixed is relative to the viewport.
  // (Ancestors with backdrop-filter/filter would otherwise hijack fixed
  //  positioning and offset the popup - that was the old bug.)
  _openMenuHome = { parent: menu.parentNode, next: menu.nextSibling };
  document.body.appendChild(menu);
  menu.classList.add('open');
  menu.style.position = 'fixed';
  menu.style.width = '180px';
  menu.style.zIndex = '9999';
  menu.style.right = 'auto';

  const r = btn.getBoundingClientRect();
  const mw = 180;
  const mh = menu.offsetHeight || 220;
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  let left = r.right - mw;
  if (left < 8) left = 8;
  if (left + mw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - mw - 8);
  menu.style.top = top + 'px';
  menu.style.left = left + 'px';
  _openMenu = menu;
}

function closeActionMenus() {
  document.querySelectorAll('.menu.open').forEach(m => {
    m.classList.remove('open');
    m.style.position = '';
    m.style.top = '';
    m.style.left = '';
    m.style.right = '';
    m.style.width = '';
    m.style.zIndex = '';
    // put the menu back into its row placeholder
    if (_openMenuHome && m === _openMenu && _openMenuHome.parent) {
      const home = _openMenuHome;
      if (home.next && home.next.parentNode === home.parent) home.parent.insertBefore(m, home.next);
      else home.parent.appendChild(m);
    }
  });
  _openMenu = null;
  _openMenuHome = null;
}

document.addEventListener('click', () => closeActionMenus());
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeActionMenus(); });
window.addEventListener('scroll', () => closeActionMenus(), true);
window.addEventListener('resize', () => closeActionMenus());

// ---------- Firewall (UFW) ----------
// NOTE: this block was accidentally spliced out by a later menu patch
// (navigate() still called loadFirewall, leaving the page stuck on
// "Checking..."). Restored here; keep away from toggleActionMenu splices.
let _fwLan = null;
let _fwRules = [];

async function loadFirewall() {
  const stEl = $('fw-status-text');
  if (stEl) stEl.textContent = 'Loading firewall rules…';
  try {
    const s = await api('/api/firewall/status');
    _fwLan = s.lan || null;
    _fwRules = s.rules || [];
    renderFirewallStatus(s);
    renderFirewallRules();
  } catch (e) {
    if (stEl) stEl.textContent = 'Failed to load firewall status: ' + e.message;
  }
}

function renderFirewallStatus(s) {
  const txt = $('fw-status-text');
  const meta = $('fw-status-meta');
  if (txt) {
    txt.innerHTML = s.active
      ? '<span class="badge badge-green">Active</span> <span style="margin-left:8px">Firewall is protecting this host.</span>'
      : '<span class="badge badge-red">Disabled</span> <span style="margin-left:8px">Firewall is OFF — all ports are open. Enable it (SSH + panel port are auto-allowed first).</span>';
  }
  if (meta) meta.textContent = (s.defaults ? 'Defaults: ' + s.defaults : '') + (_fwLan ? ' · LAN: ' + _fwLan : '') + (s.error ? ' · WARNING: ' + s.error : '');
  const en = $('fw-enable-btn'); if (en) en.style.display = s.active ? 'none' : '';
  const dis = $('fw-disable-btn'); if (dis) dis.style.display = s.active ? '' : 'none';
  const sub = $('fw-rules-sub'); if (sub) sub.textContent = (s.rules || []).length + ' rule(s)' + (s.active ? '' : ' — inactive, rules are stored but not enforced');
}

function fwActionBadge(action) {
  const a = (action || '').toUpperCase();
  if (a === 'ALLOW') return '<span class="badge badge-green">ALLOW</span>';
  if (a === 'DENY') return '<span class="badge badge-red">DENY</span>';
  if (a === 'REJECT') return '<span class="badge badge-red">REJECT</span>';
  if (a === 'LIMIT') return '<span class="badge badge-yellow">LIMIT</span>';
  return `<span class="badge badge-gray">${esc(a)}</span>`;
}

let _fwRuleFilter = '';
function filterFirewallRules() {
  const inp = $('fw-rule-filter');
  _fwRuleFilter = inp ? inp.value.trim().toLowerCase() : '';
  renderFirewallRules();
}

function renderFirewallRules() {
  const tbodyEl = $('fw-rules-table');
  if (!tbodyEl) return;
  const tbody = tbodyEl.querySelector('tbody');
  const terms = _fwRuleFilter ? _fwRuleFilter.split(/\s+/).filter(Boolean) : [];
  const shown = terms.length
    ? _fwRules.filter(r => {
        const hay = [r.num, r.to, r.action, r.from, r.comment || '', r.direction || ''].join(' ').toLowerCase();
        return terms.every(term => hay.includes(term));
      })
    : _fwRules;
  const sub = $('fw-rules-sub');
  if (sub && terms.length) sub.textContent = `${shown.length} of ${_fwRules.length} rule(s) matching “${_fwRuleFilter}”`;
  if (!_fwRules.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="table-empty">No firewall rules. Open a port above to create one.</td></tr>';
    return;
  }
  if (!shown.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="table-empty">No rules match “${esc(_fwRuleFilter)}”. <button class="btn btn-small btn-ghost" onclick="document.querySelector('#fw-rule-filter').value='';filterFirewallRules();">Clear filter</button></td></tr>`;
    return;
  }
  tbody.innerHTML = shown.map(r => `
    <tr>
      <td class="mono">${esc(r.num)}</td>
      <td class="mono" style="font-size:12px;">${esc(r.to)} <span class="muted">(${esc((r.direction || '').toLowerCase())})</span></td>
      <td>${fwActionBadge(r.action)}</td>
      <td class="mono" style="font-size:12px;">${esc(r.from)}</td>
      <td class="muted" style="font-size:12px;">${esc(r.comment || '')}</td>
      <td class="actions-cell"><button class="btn btn-small btn-danger" onclick="deleteFirewallRule(${r.num})">Delete</button></td>
    </tr>
  `).join('');
}

async function setFirewallEnabled(enabled) {
  if (!enabled && !confirm('Disable the host firewall?\n\nAll ports will be open until you re-enable it. Rules are kept.')) return;
  try {
    await api(enabled ? '/api/firewall/enable' : '/api/firewall/disable', { method: 'POST', body: JSON.stringify({ enabled }) });
    toast(enabled ? 'Firewall enabled' : 'Firewall disabled', enabled ? 'success' : 'warn');
    loadFirewall();
  } catch (e) {
    toast('Firewall toggle failed: ' + e.message, 'error');
  }
}

function fwFromChanged() {
  const sel = $('fw-rule-fromsel').value;
  const customWrap = $('fw-rule-fromcustom-wrap');
  const commentWrap = $('fw-rule-comment-wrap');
  if (customWrap) customWrap.style.display = sel === 'custom' ? '' : 'none';
  if (commentWrap) commentWrap.style.flex = sel === 'custom' ? '' : '1';
}

async function quickPort(open) {
  const err = $('fw-quick-error');
  if (err) err.style.display = 'none';
  const port = parseInt($('fw-quick-port').value, 10);
  const protocol = $('fw-quick-proto').value;
  if (!port || port < 1 || port > 65535) {
    if (err) { err.textContent = 'Enter a valid port (1-65535).'; err.style.display = 'block'; }
    return;
  }
  try {
    await api(open ? '/api/firewall/ports/open' : '/api/firewall/ports/close', {
      method: 'POST',
      body: JSON.stringify({ port, protocol }),
    });
    toast(open ? `Port ${port}/${protocol} opened` : `Port ${port}/${protocol} closed`, 'success');
    loadFirewall();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  }
}

async function submitAddFirewallRule() {
  const err = $('fw-add-error');
  if (err) err.style.display = 'none';
  const fromSel = $('fw-rule-fromsel').value;
  let from_ip = null;
  if (fromSel === 'lan') from_ip = _fwLan || null;
  else if (fromSel === 'custom') from_ip = $('fw-rule-from').value.trim() || null;
  const body = {
    action: $('fw-rule-action').value,
    direction: $('fw-rule-direction').value,
    target: $('fw-rule-target').value.trim(),
    protocol: $('fw-rule-proto').value,
    from_ip,
    comment: $('fw-rule-comment').value.trim(),
  };
  if (!body.target) {
    if (err) { err.textContent = 'Port/target is required (e.g. 8080, 8000:8010, ssh, 53/udp).'; err.style.display = 'block'; }
    return;
  }
  const btn = $('fw-add-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Adding…'; }
  try {
    await api('/api/firewall/rules', { method: 'POST', body: JSON.stringify(body) });
    toast('Firewall rule added', 'success');
    $('fw-rule-target').value = '';
    loadFirewall();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Add rule'; }
  }
}

async function deleteFirewallRule(num) {
  if (!confirm(`Delete firewall rule #${num}?\n\nRule numbers shift after deletion; the list will refresh.`)) return;
  try {
    await api('/api/firewall/rules/' + encodeURIComponent(num), { method: 'DELETE' });
    toast('Rule #' + num + ' deleted', 'success');
    loadFirewall();
  } catch (e) {
    toast('Delete failed: ' + e.message, 'error');
  }
}


// ---------- Root Access (Dashboard) ----------
async function loadRootStatus() {
  try {
    const s = await api('/api/auth/root-status');
    renderRootStatus(s);
    return s;
  } catch (e) {
    return null;
  }
}

function renderRootStatus(s) {
  const txt = $('root-status-text');
  const meta = $('root-status-meta');
  const enBtn = $('root-enable-btn');
  const disBtn = $('root-disable-btn');
  if (!txt) return;
  if (s.elevated) {
    const when = s.expires_at ? new Date(s.expires_at).toLocaleTimeString() : '';
    txt.innerHTML = '<span class="badge badge-red">ROOT ENABLED</span> <span style="margin-left:8px">Root terminal + full filesystem browsing are unlocked.</span>';
    if (meta) meta.textContent = `Elevated as ${s.user || ''} until ${when} (auto-expires). Anything you do now can modify or delete any file on this server.`;
    if (enBtn) enBtn.style.display = 'none';
    if (disBtn) disBtn.style.display = '';
  } else {
    txt.innerHTML = '<span class="badge badge-gray">Disabled</span> <span style="margin-left:8px">Panel runs as a normal user. Enable root access with your server (sudo) password for a root shell + full filesystem.</span>';
    if (meta) meta.textContent = 'Elevation lasts 15 minutes, then auto-disables. Only enable it when you actually need root.';
    if (enBtn) enBtn.style.display = '';
    if (disBtn) disBtn.style.display = 'none';
  }
}

function openRootModal() {
  showModal('Enable root access', `
    <div class="notice notice-warn" style="margin-bottom:14px"><strong>Root power:</strong> after entering your <strong>server (sudo) password</strong> below, this panel session can open a root terminal and browse the entire filesystem for <strong>15 minutes</strong>. Only do this when you intend to make system-level changes.</div>
    <label class="field"><span>Server (sudo) password</span><input type="password" id="root-password" autocomplete="current-password" placeholder="Your sudo password for this server" /></label>
    <div id="root-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" id="root-enable-submit" onclick="submitRootEnable()">Enable root access</button>
  `);
  setTimeout(() => { const el = $('root-password'); if (el) el.focus(); }, 50);
}

async function submitRootEnable() {
  const err = $('root-error');
  const btn = $('root-enable-submit');
  if (err) err.style.display = 'none';
  const password = $('root-password').value;
  if (!password) { if (err) { err.textContent = 'Enter your server password.'; err.style.display = 'block'; } return; }
  if (btn) { btn.disabled = true; btn.textContent = 'Verifying…'; }
  try {
    const s = await api('/api/auth/root-enable', { method: 'POST', body: JSON.stringify({ password }) });
    renderRootStatus(s);
    toast('Root access enabled (15 minutes)', 'warn');
    hideModal(true);
    // If we're on the Terminal page, offer the root shell right away
    if (state.page === 'terminal') loadTerminal('root');
    if (state.page === 'files') initFiles();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Enable root access'; }
  }
}

async function disableRoot() {
  try {
    const s = await api('/api/auth/root-disable', { method: 'POST' });
    renderRootStatus(s);
    toast('Root access disabled');
    if (state.page === 'terminal') loadTerminal();
    if (state.page === 'files') initFiles();
  } catch (e) {
    toast('Could not disable root access: ' + e.message, 'error');
  }
}


// ---------- Metric history (24h chart) ----------
async function loadMetrics(force) {
  const now = Date.now();
  if (!force && state._metricsAt && (now - state._metricsAt) < 60000) return;
  state._metricsAt = now;
  try {
    const data = await api('/api/system/metrics?hours=24');
    drawMetricsChart(data.points || []);
  } catch (e) {
    const empty = $('metrics-empty');
    if (empty) empty.textContent = 'Could not load metric history: ' + e.message;
  }
}

function drawMetricsChart(points) {
  const canvas = $('metrics-chart');
  const emptyEl = $('metrics-empty');
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 800;
  const h = 180;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (!points || points.length < 2) {
    if (emptyEl) emptyEl.style.display = '';
    return;
  }
  if (emptyEl) emptyEl.style.display = 'none';
  const padL = 34, padR = 10, padT = 10, padB = 22;
  const iw = w - padL - padR, ih = h - padT - padB;
  const t0 = points[0].ts * 1000;
  const t1 = points[points.length - 1].ts * 1000;
  const span = Math.max(1, t1 - t0);
  // grid + y labels
  ctx.font = '10px JetBrains Mono, monospace';
  ctx.strokeStyle = 'rgba(139,92,246,.18)';
  ctx.fillStyle = '#8f8bb8';
  ctx.lineWidth = 1;
  [0, 25, 50, 75, 100].forEach(v => {
    const y = padT + ih - (v / 100) * ih;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + iw, y); ctx.stroke();
    ctx.fillText(String(v), 6, y + 3);
  });
  // x labels (5 ticks)
  for (let i = 0; i <= 4; i++) {
    const ts = t0 + (span * i) / 4;
    const x = padL + (iw * i) / 4;
    const d = new Date(ts);
    const lbl = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
    ctx.fillText(lbl, Math.min(Math.max(4, x - 14), w - 34), h - 6);
  }
  const series = [
    { key: 'cpu', color: '#22d3ee' },
    { key: 'mem', color: '#a78bfa' },
    { key: 'disk', color: '#f59e0b' },
  ];
  series.forEach(s => {
    ctx.beginPath();
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 1.8;
    let started = false;
    points.forEach(pt => {
      const v = pt[s.key];
      if (v === null || v === undefined) return;
      const x = padL + ((pt.ts * 1000 - t0) / span) * iw;
      const y = padT + ih - (Math.max(0, Math.min(100, v)) / 100) * ih;
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });
}

// ---------- Schedules (scheduled restarts) ----------
let _schedules = [];
const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

async function loadSchedules() {
  try {
    const data = await api('/api/schedules');
    _schedules = data.schedules || [];
    renderSchedules();
  } catch (e) {
    toast('Could not load schedules: ' + e.message, 'error');
  }
}

function renderSchedules() {
  const grid = $('schedules-grid');
  if (!grid) return;
  if (!_schedules.length) {
    grid.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">◷</div>
        <h3>No schedules yet</h3>
        <p class="muted">Example: reboot this server every Monday at 04:00, or restart your Minecraft container nightly.</p>
        <button class="btn btn-primary" onclick="openScheduleModal()">Create your first schedule</button>
      </div>`;
    return;
  }
  grid.innerHTML = _schedules.map(s => `
    <div class="app-card">
      <div class="app-card-top">
        <div class="app-card-title">
          <div class="app-icon">◷</div>
          <div>
            <h4>${esc(s.name)}</h4>
            <div class="app-meta">${esc(s.kind)} · at ${esc(s.time)} · ${esc((s.days || []).map(d => DAY_NAMES[d]).join(', '))}</div>
          </div>
        </div>
        ${s.enabled ? '<span class="badge badge-green">Enabled</span>' : '<span class="badge badge-gray">Disabled</span>'}
      </div>
      <div class="app-card-info">
        <span>${s.kind === 'host' ? 'Whole server reboot' : 'Targets: <span class="mono">' + esc((s.targets || []).join(', ')) + '</span>'}</span>
      </div>
      <div class="app-card-desc">${s.last_result ? 'Last run: ' + esc(s.last_result) : 'Not run yet'}</div>
      <div class="app-card-actions">
        <button class="btn btn-small btn-secondary" onclick="runScheduleNow('${esc(s.id)}')">Run now</button>
        <button class="btn btn-small btn-ghost" onclick="toggleSchedule('${esc(s.id)}')">${s.enabled ? 'Disable' : 'Enable'}</button>
        <button class="btn btn-small btn-ghost" onclick="openScheduleModal('${esc(s.id)}')">Edit</button>
        <button class="btn btn-small btn-danger" onclick="deleteSchedule('${esc(s.id)}', '${esc(s.name)}')">Delete</button>
      </div>
    </div>
  `).join('');
}

async function fetchScheduleTargets(kind) {
  try {
    if (kind === 'container') {
      const d = await api('/api/docker/containers?all=true');
      return (d.containers || []).map(c => (c.name || '').replace(/^\//, '')).filter(Boolean);
    }
    if (kind === 'app') {
      const d = await api('/api/apps');
      return (d.apps || []).map(a => a.name).filter(Boolean);
    }
    if (kind === 'vm') {
      const d = await api('/api/vms');
      return (d.vms || []).map(v => v.name).filter(Boolean);
    }
  } catch (e) { /* targets list best-effort */ }
  return [];
}

let _scheduleEditId = null;

async function openScheduleModal(scheduleId) {
  const existing = scheduleId ? _schedules.find(s => s.id === scheduleId) : null;
  _scheduleEditId = existing ? existing.id : null;
  const kind = existing ? existing.kind : 'host';
  showModal(existing ? `Edit schedule: ${existing.name}` : 'New schedule', `
    <div class="form-row">
      <label class="field"><span>Name</span><input type="text" id="sched-name" value="${esc(existing ? existing.name : '')}" placeholder="weekly-reboot" /></label>
      <label class="field"><span>Restart</span>
        <select id="sched-kind" onchange="renderScheduleTargets()">
          <option value="host" ${kind === 'host' ? 'selected' : ''}>Whole server (host reboot)</option>
          <option value="container" ${kind === 'container' ? 'selected' : ''}>Docker containers</option>
          <option value="app" ${kind === 'app' ? 'selected' : ''}>Apps (compose)</option>
          <option value="vm" ${kind === 'vm' ? 'selected' : ''}>Virtual machines</option>
        </select>
      </label>
    </div>
    <div id="sched-targets-wrap" class="field">
      <span>Targets</span>
      <div id="sched-targets" class="muted">Loading targets…</div>
    </div>
    <div class="form-row">
      <label class="field"><span>Time (server local)</span><input type="time" id="sched-time" value="${esc(existing ? existing.time : '04:00')}" /></label>
      <label class="field"><span>&nbsp;</span>
        <label style="display:flex; gap:10px; align-items:center; padding-top:8px;"><input type="checkbox" id="sched-enabled" ${!existing || existing.enabled ? 'checked' : ''} /> Enabled</label>
      </label>
    </div>
    <div class="field"><span>Days</span>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        ${DAY_NAMES.map((d, i) => `<label style="display:flex; gap:6px; align-items:center; border:1px solid var(--border); border-radius:8px; padding:6px 10px;"><input type="checkbox" class="sched-day" value="${i}" ${existing && existing.days && existing.days.includes(i) ? 'checked' : (!existing && i >= 1 && i <= 5 ? 'checked' : '')} />${d}</label>`).join('')}
      </div>
    </div>
    <div id="sched-error" class="form-error" style="display:none"></div>
  `, `
    <button class="btn btn-ghost" onclick="hideModal(true)">Cancel</button>
    <button class="btn btn-primary" id="sched-save-btn" onclick="submitSchedule()">${existing ? 'Save changes' : 'Create schedule'}</button>
  `);
  await renderScheduleTargets(existing ? existing.targets : []);
}

async function renderScheduleTargets(preselect) {
  const kindEl = $('sched-kind');
  const box = $('sched-targets');
  const wrap = $('sched-targets-wrap');
  if (!kindEl || !box) return;
  const kind = kindEl.value;
  const selected = preselect || [];
  if (kind === 'host') {
    box.innerHTML = '<span class="muted">Whole host reboot — no targets needed.</span>';
    if (wrap) wrap.style.display = '';
    return;
  }
  const targets = await fetchScheduleTargets(kind);
  if (!targets.length) {
    box.innerHTML = '<span class="muted">No targets found for this kind yet.</span>';
    return;
  }
  box.innerHTML = targets.map(t => `
    <label style="display:flex; gap:8px; align-items:center; padding:3px 0;">
      <input type="checkbox" class="sched-target" value="${esc(t)}" ${selected.includes(t) ? 'checked' : ''} /> <span class="mono">${esc(t)}</span>
    </label>`).join('');
}

async function submitSchedule() {
  const err = $('sched-error');
  if (err) err.style.display = 'none';
  const kind = $('sched-kind').value;
  const days = [...document.querySelectorAll('.sched-day:checked')].map(el => parseInt(el.value, 10));
  const targets = kind === 'host' ? [] : [...document.querySelectorAll('.sched-target:checked')].map(el => el.value);
  const body = {
    name: $('sched-name').value.trim() || 'schedule',
    kind,
    targets,
    days,
    time: $('sched-time').value || '04:00',
    enabled: $('sched-enabled').checked,
  };
  if (!days.length) { if (err) { err.textContent = 'Select at least one day.'; err.style.display = 'block'; } return; }
  if (kind !== 'host' && !targets.length) { if (err) { err.textContent = 'Select at least one target.'; err.style.display = 'block'; } return; }
  const btn = $('sched-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }
  try {
    if (_scheduleEditId) {
      await api('/api/schedules/' + encodeURIComponent(_scheduleEditId), { method: 'PUT', body: JSON.stringify(body) });
    } else {
      await api('/api/schedules', { method: 'POST', body: JSON.stringify(body) });
    }
    toast('Schedule saved', 'success');
    hideModal(true);
    loadSchedules();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Save changes'; }
  }
}

async function runScheduleNow(id) {
  try {
    toast('Running schedule now…');
    const res = await api('/api/schedules/' + encodeURIComponent(id) + '/run-now', { method: 'POST' });
    toast('Done: ' + (res.summary || 'ok'), 'success');
    loadSchedules();
  } catch (e) {
    toast('Run failed: ' + e.message, 'error');
  }
}

async function toggleSchedule(id) {
  const s = _schedules.find(x => x.id === id);
  if (!s) return;
  try {
    await api('/api/schedules/' + encodeURIComponent(id), { method: 'PUT', body: JSON.stringify({ ...s, enabled: !s.enabled }) });
    loadSchedules();
  } catch (e) { toast('Toggle failed: ' + e.message, 'error'); }
}

async function deleteSchedule(id, name) {
  if (!confirm(`Delete schedule "${name}"?`)) return;
  try {
    await api('/api/schedules/' + encodeURIComponent(id), { method: 'DELETE' });
    toast('Schedule deleted', 'success');
    loadSchedules();
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

// ---------- Multi-server (master/workers) ----------
async function loadServersState() {
  try {
    const s = await apiLocal('/api/servers/state');
    state.serversCache = s.servers || [];
    const sel = $('server-select');
    if (sel) {
      const enabled = (s.servers || []).filter(x => x.enabled);
      sel.style.display = s.master_enabled ? '' : 'none';
      const cur = state.remoteId || '';
      sel.innerHTML = `<option value="">This server${s.master_enabled ? ' (master)' : ''}</option>` +
        enabled.map(x => `<option value="${esc(x.id)}" ${x.id === cur ? 'selected' : ''}>${esc(x.name)}</option>`).join('');
      if (cur && !enabled.some(x => x.id === cur)) {
        state.remoteId = null;
        localStorage.removeItem('panel_remote_id');
      }
    }
    return s;
  } catch (e) {
    return null;
  }
}

function onServerSwitch(id) {
  state.remoteId = id || null;
  if (id) localStorage.setItem('panel_remote_id', id);
  else localStorage.removeItem('panel_remote_id');
  state._metricsAt = 0;
  saveUiState({ page: state.page });
  const srv = (state.serversCache || []).find(x => x.id === id);
  toast(id ? `Now managing: ${srv ? srv.name : 'remote server'}` : 'Now managing: this server');
  navigate(state.page || 'dashboard');
}

async function loadServersPage() {
  const s = await loadServersState();
  if (!s) return;
  const badge = $('servers-master-state');
  if (badge) badge.innerHTML = s.master_enabled
    ? '<span class="badge badge-green">Master mode ON</span>'
    : '<span class="badge badge-gray">Standalone (not master)</span>';
  const toggle = $('servers-master-toggle');
  if (toggle) toggle.textContent = s.master_enabled ? 'Disable master mode' : 'Enable master mode';
  const sub = $('servers-sub');
  if (sub) sub.textContent = (s.servers || []).length + ' registered — pick one in the topbar selector';
  const tbodyEl = $('servers-table');
  if (tbodyEl) {
    const tbody = tbodyEl.querySelector('tbody');
    const rows = s.servers || [];
    tbody.innerHTML = rows.length ? rows.map(x => `
      <tr>
        <td style="font-weight:500;">${esc(x.name)}</td>
        <td class="mono" style="font-size:12px;">${esc(x.base_url)}</td>
        <td>${x.enabled ? '<span class="badge badge-green">Enabled</span>' : '<span class="badge badge-gray">Disabled</span>'}</td>
        <td class="actions-cell">
          <button class="btn btn-small btn-ghost" onclick="toggleRegisteredServer('${esc(x.id)}')">${x.enabled ? 'Disable' : 'Enable'}</button>
          <button class="btn btn-small btn-danger" onclick="deleteRegisteredServer('${esc(x.id)}', '${esc(x.name)}')">Delete</button>
        </td>
      </tr>`).join('') : '<tr><td colspan="4" class="table-empty">No registered servers yet. Enable master mode, then register a worker with its URL + pairing token.</td></tr>';
  }
}

async function toggleMasterMode() {
  const s = await loadServersState();
  const next = !(s && s.master_enabled);
  try {
    await apiLocal('/api/servers/master', { method: 'POST', body: JSON.stringify({ enabled: next }) });
    toast(next ? 'Master mode enabled — register workers below' : 'Master mode disabled', 'success');
    loadServersPage();
  } catch (e) { toast('Failed: ' + e.message, 'error'); }
}

async function generatePairingToken() {
  try {
    const res = await apiLocal('/api/servers/pairing-token', { method: 'POST', body: JSON.stringify({}) });
    const out = $('pairing-token-out');
    if (out) out.value = res.token || '';
    toast('New pairing token generated (old tokens for this server are now invalid)', 'warn');
  } catch (e) { toast('Token generation failed: ' + e.message, 'error'); }
}

async function testRegisteredServer() {
  const out = $('regsrv-test-result');
  const body = {
    base_url: $('regsrv-url').value.trim(),
    token: $('regsrv-token').value.trim(),
  };
  if (out) out.textContent = 'Testing connection…';
  try {
    const res = await apiLocal('/api/servers/test', { method: 'POST', body: JSON.stringify(body) });
    if (out) out.innerHTML = '✓ Reachable — hostname: <strong>' + esc(res.hostname || '?') + '</strong>';
    return true;
  } catch (e) {
    if (out) out.textContent = '✗ ' + e.message;
    return false;
  }
}

async function submitRegisterServer() {
  const err = $('regsrv-error');
  if (err) err.style.display = 'none';
  const body = {
    name: $('regsrv-name').value.trim(),
    base_url: $('regsrv-url').value.trim(),
    token: $('regsrv-token').value.trim(),
    enabled: true,
  };
  if (!body.name || !body.base_url || !body.token) {
    if (err) { err.textContent = 'Name, base URL and pairing token are all required.'; err.style.display = 'block'; }
    return;
  }
  try {
    await apiLocal('/api/servers', { method: 'POST', body: JSON.stringify(body) });
    toast('Server registered: ' + body.name, 'success');
    $('regsrv-name').value = ''; $('regsrv-token').value = '';
    loadServersPage();
  } catch (e) {
    if (err) { err.textContent = e.message; err.style.display = 'block'; }
  }
}

async function toggleRegisteredServer(id) {
  const s = (state.serversCache || []).find(x => x.id === id);
  if (!s) return;
  try {
    await apiLocal('/api/servers/' + encodeURIComponent(id), { method: 'PUT', body: JSON.stringify({ enabled: !s.enabled }) });
    loadServersPage();
  } catch (e) { toast('Toggle failed: ' + e.message, 'error'); }
}

async function deleteRegisteredServer(id, name) {
  if (!confirm(`Remove registered server "${name}" from this master?`)) return;
  try {
    await apiLocal('/api/servers/' + encodeURIComponent(id), { method: 'DELETE' });
    if (state.remoteId === id) onServerSwitch('');
    toast('Server removed', 'success');
    loadServersPage();
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

// ---------- VM templates ----------
let _vmTemplates = [];

async function loadVMTemplates() {
  try {
    const d = await api('/api/vms/templates');
    _vmTemplates = d.templates || [];
    renderVmTemplates();
  } catch (e) { /* panel best-effort */ }
}

function renderVmTemplates() {
  const el = $('vm-templates-table');
  if (!el) return;
  const tbody = el.querySelector('tbody');
  if (!_vmTemplates.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No VM templates yet. Shut a VM down, then use its Template button.</td></tr>';
    return;
  }
  tbody.innerHTML = _vmTemplates.map(tp => `
    <tr>
      <td style="font-weight:500;">${esc(tp.name)}${tp.missing ? ' <span class="badge badge-red">disk missing</span>' : ''}</td>
      <td class="muted">${esc(tp.source_vm || '-')}</td>
      <td class="mono" style="font-size:12px;">${tp.size_bytes ? fmtBytes(tp.size_bytes) : '-'}</td>
      <td class="muted" style="font-size:12px;">${esc(tp.config ? ((tp.config.memory_mb || '?') + ' MB · ' + (tp.config.vcpus || '?') + ' vCPU · ' + (tp.config.boot_type || 'bios')) : '-')}</td>
      <td class="actions-cell">
        <button class="btn btn-small btn-secondary" onclick="useVmTemplate('${esc(tp.slug)}')">Use template</button>
        <button class="btn btn-small btn-danger" onclick="deleteVmTemplate('${esc(tp.slug)}', '${esc(tp.name)}')">Delete</button>
      </td>
    </tr>`).join('');
}

async function makeVmTemplate(vmName) {
  const tplName = prompt(`Template name for "${vmName}":`, vmName + '-template');
  if (!tplName) return;
  try {
    toast('Creating template (copying disk)…');
    await api('/api/vms/templates', { method: 'POST', body: JSON.stringify({ name: tplName.trim(), source_vm: vmName }) });
    toast('Template created: ' + tplName.trim(), 'success');
    loadVMTemplates();
  } catch (e) {
    toast('Template failed: ' + e.message, 'error');
  }
}

async function deleteVmTemplate(slug, name) {
  if (!confirm(`Delete template "${name}" and its disk file? VMs cloned from it keep their own copies.`)) return;
  try {
    await api('/api/vms/templates/' + encodeURIComponent(slug), { method: 'DELETE' });
    toast('Template deleted', 'success');
    loadVMTemplates();
  } catch (e) { toast('Delete failed: ' + e.message, 'error'); }
}

function useVmTemplate(slug) {
  openCreateVMModal();
  setTimeout(() => {
    setVmCreateMode('template');
    const sel = $('vm-template-select');
    if (sel) { sel.value = slug; applyVmTemplatePreset(); }
  }, 60);
}

function applyVmTemplatePreset() {
  const sel = $('vm-template-select');
  if (!sel) return;
  const tp = _vmTemplates.find(x => x.slug === sel.value);
  if (!tp || !tp.config) return;
  const set = (id, v) => { const el = $(id); if (el && v !== undefined && v !== null) el.value = v; };
  set('vm-mem', tp.config.memory_mb);
  set('vm-cpus', tp.config.vcpus);
  if (tp.config.network) set('vm-net', tp.config.network);
  if (tp.config.boot_type) set('vm-boottype', tp.config.boot_type);
}

// ---------- Save-as-template (app / container) ----------
async function saveAppAsTemplate(appName) {
  const tplName = prompt(`Save app "${appName}" as a template named:`, appName);
  if (!tplName) return;
  try {
    await api('/api/apps/templates/custom', { method: 'POST', body: JSON.stringify({ source_type: 'app', source_name: appName, name: tplName.trim() }) });
    templatesCache = [];
    toast('Template saved: ' + tplName.trim(), 'success');
  } catch (e) { toast('Save template failed: ' + e.message, 'error'); }
}

async function saveContainerAsTemplate(containerName) {
  const tplName = prompt(`Save container "${containerName}" as an app template named:`, containerName);
  if (!tplName) return;
  try {
    await api('/api/apps/templates/custom', { method: 'POST', body: JSON.stringify({ source_type: 'container', source_name: containerName, name: tplName.trim() }) });
    templatesCache = [];
    toast('Template saved: ' + tplName.trim(), 'success');
  } catch (e) { toast('Save template failed: ' + e.message, 'error'); }
}

// ---------- Terminal ----------
function terminalUrl(mode) {
  const token = encodeURIComponent(state.token || '');
  return `/static/terminal.html?token=${token}` + (mode === 'root' ? '&mode=root' : '');
}

function loadTerminal(mode) {
  const frame = $('terminal-frame');
  if (!frame) return;
  if (!state.token) return;
  frame.src = terminalUrl(mode);
}

function reloadTerminal(mode) {
  const frame = $('terminal-frame');
  if (!frame) return;
  frame.src = terminalUrl(mode);
}

function openTerminalNewTab(mode) {
  window.open(terminalUrl(mode), '_blank');
}

async function openRootTerminal() {
  const s = await loadRootStatus();
  if (s && s.elevated) {
    loadTerminal('root');
    toast('Root shell requested — you are # (uid=0)', 'warn');
  } else {
    openRootModal();
  }
}

// ---------- Wire up ----------
document.addEventListener('DOMContentLoaded', () => {
  $('login-form').addEventListener('submit', handleLogin);
  $('logout-btn').addEventListener('click', () => handleLogout(false));
  $('refresh-dashboard').addEventListener('click', loadDashboard);
  $('mobile-menu-btn').addEventListener('click', () => {
    if (window.innerWidth <= 980) { const sb = $('sidebar'); if (sb) sb.classList.toggle('open'); }
    else { const sh = $('shell'); if (sh) sh.classList.toggle('collapsed'); }
  });

  document.querySelectorAll('.nav-item[data-page]').forEach(btn => {
    btn.addEventListener('click', () => navigate(btn.dataset.page));
  });

  // Apps tabs
  document.querySelectorAll('[data-app-tab]').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('[data-app-tab]').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      state.appsFilter = tab.dataset.appTab;
      saveUiState({ appsFilter: state.appsFilter });
      renderApps();
    });
  });

  window.addEventListener('scroll', () => {
    if (!state.token) return;
    clearTimeout(_scrollSaveTimer);
    _scrollSaveTimer = setTimeout(() => saveUiState({}), 250);
  }, { passive: true });
  window.addEventListener('beforeunload', () => saveUiState({}));

  checkAuth();
});
