#!/usr/bin/env python3
"""Import a Modrinth modpack into Crafty Controller, fully automatically.

Give it a Modrinth link (project page, version page, slug, project id or a
direct .mrpack URL / local .mrpack file) and it works out the rest itself:

  * resolves the pack + version via the Modrinth API,
  * reads modrinth.index.json (Minecraft version, loader + version, files),
  * downloads only the files the *server* needs (env.server != "unsupported",
    hash-verified), then applies overrides/ and server-overrides/,
  * installs the server loader (Fabric / Quilt launch jar, Forge / NeoForge
    installer, or the vanilla server jar) unless the pack already ships one,
  * picks a free port in the published 25500-25600 range, writes
    server.properties + eula.txt, and derives the Crafty launch command
    (java -jar for Fabric/Quilt/vanilla, an @argfile launcher for
    Forge/NeoForge),
  * zips the result into Crafty's import folder and registers the server
    through the Crafty API (with the correct Java binary patched in).

Usage:
  modrinth_import.py <link-or-slug> [more links...] [options]
  MODRINTH_PACKS="link1,link2@1.2.3" modrinth_import.py     # batch, from env
  modrinth_import.py --watch                                # queue-folder mode

Stdlib only. Runs fine inside the Crafty image itself (which is what the
Dockerfile uses: same Java installs Crafty will launch the server with).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

MODRINTH_API = "https://api.modrinth.com/v2"
USER_AGENT = "crafty-modrinth-importer/1.0 (+https://github.com/nielsdjonker/server-management-panel)"
MARKER_NAME = ".modrinth-pack.json"

log = lambda *a: print("[modrinth-import]", *a, flush=True)  # noqa: E731


class ImportError_(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #
def http_get_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def hash_file(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(urls, dest, hashes=None, timeout=600):
    """Download from the first URL that works; verify sha512/sha1 if given."""
    if isinstance(urls, str):
        urls = [urls]
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f, 1024 * 1024)
            if hashes:
                for algo in ("sha512", "sha1"):
                    want = (hashes.get(algo) or "").lower()
                    if want and hash_file(tmp, algo).lower() != want:
                        raise ImportError_(f"hash mismatch ({algo}) for {dest.name} from {url}")
            tmp.replace(dest)
            return dest
        except Exception as e:  # try next mirror
            last_err = e
            tmp.unlink(missing_ok=True)
    raise ImportError_(f"could not download {dest.name} from {urls}: {last_err}")


# --------------------------------------------------------------------------- #
# Link parsing / Modrinth resolution
# --------------------------------------------------------------------------- #
@dataclass
class Ref:
    raw: str
    kind: str                      # mrpack-url | local-file | slug
    slug: str = ""                 # project slug or id
    version_ref: str = ""          # version id or version_number, if known


def parse_ref(text):
    text = (text or "").strip()
    if not text or text.startswith("#"):
        return None
    ver = ""
    # "slug@version" batch syntax (not applied to URLs containing @)
    if "://" not in text and "@" in text:
        text, ver = text.split("@", 1)
        text, ver = text.strip(), ver.strip()
    if os.path.isfile(text):
        return Ref(text, "local-file", version_ref=ver)
    if text.endswith(".mrpack") and "://" in text:
        return Ref(text, "mrpack-url", version_ref=ver)
    m = re.search(r"modrinth\.com/(?:modpack|project)/([^/?#]+)(?:/version/([^/?#]+))?", text)
    if m:
        return Ref(text, "slug", slug=m.group(1), version_ref=m.group(2) or ver)
    m = re.search(r"modrinth\.com/version/([^/?#]+)", text)
    if m:
        return Ref(text, "version-id", version_ref=m.group(1))
    if "://" in text:  # some other URL ending in .mrpack-ish
        return Ref(text, "mrpack-url", version_ref=ver)
    return Ref(text, "slug", slug=text.strip("/"), version_ref=ver)


def pick_mrpack_file(version):
    files = version.get("files") or []
    for f in files:
        if f.get("filename", "").endswith(".mrpack"):
            return f
    return None


def resolve(ref):
    """Return (project_dict_or_None, version_dict, mrpack_file_dict)."""
    if ref.kind == "version-id":
        version = http_get_json(f"{MODRINTH_API}/version/{ref.version_ref}")
        f = pick_mrpack_file(version)
        if not f:
            raise ImportError_(f"version {ref.version_ref} has no .mrpack file")
        project = http_get_json(f"{MODRINTH_API}/project/{version['project_id']}")
        return project, version, f
    project = http_get_json(f"{MODRINTH_API}/project/{ref.slug}")
    if project.get("project_type") not in ("modpack", None):
        raise ImportError_(
            f"{ref.slug!r} is a {project.get('project_type')!r} project, not a modpack. "
            "Link a modpack (or a direct .mrpack URL)."
        )
    if ref.version_ref:
        versions = http_get_json(f"{MODRINTH_API}/project/{project['id']}/version?limit=100")
        version = next(
            (v for v in versions if v["id"] == ref.version_ref or v.get("version_number") == ref.version_ref),
            None,
        )
        if version is None:
            version = http_get_json(f"{MODRINTH_API}/version/{ref.version_ref}")
    else:
        versions = http_get_json(f"{MODRINTH_API}/project/{project['id']}/version?limit=100")
        version = next((v for v in versions if pick_mrpack_file(v)), None)
        if version is None:
            raise ImportError_(f"project {ref.slug} has no version with a .mrpack file")
    f = pick_mrpack_file(version)
    if not f:
        raise ImportError_(f"version {version.get('version_number')} has no .mrpack file")
    return project, version, f


# --------------------------------------------------------------------------- #
# .mrpack handling
# --------------------------------------------------------------------------- #
def safe_join(base, rel):
    base = Path(base).resolve()
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise ImportError_(f"unsafe path in pack: {rel!r}")
    return target


@dataclass
class Options:
    name: str = ""
    port: int = 0
    mem_min: float = 2.0
    mem_max: float = 6.0
    include_optional: bool = True
    zip_only: bool = False
    force: bool = False
    start: bool = False
    agree_eula: bool = True
    work_dir: str = ""
    import_dir: str = "/crafty/import"
    crafty_url: str = ""
    crafty_api_key: str = ""
    crafty_username: str = ""
    crafty_password: str = ""
    timeout: int = 900


def load_index(mrpack_path):
    with zipfile.ZipFile(mrpack_path) as z:
        names = z.namelist()
        idx_name = "modrinth.index.json" if "modrinth.index.json" in names else next(
            (n for n in names if n.endswith("modrinth.index.json")), None)
        if not idx_name:
            raise ImportError_("no modrinth.index.json inside .mrpack")
        index = json.loads(z.read(idx_name))
    return index


def server_files(index, include_optional):
    out, skipped = [], 0
    for f in index.get("files", []):
        env = f.get("env") or {}
        server = env.get("server", "required")  # missing env == required on both sides
        if server == "unsupported" or (server == "optional" and not include_optional):
            skipped += 1
            continue
        out.append(f)
    return out, skipped


def apply_overrides(mrpack_path, staging):
    """Copy overrides/ then server-overrides/ into staging. Returns files written."""
    written = []
    with zipfile.ZipFile(mrpack_path) as z:
        for prefix in ("overrides/", "server-overrides/"):
            for info in z.infolist():
                if not info.filename.startswith(prefix) or info.filename.endswith("/"):
                    continue
                rel = info.filename[len(prefix):]
                if not rel:
                    continue
                try:
                    dest = safe_join(staging, rel)
                except ImportError_:
                    log(f"skipping unsafe override entry: {info.filename!r}")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(info.filename))
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    os.chmod(dest, mode)
                written.append(rel)
    return written


# --------------------------------------------------------------------------- #
# Java version derivation
# --------------------------------------------------------------------------- #
def required_java_major(mc_version):
    v = (mc_version or "").strip()
    m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", v)
    if m:
        major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if major >= 26:      # new versioning (26.x) needs a current LTS
            return 25
        if major == 1:
            if minor > 20 or (minor == 20 and patch >= 5):
                return 21
            if minor >= 17:
                return 17   # 1.17 officially 16; 17 runs it fine, Crafty ships no 16
            return 8
    if v and v[0].isdigit() and "w" in v:  # snapshot like 24w33a
        year = int(v.split("w")[0])
        return 21 if year >= 24 else 17
    return 21


def find_java(major):
    """Path to a java binary of ~major in this image (same JVMs Crafty uses)."""
    candidates = []
    for base in ("/usr/lib/jvm",):
        root = Path(base)
        if not root.is_dir():
            continue
        for d in root.iterdir():
            b = d / "bin" / "java"
            if b.exists() and re.search(rf"(?:^|[-_]){major}(?:[-_.]|$)", d.name):
                candidates.append(str(b))
    if candidates:
        return sorted(candidates)[0]
    return shutil.which("java") or "java"


# --------------------------------------------------------------------------- #
# Loader installation
# --------------------------------------------------------------------------- #
LAUNCH_JARS = ("fabric-server.jar", "fabric-server-launch.jar",
               "quilt-server.jar", "quilt-server-launch.jar", "server.jar")


def detect_shipped_launch(staging):
    """If the pack itself ships a runnable server (server-overrides), use it."""
    staging = Path(staging)
    if (staging / "run.sh").is_file():
        return ("run.sh", "bash ./run.sh")
    for name in LAUNCH_JARS:
        if (staging / name).is_file():
            return (name, None)
    return None


def install_fabric(staging, mc, loader_version):
    staging = Path(staging)
    urls = []
    try:
        inst = http_get_json("https://meta.fabricmc.net/v2/versions/installer")
        stable = next((i["version"] for i in inst if i.get("stable")), (inst[0]["version"] if inst else ""))
        if stable:
            urls.append(f"https://meta.fabricmc.net/v2/versions/loader/{mc}/{loader_version}/{stable}/server/jar")
    except Exception:
        pass
    urls.append(f"https://meta.fabricmc.net/v2/versions/loader/{mc}/{loader_version}/server/jar")
    download(urls, staging / "fabric-server.jar", timeout=300)
    return "fabric-server.jar", None


def install_quilt(staging, mc, loader_version):
    staging = Path(staging)
    url = f"https://meta.quiltmc.org/v3/versions/loader/{mc}/{loader_version}/server/jar"
    download(url, staging / "quilt-server.jar", timeout=300)
    return "quilt-server.jar", None


def install_vanilla(staging, mc):
    manifest = http_get_json("https://launchermeta.mojang.com/mc/game/version_manifest_v2.json")
    entry = next((v for v in manifest["versions"] if v["id"] == mc), None)
    if not entry:
        raise ImportError_(f"Minecraft version {mc} not found in Mojang manifest")
    detail = http_get_json(entry["url"])
    srv = detail["downloads"]["server"]
    download(srv["url"], Path(staging) / "server.jar", hashes={"sha1": srv.get("sha1")}, timeout=600)
    return "server.jar", None


def run_installer(jar_path, staging, mc):
    java = find_java(required_java_major(mc))
    log(f"running loader installer with {java} ...")
    r = subprocess.run([java, "-jar", str(jar_path), "--installServer"],
                       cwd=str(staging), capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise ImportError_(f"loader installer failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")


def install_forge_like(staging, mc, loader_kind, loader_version, opts):
    """Forge/NeoForge: run the official installer, then build a Crafty launcher."""
    staging = Path(staging)
    if loader_kind == "neoforge":
        ver = loader_version
        url = f"https://maven.neoforged.net/releases/net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar"
    else:  # forge dep value is "47.2.0" or "1.20.1-47.2.0"
        fv = loader_version
        if fv.startswith(mc + "-"):
            fv = fv[len(mc) + 1:]
        url = (f"https://files.minecraftforge.net/maven/net/minecraftforge/forge/"
               f"{mc}-{fv}/forge-{mc}-{fv}-installer.jar")
    installer = staging / "_loader-installer.jar"
    download(url, installer, timeout=300)
    try:
        run_installer(installer, staging, mc)
    finally:
        installer.unlink(missing_ok=True)

    # Modern Forge/NeoForge: unix_args.txt argfile. Build our own launcher so
    # Crafty's RAM settings are honoured (argfile carries cp + main class).
    argfiles = sorted(staging.glob("**/unix_args.txt"), key=lambda p: len(str(p)))
    if argfiles:
        argfile = argfiles[0].relative_to(staging)
        java = find_java(required_java_major(mc))
        script = staging / "crafty-run.sh"
        script.write_text(
            "#!/bin/sh\n"
            'cd "$(dirname "$0")"\n'
            f'exec "{java}" -Xms{int(opts.mem_min * 1024)}M -Xmx{int(opts.mem_max * 1024)}M '
            f"@{argfile} nogui\n"
        )
        os.chmod(script, 0o755)
        placeholder = find_placeholder_jar(staging)
        return placeholder, "bash ./crafty-run.sh"

    # Legacy Forge (<1.13): a runnable universal jar at the root.
    for pat in ("forge-*-universal.jar", "*universal*.jar", "forge*.jar"):
        hits = sorted(p for p in staging.glob(pat) if p.is_file())
        if hits:
            return hits[0].relative_to(staging).as_posix(), None
    raise ImportError_("Forge/NeoForge installer ran but no launchable jar/argfile was found")


def find_placeholder_jar(staging):
    staging = Path(staging)
    pats = ("*server*.jar", "fabric-server*.jar", "forge*.jar", "*.jar")
    for pat in pats:
        hits = sorted(p for p in staging.glob(pat) if p.is_file() and "installer" not in p.name)
        if hits:
            return hits[0].relative_to(staging).as_posix()
    hits = sorted(p for p in staging.glob("libraries/**/*.jar") if p.is_file())
    if hits:
        return hits[0].relative_to(staging).as_posix()
    return "server.jar"


def install_loader(staging, deps, opts):
    """Returns (jarfile_for_crafty, execution_command_override_or_None)."""
    shipped = detect_shipped_launch(staging)
    if shipped:
        log(f"pack ships its own server launch ({shipped[0]}); skipping loader install")
        return shipped[0], shipped[1]
    mc = deps.get("minecraft", "")
    if deps.get("fabric-loader"):
        return install_fabric(staging, mc, deps["fabric-loader"])
    if deps.get("quilt-loader"):
        return install_quilt(staging, mc, deps["quilt-loader"])
    if deps.get("neoforge"):
        return install_forge_like(staging, mc, "neoforge", deps["neoforge"], opts)
    if deps.get("forge"):
        return install_forge_like(staging, mc, "forge", deps["forge"], opts)
    log("no loader in pack dependencies; installing vanilla server jar")
    return install_vanilla(staging, mc)


# --------------------------------------------------------------------------- #
# server.properties / staging assembly
# --------------------------------------------------------------------------- #
def ensure_properties(staging, port, motd=""):
    p = Path(staging) / "server.properties"
    lines = {}
    if p.is_file():
        for line in p.read_text(errors="replace").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                lines[k.strip()] = v
    lines["server-port"] = str(port)
    if motd and "motd" not in lines:
        lines["motd"] = motd
    lines.setdefault("server-ip", "")
    p.write_text("".join(f"{k}={v}\n" for k, v in sorted(lines.items())))


def zip_staging(staging, zip_path):
    staging = Path(staging)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(staging.rglob("*")):
            if f.is_file():
                arc = f.relative_to(staging).as_posix()
                info = zipfile.ZipInfo(arc)
                info.external_attr = (f.stat().st_mode & 0xFFFF) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, f.read_bytes())


def build_staging(mrpack_path, staging, opts, loader_fn=None):
    """Download server files + overrides + loader into staging. Returns setup dict."""
    staging = Path(staging)
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    index = load_index(mrpack_path)
    deps = index.get("dependencies") or {}
    files, skipped = server_files(index, opts.include_optional)
    log(f"pack {index.get('name')!r} v{index.get('versionId')} | "
        f"MC {deps.get('minecraft')} loader "
        f"{deps.get('fabric-loader') or deps.get('quilt-loader') or deps.get('neoforge') or deps.get('forge') or 'vanilla'} | "
        f"downloading {len(files)} server files ({skipped} client-only skipped)")
    for i, f in enumerate(files, 1):
        dest = safe_join(staging, f["path"])
        download(f["downloads"], dest, hashes=f.get("hashes") or {})
        if i % 25 == 0:
            log(f"  ...{i}/{len(files)} files")
    apply_overrides(mrpack_path, staging)
    jarfile, command = (loader_fn(staging, deps, opts) if loader_fn else install_loader(staging, deps, opts))
    setup = {
        "pack_name": index.get("name") or "modpack",
        "pack_version": index.get("versionId") or "",
        "minecraft": deps.get("minecraft", ""),
        "loader": {k: deps[k] for k in
                   ("fabric-loader", "quilt-loader", "forge", "neoforge") if k in deps},
        "java_major": required_java_major(deps.get("minecraft", "")),
        "jarfile": jarfile,
        "execution_command": command,   # None => Crafty default `java -jar <jarfile> nogui`
        "mrpack_sha512": hash_file(mrpack_path, "sha512"),
        "server_files": len(files),
    }
    return setup


# --------------------------------------------------------------------------- #
# Crafty API client
# --------------------------------------------------------------------------- #
class Crafty:
    def __init__(self, base, api_key="", username="", password=""):
        self.base = (base or "https://app:8443").rstrip("/")
        self.api_key = api_key or ""
        self.username, self.password = username, password
        self._ssl = ssl._create_unverified_context()
        self._token = ""

    def _req(self, method, path, body=None, timeout=60):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if data:
            headers["Content-Type"] = "application/json"
        token = self.api_key or self._token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8") or "{}")
            except Exception:
                payload = {}
            return e.code, payload

    def login(self):
        if self.api_key:
            return True
        if not (self.username and self.password):
            return False
        status, payload = self._req("POST", "/api/v2/auth/login/",
                                     {"username": self.username, "password": self.password})
        token = ((payload.get("data") or {}).get("token"))
        if status == 200 and token:
            self._token = token
            return True
        log(f"Crafty login failed ({status}): {payload.get('error_data') or payload}")
        return False

    def wait_ready(self, timeout=300):
        # Any HTTP response means Crafty is listening; unauthenticated API
        # calls correctly return 401/403, so 200 must NOT be required here.
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                status, _ = self._req("GET", "/api/v2/servers/", timeout=15)
                if status in (200, 401, 403):
                    if not self.login():
                        return False
                    status, _ = self._req("GET", "/api/v2/servers/", timeout=15)
                    return status == 200
            except Exception:
                pass
            time.sleep(5)
        return False

    def list_servers(self):
        status, payload = self._req("GET", "/api/v2/servers/")
        if status != 200:
            raise ImportError_(f"Crafty API list servers failed ({status}): {payload}")
        data = payload.get("data") or []
        return data if isinstance(data, list) else []

    def create_import_server(self, name, zip_name, jarfile, port, mem_min, mem_max):
        body = {
            "name": name,
            "monitoring_type": "minecraft_java",
            "create_type": "minecraft_java",
            "minecraft_java_monitoring_data": {"host": "127.0.0.1", "port": port},
            "minecraft_java_create_data": {
                "create_type": "import_server",
                "import_server_create_data": {
                    "archive_name": zip_name,
                    "archive_internal_path": "",
                    "jarfile": jarfile,
                    "mem_min": mem_min,
                    "mem_max": mem_max,
                    "server_properties_port": port,
                    "agree_to_eula": True,
                },
            },
        }
        status, payload = self._req("POST", "/api/v2/servers/", body)
        if status not in (200, 201) or payload.get("status") != "ok":
            raise ImportError_(f"Crafty refused server creation ({status}): {payload}")
        return str((payload.get("data") or {})["new_server_id"])

    def patch_server(self, server_id, body):
        status, payload = self._req("PATCH", f"/api/v2/servers/{server_id}/", body)
        if status != 200:
            raise ImportError_(f"Crafty PATCH failed ({status}): {payload}")
        return payload

    def start_server(self, server_id):
        status, payload = self._req("POST", f"/api/v2/servers/{server_id}/action/start/")
        if status != 200:
            raise ImportError_(f"Crafty start failed ({status}): {payload}")


def pick_port(used_ports, wanted=0):
    if wanted:
        return wanted
    order = list(range(25565, 25601)) + list(range(25500, 25565))
    for p in order:
        if p not in used_ports:
            return p
    raise ImportError_("no free port in 25500-25600 (the range this compose publishes)")


def unique_name(wanted, used_names):
    if wanted not in used_names:
        return wanted
    i = 2
    while f"{wanted} ({i})" in used_names:
        i += 1
    return f"{wanted} ({i})"


def sanitize_name(name):
    name = re.sub(r"[^A-Za-z0-9 _.\-()]+", "-", name or "modpack").strip(" .-")
    return name[:60] or "modpack"


# --------------------------------------------------------------------------- #
# Top-level import of one ref
# --------------------------------------------------------------------------- #
def import_one(text, opts, loader_fn=None, crafty=None):
    ref = parse_ref(text)
    if ref is None:
        return None
    work = Path(tempfile.mkdtemp(prefix="mrpack-", dir=opts.work_dir or None))
    try:
        project = version = None
        if ref.kind == "local-file":
            mrpack = Path(ref.raw)
        elif ref.kind == "mrpack-url":
            mrpack = work / "pack.mrpack"
            download(ref.raw, mrpack)
        else:
            project, version, f = resolve(ref)
            log(f"{project.get('title')} ({project.get('slug')}) "
                f"version {version.get('version_number')} -> {f['filename']}")
            mrpack = work / f["filename"]
            download(f["url"], mrpack, hashes=f.get("hashes") or {})

        # Discover the name/port before building: port must land in
        # server.properties, name must not clash in Crafty.
        cars = crafty.list_servers() if (crafty and not opts.zip_only) else []
        used_ports = {int(s.get("server_port")) for s in cars if s.get("server_port")}
        used_names = {s.get("server_name") for s in cars if s.get("server_name")}
        staging = work / "staging"
        setup = build_staging(mrpack, staging, opts, loader_fn=loader_fn)
        setup["project_slug"] = (project or {}).get("slug", "")
        setup["version_number"] = (version or {}).get("version_number", setup["pack_version"])

        name = unique_name(sanitize_name(opts.name or setup["pack_name"]), used_names) \
            if not opts.force else sanitize_name(opts.name or setup["pack_name"])
        if name in used_names and not opts.force:
            name = unique_name(name, used_names)
        port = pick_port(used_ports, opts.port)
        setup.update({"server_name": name, "port": port,
                      "mem_min": opts.mem_min, "mem_max": opts.mem_max})
        ensure_properties(staging, port, motd=name)
        if opts.agree_eula:
            (staging / "eula.txt").write_text("#By changing the setting below to TRUE you are indicating your agreement to our EULA (https://aka.ms/MinecraftEULA).\neula=true\n")
        (staging / MARKER_NAME).write_text(json.dumps(setup, indent=2))

        import_dir = Path(opts.import_dir)
        import_dir.mkdir(parents=True, exist_ok=True)
        zip_name = sanitize_name(name).replace(" ", "-") + ".zip"
        zip_path = import_dir / zip_name
        zip_staging(staging, zip_path)
        log(f"prepared {zip_name}: jarfile={setup['jarfile']} "
            f"command={setup['execution_command'] or '(java -jar)'} "
            f"MC={setup['minecraft']} Java={setup['java_major']} port={port} RAM={opts.mem_min:g}-{opts.mem_max:g}G")

        if opts.zip_only or crafty is None:
            log("zip-only mode: in Crafty choose Create Server -> Upload zip and pick "
                f"{zip_name} (jarfile: {setup['jarfile']}, port: {port}, RAM: {opts.mem_min:g}/{opts.mem_max:g} GiB)")
            return setup

        server_id = crafty.create_import_server(
            name, zip_name, setup["jarfile"], port, opts.mem_min, opts.mem_max)
        log(f"Crafty accepted the import, server id {server_id}; waiting for unzip ...")
        deadline = time.time() + max(opts.timeout, 300)
        while time.time() < deadline and zip_path.exists():
            time.sleep(3)
        time.sleep(6)  # Crafty finishes import asynchronously after deleting the zip

        java_bin = find_java(setup["java_major"])
        if setup["execution_command"]:
            crafty.patch_server(server_id, {
                "execution_command": setup["execution_command"],
                "executable": setup["jarfile"],
            })
        else:
            # Rewrites the leading `java` of the default command to the right JVM.
            try:
                crafty.patch_server(server_id, {"java_selection": java_bin})
            except ImportError_ as e:
                log(f"warning: could not set Java {setup['java_major']} ({e}); "
                    "server will run on Crafty's default Java")
        setup["crafty_server_id"] = server_id
        setup["crafty_name"] = name
        if opts.start:
            crafty.start_server(server_id)
            log("server starting ...")
        log(f"done: {name!r} is in Crafty (id {server_id}, port {port})")
        return setup
    finally:
        shutil.rmtree(work, ignore_errors=True)


def opts_from_env(args):
    return Options(
        name=args.name or os.environ.get("MODRINTH_NAME", ""),
        port=args.port or int(os.environ.get("MODRINTH_PORT", "0") or 0),
        mem_min=float(args.mem_min or os.environ.get("MODRINTH_MEM_MIN", "2")),
        mem_max=float(args.mem_max or os.environ.get("MODRINTH_MEM_MAX", "6")),
        include_optional=os.environ.get("MODRINTH_INCLUDE_OPTIONAL", "true").lower() not in ("0", "false", "no"),
        zip_only=args.zip_only,
        force=args.force,
        start=args.start or os.environ.get("MODRINTH_START", "").lower() in ("1", "true", "yes"),
        work_dir=os.environ.get("MODRINTH_WORK_DIR", ""),
        import_dir=os.environ.get("CRAFTY_IMPORT_DIR", "/crafty/import"),
        crafty_url=os.environ.get("CRAFTY_URL", "https://app:8443"),
        crafty_api_key=os.environ.get("CRAFTY_API_KEY", ""),
        crafty_username=os.environ.get("CRAFTY_USERNAME", ""),
        crafty_password=os.environ.get("CRAFTY_PASSWORD", ""),
        timeout=args.timeout,
    )


def make_crafty(opts):
    c = Crafty(opts.crafty_url, opts.crafty_api_key, opts.crafty_username, opts.crafty_password)
    if opts.zip_only:
        return None
    if not (opts.crafty_api_key or (opts.crafty_username and opts.crafty_password)):
        raise ImportError_(
            "no Crafty credentials: set CRAFTY_API_KEY (Crafty UI -> your user -> API keys, "
            "full access) or CRAFTY_USERNAME/CRAFTY_PASSWORD, or use --zip-only")
    if not c.wait_ready(300):
        raise ImportError_(f"Crafty API not reachable at {opts.crafty_url}")
    if not c.login():
        raise ImportError_("Crafty login failed")
    return c


def run_refs(refs, opts):
    crafty = make_crafty(opts)
    ok = 0
    for text in refs:
        parse = parse_ref(text)
        if parse is None:
            continue
        kind = parse.kind
        _ = kind
        try:
            import_one(text, opts, crafty=crafty)
            ok += 1
        except Exception as e:
            log(f"FAILED {text!r}: {e}")
    return 0 if ok == len([r for r in refs if parse_ref(r)]) else 1


def watch(opts, interval=5):
    queue = Path(opts.import_dir) / "modrinth-queue"
    queue.mkdir(parents=True, exist_ok=True)
    crafty = None
    log(f"watching {queue} - drop a .txt file with a Modrinth link per line")
    while True:
        pending = sorted(queue.glob("*.txt"))
        for f in pending:
            refs = [l.strip() for l in f.read_text(errors="replace").splitlines()
                    if l.strip() and not l.strip().startswith("#")]
            if not refs:
                f.rename(f.with_suffix(".done.txt"))
                continue
            try:
                if crafty is None:
                    crafty = make_crafty(opts)
                for text in refs:
                    import_one(text, opts, crafty=crafty)
                f.rename(f.with_suffix(".done.txt"))
                log(f"{f.name} done")
            except Exception as e:
                log(f"{f.name} FAILED: {e}")
                f.rename(f.with_suffix(".failed.txt"))
        time.sleep(interval)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Import a Modrinth modpack into Crafty")
    ap.add_argument("refs", nargs="*", help="Modrinth link(s), slug(s), .mrpack URL(s) or local .mrpack file(s)")
    ap.add_argument("--name", default="")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--mem-min", type=float, default=0)
    ap.add_argument("--mem-max", type=float, default=0)
    ap.add_argument("--zip-only", action="store_true",
                    help="only prepare the import zip, do not talk to the Crafty API")
    ap.add_argument("--force", action="store_true", help="allow duplicate server name (Crafty may reject)")
    ap.add_argument("--start", action="store_true", help="start the server after import")
    ap.add_argument("--watch", action="store_true", help="watch the queue folder for .txt files with links")
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args(argv)
    opts = opts_from_env(args)

    refs = list(args.refs)
    if not refs:
        env_packs = os.environ.get("MODRINTH_PACKS", "")
        refs = [r.strip() for r in re.split(r"[,\n;]+", env_packs) if r.strip()]
    try:
        if refs:
            return run_refs(refs, opts)
        watch(opts)
        return 0
    except ImportError_ as e:
        log(f"error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
