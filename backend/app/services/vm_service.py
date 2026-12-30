import os
import re
import shutil
import subprocess
import json
import shlex
import tempfile
import time
from pathlib import Path
from typing import Optional, Dict, Any, List

from ..config import DATA_DIR as _DATA_DIR


def _run(cmd, timeout=60, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        raise RuntimeError(err or f"Command failed: {' '.join(cmd)}")
    return r


def available() -> bool:
    return shutil.which("virsh") is not None


def info():
    if not available():
        return {"available": False}
    r = _run(["virsh", "version", "--daemon"], check=False)
    ver = r.stdout.strip() if r.returncode == 0 else None
    # connection uri
    u = _run(["virsh", "uri"], check=False)
    uri = u.stdout.strip() if u.returncode == 0 else None
    return {"available": True, "version": ver, "uri": uri}


def _virsh(*args, timeout=60, check=True):
    # use system libvirt by default; fallback to session
    cmd = ["virsh", "-c", "qemu:///system", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        # try session
        cmd2 = ["virsh", "-c", "qemu:///session", *args]
        r2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=timeout)
        if r2.returncode == 0:
            return r2
        if check:
            err = (r.stderr or r.stdout or r2.stderr or r2.stdout).strip()
            raise RuntimeError(err or "virsh command failed")
        return r2
    return r


def list_vms():
    if not available():
        return []
    # NOTE: do NOT parse the `virsh list` table by whitespace - VM names may
    # contain spaces (e.g. "ubuntu server" was misread as name "ubuntu").
    # --name prints one exact name per line; state/id come from domstate/domid.
    r = _virsh("list", "--all", "--name", check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip())
    names = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    vms = []
    for name in names:
        vmid = None
        try:
            idr = _virsh("domid", name, check=False, timeout=20)
            txt = idr.stdout.strip()
            if idr.returncode == 0 and txt not in ("-1", ""):
                vmid = txt
        except Exception:
            pass
        try:
            state = _dom_state(name)
        except Exception:
            state = "unknown"
        vms.append({"id": vmid, "name": name, "state": state})
    # enrich with basic info
    out = []
    for vm in vms:
        item = dict(vm)
        try:
            dominfo = _virsh("dominfo", vm["name"], check=False)
            if dominfo.returncode == 0:
                for l in dominfo.stdout.splitlines():
                    if ":" in l:
                        k, v = l.split(":", 1)
                        k = k.strip().lower().replace(" ", "_")
                        v = v.strip()
                        if k in ("cpu(s)", "max_memory", "used_memory", "autostart", "persistent", "uuid"):
                            item[k.replace("(s)", "s")] = v
        except Exception:
            pass
        # vnc display
        try:
            vnc = _virsh("vncdisplay", vm["name"], check=False)
            if vnc.returncode == 0:
                disp = vnc.stdout.strip()
                item["vnc_display"] = disp
                if disp.startswith(":"):
                    try:
                        item["vnc_port"] = 5900 + int(disp[1:])
                    except Exception:
                        pass
        except Exception:
            pass
        out.append(item)
    return out


POOL_DIR = Path("/var/lib/libvirt/images")


def _pool_exists(path: str) -> bool:
    try:
        if Path(path).exists():
            return True
    except Exception:
        pass
    try:
        r = _run(["sudo", "-n", "test", "-e", str(path)], timeout=15, check=False)
        return r.returncode == 0
    except Exception:
        return False


def _referenced_disk_sources() -> set:
    """All disk source paths referenced by currently-defined VMs."""
    import xml.etree.ElementTree as ET
    refs = set()
    try:
        names = [vm["name"] for vm in list_vms()]
    except Exception:
        return refs
    for n in names:
        try:
            root = ET.fromstring(get_xml(n))
            for d in root.findall("./devices/disk"):
                src = d.find("./source")
                if src is not None and src.get("file"):
                    refs.add(str(Path(src.get("file"))))
        except Exception:
            continue
    return refs


def delete_vm(name: str) -> Dict[str, Any]:
    """
    Fully delete a VM and clean up its files:
    - stops it (graceful shutdown, then destroy if it won't stop)
    - disables autostart, undefines with --remove-all-storage
    - fallback: deletes the VM's pool disk files that are no longer
      referenced by any remaining VM
    Kept on purpose: the user's original ISO/image files (e.g. in ~/isos)
    and shared staged ISOs in the pool isos/ folder.
    """
    if not available():
        raise RuntimeError("libvirt (virsh) is not available")
    try:
        summary = summarize_vm(name)
    except Exception as e:
        raise RuntimeError(f"VM '{name}' not found: {e}") from e

    results: List[str] = []
    warnings: List[str] = []
    removed_files: List[str] = []
    kept_files: List[str] = []

    disk_sources = [d["source"] for d in summary.get("disks") or [] if d.get("device") != "cdrom" and d.get("source")]
    cdrom_source = (summary.get("cdrom") or {}).get("source") or ""
    # Files that existed before (pool dirs may not be listable by the panel user)
    existed_before = {s for s in disk_sources if _pool_exists(s)}

    # --- Stop if running ---
    state = (summary.get("state") or "").lower()
    if state in ("running", "paused"):
        _virsh("shutdown", name, check=False, timeout=30)
        for _ in range(15):
            import time as _t
            _t.sleep(1)
            if _dom_state(name) not in ("running", "paused"):
                break
        if _dom_state(name) in ("running", "paused"):
            r = _virsh("destroy", name, check=False, timeout=60)
            if r.returncode == 0:
                results.append("VM was still running, so it was force-stopped (destroy)")
            else:
                warnings.append(f"destroy failed: {(r.stderr or r.stdout).strip()[:200]}")
        else:
            results.append("VM shut down gracefully")

    # --- Disable autostart + undefine ---
    _virsh("autostart", "--disable", name, check=False, timeout=30)
    r = _virsh("undefine", name, "--remove-all-storage", check=False, timeout=300)
    if r.returncode != 0:
        r2 = _virsh("undefine", name, check=False, timeout=120)
        if r2.returncode != 0:
            raise RuntimeError(f"Could not remove VM '{name}': {(r.stderr or r.stdout or r2.stderr or r2.stdout).strip()[:400]}")
        warnings.append("virsh --remove-all-storage was unavailable; leftover pool disks were cleaned up manually below")
    results.append(f"VM definition '{name}' removed")

    # --- Cleanup candidate pool files ---
    candidates = set(disk_sources)
    # Staged import copies use imports/<vm-slug>.<ext>
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("_") or "vm"
    imports_dir = POOL_DIR / "imports"
    try:
        fr = _run(["sudo", "-n", "find", str(imports_dir), "-maxdepth", "1", "-type", "f", "-name", f"{slug}.*", "-print"], timeout=30, check=False)
        for line in (fr.stdout or "").splitlines():
            line = line.strip()
            if line:
                candidates.add(line)
    except Exception:
        pass

    referenced = _referenced_disk_sources()
    for cand in sorted(candidates):
        try:
            p = Path(cand)
            resolved = str(p)  # pool paths are absolute/canonical in libvirt XML
            if not (p == POOL_DIR or POOL_DIR in p.parents):
                kept_files.append(f"{cand} (your original file outside the libvirt pool — kept)")
                continue
            if resolved in referenced:
                kept_files.append(f"{cand} (still used by another VM — kept)")
                continue
            if cand in existed_before and not _pool_exists(cand):
                removed_files.append(cand)  # libvirt --remove-all-storage already deleted it
                continue
            try:
                p.unlink()
                removed_files.append(cand)
            except PermissionError:
                _run(["sudo", "-n", "rm", "-f", "--", cand], timeout=30)
                if not _pool_exists(cand):
                    removed_files.append(cand)
                else:
                    warnings.append(f"could not delete {cand}")
            except FileNotFoundError:
                if cand in existed_before:
                    removed_files.append(cand)
            except Exception as e:
                warnings.append(f"could not delete {cand}: {e}")
        except Exception as e:
            warnings.append(f"cleanup skipped for {cand}: {e}")

    if cdrom_source and _pool_exists(cdrom_source):
        kept_files.append(f"{cdrom_source} (shared staged ISO kept for reuse)")

    return {"ok": True, "name": name, "results": results, "warnings": warnings,
            "removed_files": removed_files, "kept_files": kept_files}


_GA_CHANNEL_NAME = "org.qemu.guest_agent.0"
_GA_CHANNEL_XML = """<channel type='unix'>
  <source mode='bind'/>
  <target type='virtio' name='org.qemu.guest_agent.0'/>
</channel>
"""


def _has_guest_agent(name: str) -> bool:
    r = _virsh("dumpxml", name, check=False)
    return r.returncode == 0 and _GA_CHANNEL_NAME in (r.stdout or "")


def _ensure_guest_agent(name: str) -> bool:
    """Add virtio-serial controller + QEMU guest-agent channel if missing.

    Many guests (HAOS, most distros with qemu-guest-agent installed)
    respond to agent commands even when they ignore ACPI power-button
    events, which is the usual reason virsh shutdown/reboot appears to
    do nothing. The controller usually cannot be hot-plugged, so this
    is applied persistent-config first (live attach is attempted too);
    the channel becomes usable at the latest after the next VM start.
    Returns True if the channel exists in the live or inactive XML.
    """
    def _present(inactive: bool = False) -> bool:
        args = ["dumpxml", name] + (["--inactive"] if inactive else [])
        r = _virsh(*args, check=False)
        return r.returncode == 0 and _GA_CHANNEL_NAME in (r.stdout or "")

    if _present():
        return True
    tmp_files = []
    def _attach(xml_text: str, *flags) -> bool:
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
                f.write(xml_text)
                tmp = f.name
            tmp_files.append(tmp)
            return _virsh("attach-device", name, tmp, *flags, check=False).returncode == 0
        except Exception:
            return False

    controller_xml = "<controller type='virtio-serial'/>\n"
    # Controller: persistent (applies next start), try live too.
    _attach(controller_xml, "--config")
    _attach(controller_xml, "--live")
    # Channel: live+config if possible, else persistent-only.
    if not _attach(_GA_CHANNEL_XML, "--live", "--config"):
        _attach(_GA_CHANNEL_XML, "--config")
    for tmp in tmp_files:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return _present() or _present(inactive=True)


def _agent_ping(name: str) -> bool:
    r = _virsh("qemu-agent-command", name, '{"execute":"guest-ping"}', timeout=10, check=False)
    return r.returncode == 0


def _dom_state(name: str) -> str:
    r = _virsh("domstate", name, check=False)
    return (r.stdout or "").strip().lower() if r.returncode == 0 else ""


def _wait_shutoff(name: str, timeout_s: float = 30) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = _dom_state(name)
        if st in ("shut off", "shutoff", "idle", ""):
            return True
        time.sleep(1)
    return _dom_state(name) in ("shut off", "shutoff", "idle", "")


def _power_action(name: str, action: str) -> Dict[str, Any]:
    """Shutdown/reboot preferring the QEMU guest agent over ACPI.

    ACPI power-button events are routinely ignored (HAOS generic images
    deliberately only react to a long press; server guests without acpid
    ignore them too), whereas the guest agent actually executes the
    request inside the guest. Returns warnings instead of silently
    claiming success when the guest ignores the request.
    """
    warnings: List[str] = []
    if not _has_guest_agent(name):
        if _ensure_guest_agent(name):
            warnings.append("QEMU guest agent channel was missing and has been added to this VM (takes effect now; the guest must run qemu-guest-agent for agent shutdowns).")
        else:
            warnings.append("No QEMU guest agent channel could be added; falling back to ACPI.")
    agent_ok = _agent_ping(name)

    if action == "shutdown":
        if agent_ok:
            r = _virsh("shutdown", name, "--mode", "agent", timeout=30, check=False)
            if r.returncode == 0 and _wait_shutoff(name, 90):
                return {"ok": True, "method": "agent", "warnings": warnings}
            warnings.append("Guest-agent shutdown was requested but the VM was still running after 90s.")
        r = _virsh("shutdown", name, timeout=30, check=False)
        if r.returncode == 0 and _wait_shutoff(name, 20):
            return {"ok": True, "method": "acpi", "warnings": warnings}
        raise RuntimeError(
            "VM did not shut down: the guest ignored ACPI shutdown and the QEMU "
            "guest agent is unavailable/unresponsive (install qemu-guest-agent in "
            "the guest, or shut down from inside the guest, or use Force off).")
    # reboot
    if agent_ok:
        r = _virsh("reboot", name, "--mode", "agent", timeout=30, check=False)
        if r.returncode == 0:
            return {"ok": True, "method": "agent", "warnings": warnings}
        warnings.append("Guest-agent reboot was rejected; falling back to ACPI.")
    _virsh("reboot", name, timeout=30)
    warnings.append("Reboot sent via ACPI — the guest may ignore it (e.g. HAOS generic images ignore short power-button presses). For a reliable reboot, run qemu-guest-agent inside the guest.")
    return {"ok": True, "method": "acpi-unverified", "warnings": warnings}


def vm_action(name: str, action: str):
    allowed = {"start", "shutdown", "destroy", "reboot", "reset", "suspend", "resume", "autostart", "undefine", "delete"}
    if action not in allowed:
        raise ValueError("Invalid action")
    if action == "autostart":
        _virsh("autostart", name)
    elif action in ("undefine", "delete"):
        return delete_vm(name)
    elif action in ("shutdown", "reboot"):
        return _power_action(name, action)
    else:
        _virsh(action, name)
    return {"ok": True}


def get_vnc_port(name: str) -> Optional[int]:
    r = _virsh("vncdisplay", name, check=False)
    if r.returncode != 0:
        return None
    disp = r.stdout.strip()
    if disp.startswith(":"):
        return 5900 + int(disp[1:])
    return None


def get_xml(name: str) -> str:
    r = _virsh("dumpxml", name)
    return r.stdout


def list_networks():
    if not available():
        return []
    r = _virsh("net-list", "--all", check=False)
    if r.returncode != 0:
        return []
    import xml.etree.ElementTree as ET
    out = []
    for line in r.stdout.strip().splitlines()[2:]:
        parts = line.split(None, 4)
        if len(parts) < 3:
            continue
        entry = {"name": parts[0], "active": parts[1], "autostart": parts[2],
                 "persistent": parts[3] if len(parts) > 3 else "", "forward": None, "bridge": None}
        try:
            xml_r = _virsh("net-dumpxml", parts[0], check=False, timeout=20)
            if xml_r.returncode == 0 and xml_r.stdout.strip():
                root = ET.fromstring(xml_r.stdout)
                fwd = root.find("./forward")
                entry["forward"] = fwd.get("mode") if fwd is not None else "none"  # no <forward> = isolated
                br = root.find("./bridge")
                entry["bridge"] = br.get("name") if br is not None else None
        except Exception:
            pass
        out.append(entry)
    return out


def list_host_interfaces():
    """Physical NICs usable for macvtap, plus existing Linux bridges."""
    interfaces = []
    bridges = []
    try:
        r = subprocess.run(["ip", "-o", "link", "show"], capture_output=True, text=True, timeout=15)
        for line in r.stdout.splitlines():
            m = re.match(r"\d+:\s+([^:@\s]+)(?:@\S+)?:\s*<([^>]*)>\s*(.*)", line)
            if not m:
                continue
            name = m.group(1).strip()
            flags = m.group(2)
            rest = m.group(3)
            if name == "lo":
                continue
            mac_m = re.search(r"link/ether\s+([0-9a-fA-F:]+)", rest)
            up = "UP" in flags.split(",")
            entry = {"name": name, "mac": mac_m.group(1) if mac_m else None, "up": up, "flags": flags}
            interfaces.append(entry)
        rb = subprocess.run(["ip", "-o", "link", "show", "type", "bridge"], capture_output=True, text=True, timeout=15)
        for line in rb.stdout.splitlines():
            m = re.match(r"\d+:\s+([^:@\s]+)(?:@\S+)?:", line)
            if m:
                bridges.append(m.group(1).strip())
    except Exception:
        pass
    bridge_set = set(bridges)
    # Bridges backing a libvirt network (e.g. virbr0 for "default") are
    # already covered by the NAT/isolated entries — listing them again
    # as plain bridges is confusing. Docker-managed bridges (docker0,
    # br-<hash>) are not VM attachment points either. Only real,
    # user-facing bridges (e.g. vmbr0) stay in the dropdown.
    libvirt_bridges = {n.get("bridge") for n in list_networks() if n.get("bridge")}

    def _is_docker_bridge(bname: str) -> bool:
        return bname == "docker0" or re.fullmatch(r"br-[0-9a-f]{12}", bname or "") is not None

    bridges = [b for b in bridges if b not in libvirt_bridges and not _is_docker_bridge(b)]

    def _usable_macvtap(entry) -> bool:
        name = entry["name"]
        if name in bridge_set or name.startswith(("virbr", "br-", "docker", "veth", "vnet")):
            return False  # bridges, docker/veth plumbing, VM tap devices
        if not entry.get("up"):
            return False  # down NICs can't create macvtap devices now
        sysfs = Path(f"/sys/class/net/{name}")
        if (sysfs / "master").exists() or (sysfs / "bridge").exists():
            return False  # enslaved to a bridge (e.g. vmbr0) — use that bridge instead
        if (sysfs / "wireless").exists():
            return False  # macvtap doesn't work on Wi-Fi
        return True

    physical = [i for i in interfaces if _usable_macvtap(i)]
    return {"interfaces": physical, "bridges": bridges, "all": interfaces}


def parse_network_spec(value) -> Dict[str, Any]:
    """
    Coded network values used by the UI:
      nat:<net> / isolated:<net> / <net>  -> libvirt network (kind=network)
      bridge:<dev>                        -> existing Linux bridge (kind=bridge)
      macvtap:<iface>                     -> macvtap on physical NIC (kind=macvtap)
      none                                -> no interface
    """
    v = str(value or "").strip()
    if not v:
        v = "nat:default"
    if v.lower() == "none":
        return {"kind": "none", "name": None, "arg": None}
    if ":" in v:
        kind, name = v.split(":", 1)
        kind = kind.strip().lower()
        name = name.strip()
        if kind in ("nat", "isolated", "network"):
            return {"kind": "network", "name": name, "arg": f"network={name},model=virtio"}
        if kind == "bridge":
            return {"kind": "bridge", "name": name, "arg": f"bridge={name},model=virtio"}
        if kind == "macvtap":
            return {"kind": "macvtap", "name": name,
                    "arg": f"type=direct,source={name},source.mode=bridge,model=virtio"}
        return {"kind": "network", "name": v, "arg": f"network={v},model=virtio"}
    return {"kind": "network", "name": v, "arg": f"network={v},model=virtio"}


def coded_network_for(summary: Dict[str, Any], networks: List[Dict[str, Any]]) -> Optional[str]:
    """Decode a VM summary's first interface into the coded dropdown value."""
    ifaces = summary.get("networks") or []
    if not ifaces:
        return "none"
    iface = ifaces[0]
    if iface.get("type") == "bridge":
        return f"bridge:{iface.get('bridge') or iface.get('network') or ''}"
    if iface.get("type") in ("hostdev", "direct"):
        return f"macvtap:{iface.get('source') or ''}"
    net_name = iface.get("network")
    if iface.get("type") == "network" and net_name:
        fwd = next((n.get("forward") for n in networks if n.get("name") == net_name), "nat")
        return f"{'isolated' if fwd in ('none', None) else 'nat'}:{net_name}"
    return "nat:default"


def list_storage_pools():
    if not available():
        return []
    r = _virsh("pool-list", "--all", check=False)
    if r.returncode != 0:
        return []
    out = []
    for line in r.stdout.strip().splitlines()[2:]:
        parts = line.split(None, 4)
        if len(parts) >= 2:
            out.append({"name": parts[0], "active": parts[1], "autostart": parts[2] if len(parts) > 2 else "", "persistent": parts[3] if len(parts) > 3 else ""})
    return out


def _stage_iso_for_hypervisor(iso: str) -> str:
    """
    libvirt-qemu runs VMs as the 'libvirt-qemu' user. It usually cannot read
    ISOs inside /home/<user> (home dirs are mode 750, and paths with spaces or
    apostrophes like "iso's" make it worse) -> virt-install warns
    '<iso> may not be accessible by hypervisor' and the install fails.

    Fix: copy the ISO to /var/lib/libvirt/images/isos/ with a sanitized name,
    owned by libvirt-qemu, readable by all. Reuses an identical copy if present.
    Falls back to fixing permissions on the original path if staging fails.
    """
    src = Path(str(iso)).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"ISO not found on the server: {iso}")
    src = src.resolve()

    stage_dir = Path("/var/lib/libvirt/images/isos")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", src.name) or "install.iso"
    dest = stage_dir / safe_name

    # Already staged (or user pointed straight at the pool dir)
    if dest.exists() and src == dest.resolve():
        return str(src)

    def _sudo(*args, timeout=1800):
        return _run(["sudo", "-n", *args], timeout=timeout)

    try:
        _sudo("mkdir", "-p", str(stage_dir), timeout=30)
        needs_copy = True
        if dest.is_file():
            try:
                if dest.stat().st_size == src.stat().st_size:
                    needs_copy = False
            except Exception:
                pass
        if needs_copy:
            _sudo("cp", "--sparse=auto", str(src), str(dest), timeout=1800)
        _sudo("chown", "libvirt-qemu:kvm", str(dest), timeout=30)
        _sudo("chmod", "644", str(dest), timeout=30)
        if dest.is_file():
            return str(dest)
    except Exception:
        # Fallback: make the original readable/traversable and hope AppArmor allows it
        try:
            p = src.parent
            while str(p) != "/":
                try:
                    os.chmod(p, 0o751)
                except Exception:
                    pass
                p = p.parent
            os.chmod(src, 0o644)
        except Exception:
            pass
        return str(src)
    return str(src)


def _disk_virtual_size(path: str) -> Optional[int]:
    try:
        r = _run(["sudo", "-n", "qemu-img", "info", "--output=json", str(path)], timeout=60, check=False)
        if r.returncode == 0 and r.stdout.strip():
            return int(json.loads(r.stdout).get("virtual-size") or 0) or None
    except Exception:
        pass
    return None


def _resize_staged_disk(path: str, target_gb: int) -> int:
    """Grow a staged disk image to target_gb (GiB). Returns new virtual size in bytes. Grow-only."""
    target = int(target_gb) * 1024**3
    cur = _disk_virtual_size(path)
    if cur is not None and target < cur:
        raise ValueError(f"Target size {target_gb} GB is smaller than the image's current size ({cur / 1024**3:.1f} GB). Shrinking a disk image from the panel isn't supported - omit the resize or pick a larger size.")
    if cur is not None and target == cur:
        return cur
    _run(["sudo", "-n", "qemu-img", "resize", str(path), f"{target}"], timeout=600)
    new_size = _disk_virtual_size(path)
    return new_size or target


CONVERTIBLE_DISK_EXTS = {".vdi", ".vmdk", ".vhd", ".vhdx"}
NATIVE_DISK_FORMATS = {".qcow2": "qcow2", ".img": "raw", ".raw": "raw"}


def _stage_disk_image(path: str, vm_name: str):
    """
    Prepare an existing VM disk image (.qcow2/.vdi/.img/.raw/.vmdk...) so the
    hypervisor can boot it:
    - .qcow2/.img/.raw: copied (sparse) into the libvirt pool if needed, used natively.
    - .vdi/.vmdk/.vhd/.vhdx: CONVERTED to qcow2 in the pool via qemu-img
      (QEMU/libvirt boot qcow2 most reliably; snapshots in the source are not carried over).
    Returns (staged_path, qemu_format).
    """
    src = Path(str(path)).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"Disk image not found on the server: {path}")
    src = src.resolve()
    ext = src.suffix.lower()
    if ext not in NATIVE_DISK_FORMATS and ext not in CONVERTIBLE_DISK_EXTS:
        raise ValueError(f"Unsupported disk image type '{ext or '(none)'}'. Supported: .qcow2, .vdi, .img, .raw, .vmdk, .vhd, .vhdx")

    stage_dir = Path("/var/lib/libvirt/images/imports")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(vm_name or "vm")).strip("_") or "vm"

    def _sudo(*args, timeout=1800):
        return _run(["sudo", "-n", *args], timeout=timeout)

    if ext in CONVERTIBLE_DISK_EXTS:
        dest = stage_dir / f"{slug}.qcow2"
        fmt = "qcow2"
        if dest.is_file():
            return str(dest), fmt
        _sudo("mkdir", "-p", str(stage_dir), timeout=30)
        # convert as root via sudo (qemu-img allowed in sudoers), then fix ownership
        _sudo("qemu-img", "convert", "-O", "qcow2", str(src), str(dest), timeout=1800)
        _sudo("chown", "libvirt-qemu:kvm", str(dest), timeout=30)
        _sudo("chmod", "644", str(dest), timeout=30)
        if not dest.is_file():
            raise RuntimeError(f"Conversion of {src.name} to qcow2 failed")
        return str(dest), fmt

    fmt = NATIVE_DISK_FORMATS[ext]
    # Already inside the pool: use in place
    try:
        pool = Path("/var/lib/libvirt/images")
        if pool in src.parents:
            return str(src), fmt
    except Exception:
        pass
    dest = stage_dir / f"{slug}{ext}"
    try:
        if dest.is_file() and src.stat().st_size == dest.stat().st_size:
            return str(dest), fmt
    except Exception:
        pass
    _sudo("mkdir", "-p", str(stage_dir), timeout=30)
    _sudo("cp", "--sparse=auto", str(src), str(dest), timeout=1800)
    _sudo("chown", "libvirt-qemu:kvm", str(dest), timeout=30)
    _sudo("chmod", "644", str(dest), timeout=30)
    return str(dest), fmt


def create_vm(spec: Dict[str, Any]):
    """
    Create a VM using virt-install. Two modes:
    - mode='iso' (default): install from iso_path onto a new blank disk (disk_gb).
    - mode='import': boot an existing disk image (disk_image_path: .qcow2/.vdi/.img/.raw/.vmdk...).
      .vdi & friends are converted to qcow2 in the pool; .qcow2/.raw are copied/staged.
    spec keys: name, memory_mb, vcpus, disk_gb, iso_path, disk_image_path, mode,
               os_variant, network, disk_path, graphics (vnc/spice/none)
    """
    if not shutil.which("virt-install"):
        raise RuntimeError("virt-install is not installed. Install the 'virtinst' package.")
    name = spec.get("name")
    if not name:
        raise ValueError("name is required")
    name = str(name).strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", name):
        raise ValueError("Invalid VM name. Use letters, numbers, -, _ or . only (no spaces) - e.g. ubuntu-server")
    memory = int(spec.get("memory_mb") or 2048)
    vcpus = int(spec.get("vcpus") or 2)
    disk_gb = int(spec.get("disk_gb") or 20)
    iso = spec.get("iso_path")
    os_variant = spec.get("os_variant") or "generic"
    network = spec.get("network") or "default"
    graphics = spec.get("graphics") or "vnc,listen=0.0.0.0"
    disk_path = spec.get("disk_path")

    mode = str(spec.get("mode") or "").lower().strip()
    if mode not in ("iso", "import", "template"):
        if spec.get("template_slug"):
            mode = "template"
        else:
            mode = "import" if (spec.get("disk_image_path") and not iso) else "iso"

    boot_type = _normalize_boot_type(spec.get("boot_type") or "bios")
    boot_suffix = ",uefi" if boot_type == "uefi" else ""

    _net = parse_network_spec(network)
    base_cmd = [
        "sudo", "virt-install",
        "--name", name,
        "--memory", str(memory),
        "--vcpus", str(vcpus),
        "--graphics", graphics,
        "--video", "virtio",
        "--channel", f"unix,target_type=virtio,name={_GA_CHANNEL_NAME}",
        "--os-variant", os_variant,
        "--noautoconsole",
    ]
    if _net.get("arg"):
        base_cmd += ["--network", _net["arg"]]
    if boot_type == "uefi":
        # q35 + OVMF firmware (HAOS and other GPT/EFI appliance images
        # will not boot at all under the default SeaBIOS/i440fx setup).
        if not Path(OVMF_CODE).exists():
            raise RuntimeError(f"UEFI firmware not found ({OVMF_CODE}). Install the ovmf (Debian/Ubuntu) or edk2-ovmf (Fedora/RHEL) package.")
        base_cmd += ["--machine", "q35"]

    if mode == "template":
        slug = str(spec.get("template_slug") or "").strip()
        if not slug:
            raise ValueError("template_slug is required for template mode")
        meta = get_vm_template(slug)
        clone_path = clone_vm_template_disk(meta, name, spec.get("target_disk_gb"))
        _net2 = parse_network_spec(network)
        _bcmd = list(base_cmd)
        if _net2.get("arg") and "--network" not in _bcmd:
            _bcmd += ["--network", _net2["arg"]]
        cmd = _bcmd + [
            "--disk", f"path={clone_path},format=qcow2,bus=virtio",
            "--boot", "hd,cdrom,network",
        ]
        r = _run(cmd, timeout=600)
        return {"ok": True, "mode": "template", "disk": clone_path, "format": "qcow2", "output": (r.stdout + r.stderr).strip()}

    if mode == "import":
        image_path = spec.get("disk_image_path")
        if not image_path:
            raise ValueError("disk_image_path is required for import mode (.qcow2/.vdi/.img/.raw...)")
        staged, fmt = _stage_disk_image(str(image_path), name)
        size_bytes = _disk_virtual_size(staged)
        target_gb = spec.get("target_disk_gb")
        if target_gb is not None and str(target_gb).strip() != "":
            size_bytes = _resize_staged_disk(staged, int(target_gb))
        cmd = base_cmd + [
            "--disk", f"path={staged},format={fmt},bus=virtio",
            "--boot", f"hd,cdrom,network{boot_suffix}",
        ]
        r = _run(cmd, timeout=600)
        return {"ok": True, "mode": "import", "boot_type": boot_type, "disk": staged, "format": fmt, "size_bytes": size_bytes, "output": (r.stdout + r.stderr).strip()}

    if not iso:
        raise ValueError("iso_path is required for new VM creation")
    # Make sure the hypervisor can actually read the ISO (see helper docstring)
    iso = _stage_iso_for_hypervisor(str(iso))

    cmd = base_cmd + [
        "--disk", f"size={disk_gb},bus=virtio" if not disk_path else f"path={disk_path},size={disk_gb},bus=virtio",
        "--boot", f"cdrom,hd,network{boot_suffix}",
        "--cdrom", iso,
    ]
    r = _run(cmd, timeout=300)
    return {"ok": True, "mode": "iso", "boot_type": boot_type, "output": (r.stdout + r.stderr).strip()}


# UEFI firmware locations differ by distro: Debian/Ubuntu ship the
# "_4M" variants, Fedora/RHEL (edk2-ovmf) uses the plain names.
_OVMF_CANDIDATES = [
    ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
    ("/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_VARS.fd"),
    ("/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/ovmf/OVMF_VARS.fd"),
]
OVMF_CODE, OVMF_VARS_TEMPLATE = next(
    ((c, v) for c, v in _OVMF_CANDIDATES if Path(c).exists() and Path(v).exists()),
    _OVMF_CANDIDATES[0],
)


def _normalize_boot_type(value) -> str:
    bt = str(value or "").strip().lower()
    if bt in ("uefi", "efi"):
        return "uefi"
    if bt in ("bios", "legacy", "seabios"):
        return "bios"
    raise ValueError("boot_type must be 'bios' or 'uefi'")


def _get_boot_type(summary_root=None, name: str = "") -> str:
    """'uefi' if the domain XML loads OVMF (loader pflash / firmware='efi'), else 'bios'."""
    import xml.etree.ElementTree as ET
    root = summary_root
    if root is None:
        root = ET.fromstring(get_xml(name))
    os_el = root.find("./os")
    if os_el is None:
        return "bios"
    if (os_el.get("firmware") or "").lower() == "efi":
        return "uefi"
    loader = os_el.find("./loader")
    if loader is not None and (loader.text or "").strip():
        return "uefi"
    return "bios"


def _default_i440fx_machine() -> str:
    """Newest versioned pc-i440fx machine QEMU offers.

    The bare 'pc-i440fx' alias is rejected by libvirt here ("supports PCI
    but no PCI controller added") even with an explicit pci-root
    controller, while the versioned name (e.g. pc-i440fx-stonking on
    QEMU 11) defines fine - so discover it instead of hard-coding.
    """
    try:
        r = subprocess.run(["qemu-system-x86_64", "-machine", "help"],
                           capture_output=True, text=True, timeout=30)
        for line in (r.stdout or "").splitlines():
            tok = line.strip().split()[0].rstrip(",") if line.strip() else ""
            if tok.startswith("pc-i440fx-"):
                return tok
    except Exception:
        pass
    return "pc-i440fx"


def _set_boot_type(name: str, boot_type: str) -> None:
    """Rewrite firmware/machine in the INACTIVE domain XML and redefine it.

    UEFI = q35 machine + OVMF pflash loader/nvram (needed for GPT/EFI images
    such as Home Assistant OS, which hang at SeaBIOS' "Booting from Hard
    Disk..." under BIOS). BIOS = i440fx machine, no loader/nvram.
    Switching machine types invalidates the old PCI <address> assignments,
    so they are stripped and libvirt reassigns them on define. Boot order
    and all devices/disks/networks are preserved. The VM must be shut off
    (enforced by the caller) - this only changes how it boots next time;
    it does not convert the guest disk between MBR and GPT.
    """
    import xml.etree.ElementTree as ET
    bt = _normalize_boot_type(boot_type)
    r = _virsh("dumpxml", "--inactive", name, timeout=60)
    root = ET.fromstring(r.stdout)
    os_el = root.find("./os")
    if os_el is None:
        raise RuntimeError("Domain XML has no <os> element")
    type_el = os_el.find("./type")
    if type_el is None:
        raise RuntimeError("Domain XML has no <os><type> element")

    # Preserve an existing NVRAM path so switching back/forth reuses the
    # same UEFI variables file instead of orphaning it.
    old_nvram = os_el.find("./nvram")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("_") or "vm"
    nvram_path = (old_nvram.text or "").strip() if old_nvram is not None else ""
    if not nvram_path:
        nvram_path = f"/var/lib/libvirt/qemu/nvram/{slug}_VARS.fd"

    if bt == "uefi":
        if not Path(OVMF_CODE).exists() or not Path(OVMF_VARS_TEMPLATE).exists():
            raise RuntimeError(f"UEFI firmware not found ({OVMF_CODE} / {OVMF_VARS_TEMPLATE}). Install the ovmf (Debian/Ubuntu) or edk2-ovmf (Fedora/RHEL) package.")
        os_el.set("firmware", "efi")
        type_el.set("machine", "q35")
        # libvirt refuses UEFI without ACPI ("UEFI requires ACPI on this
        # architecture") - panel/virt-install VMs have it, hand-made ones
        # may not, so ensure it rather than failing the whole switch.
        features_el = root.find("./features")
        if features_el is None:
            features_el = ET.Element("features")
            root.insert(list(root).index(os_el) + 1, features_el)
        if features_el.find("./acpi") is None:
            features_el.insert(0, ET.Element("acpi"))
    else:
        os_el.attrib.pop("firmware", None)
        type_el.set("machine", _default_i440fx_machine())
        # Secure-boot SMM only makes sense with UEFI firmware.
        features = root.find("./features")
        if features is not None:
            smm = features.find("./smm")
            if smm is not None:
                features.remove(smm)

    for tag in ("loader", "nvram", "firmware"):
        for e in os_el.findall(f"./{tag}"):
            os_el.remove(e)

    if bt == "uefi":
        loader = ET.Element("loader", {"readonly": "yes", "type": "pflash"})
        loader.text = OVMF_CODE
        nvram = ET.Element("nvram", {"template": OVMF_VARS_TEMPLATE})
        nvram.text = nvram_path
        idx = list(os_el).index(type_el) + 1
        os_el.insert(idx, loader)
        os_el.insert(idx + 1, nvram)

    # q35 needs a PCIe root controller; i440fx needs a plain PCI root.
    # Drop ALL existing pci/sata controllers (incl. the pcie-root-port /
    # pcie-to-pci-bridge / sata controllers libvirt auto-added for q35,
    # which are invalid on i440fx and vice-versa) and insert a single root
    # controller - libvirt re-adds any root ports/chips the new machine
    # needs on define, and reassigns device PCI addresses.
    devices = root.find("./devices")
    if devices is not None:
        want_model = "pcie-root" if bt == "uefi" else "pci-root"
        insert_at = 0
        for c in list(devices.findall("./controller")):
            if c.get("type") in ("pci", "sata"):
                insert_at = min(insert_at, list(devices).index(c)) if insert_at else list(devices).index(c)
                devices.remove(c)
        devices.insert(insert_at, ET.Element(
            "controller", {"type": "pci", "index": "0", "model": want_model}))
        if bt == "bios":
            # libvirt auto-adds an itco watchdog for q35/UEFI domains;
            # i440fx rejects it ("only part of q35 machine"). Libvirt
            # re-adds it when switching back to UEFI.
            for wd in list(devices.findall("./watchdog")):
                if wd.get("model") == "itco":
                    devices.remove(wd)
        # Strip PCI/USB <address> assignments: slot layout differs between
        # i440fx and q35, and libvirt reassigns them cleanly on define.
        for parent in list(root.iter()):
            for child in list(parent):
                if child.tag == "address":
                    parent.remove(child)

    xml_str = ET.tostring(root, encoding="unicode", xml_declaration=True)
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, dir="/tmp") as tf:
        tf.write(xml_str)
        tmp = tf.name
    try:
        _virsh("define", tmp, timeout=60)
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def _get_machine_type(summary_root=None, name: str = "") -> Optional[str]:
    import xml.etree.ElementTree as ET
    root = summary_root
    if root is None:
        root = ET.fromstring(get_xml(name))
    type_el = root.find("./os/type")
    return type_el.get("machine") if type_el is not None else None


def _set_boot_order(name: str, order: List[str]) -> None:
    """Rewrite <boot> entries in the INACTIVE domain XML and redefine it.
    Works whether the VM is running (affects next boot) or shut off."""
    import xml.etree.ElementTree as ET
    allowed = {"hd", "cdrom", "network", "floppy"}
    clean = []
    for o in order or []:
        o = str(o).strip().lower()
        if o in allowed and o not in clean:
            clean.append(o)
    if not clean:
        raise ValueError("boot_order must contain at least one device (hd/cdrom/network/floppy)")
    r = _virsh("dumpxml", "--inactive", name, timeout=60)
    root = ET.fromstring(r.stdout)
    os_el = root.find("./os")
    if os_el is None:
        raise RuntimeError("Domain XML has no <os> element")
    for b in os_el.findall("./boot"):
        os_el.remove(b)
    # insert boot elements after <type>
    type_el = os_el.find("./type")
    idx = list(os_el).index(type_el) + 1 if type_el is not None else 0
    for i, dev in enumerate(clean, start=1):
        el = ET.Element("boot", {"order": str(i), "dev": dev})
        os_el.insert(idx, el)
        idx += 1
    if os_el.find("./bootmenu") is None:
        bm = ET.Element("bootmenu", {"enable": "yes"})
        os_el.insert(idx, bm)
    xml_str = ET.tostring(root, encoding="unicode", xml_declaration=True)
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, dir="/tmp") as tf:
        tf.write(xml_str)
        tmp = tf.name
    try:
        _virsh("define", tmp, timeout=60)
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def _get_boot_order(summary_root=None, name: str = "") -> List[str]:
    import xml.etree.ElementTree as ET
    root = summary_root
    if root is None:
        root = ET.fromstring(get_xml(name))
    os_el = root.find("./os")
    boots = []  # (doc_index, order_attr_or_None, dev)
    if os_el is not None:
        for idx, b in enumerate(os_el.findall("./boot")):
            o = b.get("order")
            boots.append((idx, int(o) if o and o.isdigit() else None, b.get("dev") or ""))
    if any(o is not None for _, o, _ in boots):
        boots.sort(key=lambda x: (x[1] if x[1] is not None else 99, x[0]))
    # else: no order attributes -> document order IS the boot order
    return [d for _, _, d in boots if d]


def _dom_state(name: str) -> str:
    r = _virsh("domstate", name, check=False)
    return r.stdout.strip().lower() if r.returncode == 0 else "unknown"


def summarize_vm(name: str) -> Dict[str, Any]:
    import xml.etree.ElementTree as ET
    xml = get_xml(name)
    root = ET.fromstring(xml)

    def _int_path(path, default=None):
        el = root.find(path)
        if el is None or el.text is None:
            return default
        try:
            return int(el.text.strip())
        except Exception:
            return default

    # <memory> may be unit='KiB' (virt-install) or MiB (after virsh setmem) - respect the unit!
    _mem_el = root.find("./memory")
    mem_mb = None
    if _mem_el is not None and _mem_el.text:
        try:
            _val = int(_mem_el.text.strip())
            _unit = (_mem_el.get("unit") or "KiB").lower()
            _mult = {"b": 1, "bytes": 1, "kib": 1024, "kb": 1000, "mib": 1024**2, "mb": 1000**2,
                     "gib": 1024**3, "gb": 1000**3, "tib": 1024**4}.get(_unit, 1024)
            mem_mb = round(_val * _mult / 1048576)
        except Exception:
            mem_mb = None
    disks = []
    cdrom = None
    for d in root.findall("./devices/disk"):
        target = d.find("./target")
        dev = target.get("dev") if target is not None else ""
        dtype = d.get("type")
        device = d.get("device") or "disk"
        src_el = d.find("./source")
        source = ""
        if src_el is not None:
            source = src_el.get("file") or src_el.get("dev") or ""
        _driver = d.find("./driver")
        entry = {"target": dev, "type": dtype, "device": device, "source": source,
                 "format": _driver.get("type") if _driver is not None else None}
        if device == "cdrom":
            cdrom = entry
        elif source:
            entry["size_bytes"] = None
            # qemu-img directly often can't read pool files as the panel user; virsh can.
            try:
                r = _virsh("domblkinfo", name, dev, check=False, timeout=20)
                for line in r.stdout.splitlines():
                    if line.strip().lower().startswith("capacity:"):
                        entry["size_bytes"] = int(line.split(":", 1)[1].strip()) or None
                        break
            except Exception:
                pass
            if not entry.get("size_bytes"):
                try:
                    r = subprocess.run(["qemu-img", "info", "--output=json", source], capture_output=True, text=True, timeout=20)
                    if r.returncode == 0:
                        entry["size_bytes"] = int(json.loads(r.stdout).get("virtual-size") or 0) or None
                except Exception:
                    pass
        disks.append(entry)

    networks = []
    for iface in root.findall("./devices/interface"):
        src = iface.find("./source")
        itype = iface.get("type")
        networks.append({
            "network": src.get("network") if src is not None else None,
            "bridge": src.get("bridge") if src is not None else None,
            "source": ((src.get("dev") or src.get("interface")) if src is not None else None),
            "type": itype,
            "mac": (iface.find("./mac").get("address") if iface.find("./mac") is not None else None),
        })

    graphics = None
    g = root.find("./devices/graphics")
    if g is not None:
        graphics = {"type": g.get("type"), "port": g.get("port"), "listen": g.get("listen")}

    autostart = None
    try:
        info = _virsh("dominfo", name, check=False)
        for line in info.stdout.splitlines():
            if line.strip().lower().startswith("autostart"):
                autostart = "enable" in line.lower()
    except Exception:
        pass

    return {
        "name": name,
        "state": _dom_state(name),
        "vcpus": _int_path("./vcpu"),
        "memory_mb": mem_mb,
        "disks": disks,
        "cdrom": cdrom,
        "networks": networks,
        "graphics": graphics,
        "autostart": autostart,
        "persistent": True,
        "boot_order": _get_boot_order(root),
        "boot_type": _get_boot_type(root),
        "machine": _get_machine_type(root),
    }


def edit_vm(name: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Edit a VM in place. spec may contain: new_name, memory_mb, vcpus,
    autostart (bool), disk_gb (grow main disk), iso_path (""=detach, null=leave).
    Applies live+config where possible; collects per-step results/warnings.
    """
    if not available():
        raise RuntimeError("libvirt (virsh) is not available")
    current = summarize_vm(name)
    running = current["state"] in ("running", "paused")
    results: List[str] = []
    warnings: List[str] = []

    def _try(args, ok_msg, warn_prefix):
        r = _virsh(*args, check=False, timeout=120)
        if r.returncode == 0:
            results.append(ok_msg)
        else:
            warnings.append(f"{warn_prefix}: {(r.stderr or r.stdout).strip()[:300]}")
        return r

    # --- Precondition checks (before changing anything) ---
    new_name = (spec.get("new_name") or "").strip() or None
    if new_name and new_name != name:
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", new_name):
            raise ValueError("Invalid VM name (letters, numbers, -, _, . only)")
        if running:
            raise ValueError("Cannot rename a running VM. Shut it down first, then edit the name.")
    boot_type = None
    if spec.get("boot_type") is not None:
        boot_type = _normalize_boot_type(spec["boot_type"])
        if boot_type != (current.get("boot_type") or "bios") and running:
            raise ValueError("Cannot change boot type while the VM is running. Shut it down first, then change Boot type (BIOS/UEFI) here.")
    main_disk = next((d for d in current["disks"] if d["device"] != "cdrom" and d["source"]), None)
    disk_gb = spec.get("disk_gb")
    if disk_gb is not None and main_disk and main_disk.get("size_bytes"):
        if int(disk_gb) * 1024**3 < main_disk["size_bytes"]:
            raise ValueError("Disk can only grow from the panel, not shrink. Pick a size >= current.")
    iso_path = spec.get("iso_path")  # None = leave, "" = detach, else path
    staged_iso = None
    if iso_path:
        staged_iso = _stage_iso_for_hypervisor(str(iso_path))  # raises if not found

    # --- Rename ---
    final_name = name
    if new_name and new_name != name:
        r = _virsh("rename", name, new_name, check=False, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"Rename failed: {(r.stderr or r.stdout).strip()}")
        results.append(f"Renamed {name} -> {new_name}")
        final_name = new_name
        name = new_name

    # --- Memory --- (virsh setmem/setmaxmem take KiB, NOT MiB!)
    if spec.get("memory_mb") is not None and int(spec["memory_mb"]) != (current.get("memory_mb") or 0):
        mb = int(spec["memory_mb"])
        if mb < 128:
            raise ValueError("Memory must be at least 128 MB")
        kib = mb * 1024
        if running:
            _try(["setmaxmem", name, str(kib), "--live"], f"Memory max set live to {mb} MB", "setmaxmem live")
            _try(["setmaxmem", name, str(kib), "--config"], f"Memory max set in config to {mb} MB", "setmaxmem config")
            _try(["setmem", name, str(kib), "--live"], f"Memory set live to {mb} MB", "setmem live (guest balloon may need time)")
            _try(["setmem", name, str(kib), "--config"], f"Memory set in config to {mb} MB", "setmem config")
        else:
            _try(["setmaxmem", name, str(kib), "--config"], f"Memory max set to {mb} MB", "setmaxmem")
            _try(["setmem", name, str(kib), "--config"], f"Memory set to {mb} MB", "setmem")

    # --- vCPUs ---
    if spec.get("vcpus") is not None and int(spec["vcpus"]) != (current.get("vcpus") or 0):
        n = int(spec["vcpus"])
        if n < 1 or n > 64:
            raise ValueError("vCPUs must be between 1 and 64")
        if running:
            _try(["setvcpus", name, str(n), "--live"], f"vCPUs set live to {n}", "setvcpus live")
            _try(["setvcpus", name, str(n), "--config"], f"vCPUs set in config to {n}", "setvcpus config")
        else:
            _try(["setvcpus", name, str(n), "--config"], f"vCPUs set to {n}", "setvcpus")

    # --- Autostart ---
    if spec.get("autostart") is not None and bool(spec["autostart"]) != bool(current.get("autostart")):
        if spec["autostart"]:
            _try(["autostart", name], "Autostart enabled", "autostart")
        else:
            _try(["autostart", "--disable", name], "Autostart disabled", "autostart disable")

    # --- Disk grow (main disk) ---
    if disk_gb is not None and main_disk:
        target_gb = int(disk_gb)
        cur_bytes = main_disk.get("size_bytes") or 0
        if target_gb * 1024**3 > cur_bytes:
            if running:
                r = _try(["blockresize", name, main_disk["target"], f"{target_gb}G"],
                     f"Disk {main_disk['target']} grown to {target_gb} GB (grow the partition/filesystem inside the guest to use it)",
                     "disk resize")
                if r.returncode != 0:
                    warnings.append("Tip: shut the VM down and retry the resize — offline it is done with qemu-img, which always works.")
            else:
                # Offline VM: virsh blockresize requires a running domain
                # ("domain is not running"), so resize the image directly.
                # Guests like HAOS expand their data partition on next boot.
                src = main_disk.get("source") or ""
                try:
                    _resize_staged_disk(src, target_gb)
                    results.append(f"Disk {main_disk['target']} grown offline to {target_gb} GB (if the guest filesystem doesn't auto-expand, grow its partition inside the guest)")
                except Exception as e:
                    warnings.append(f"disk resize (offline): {str(e)[:300]}")

    # --- Network (first interface) ---
    if spec.get("network") is not None:
        try:
            nets_now = list_networks()
            cur_coded = coded_network_for(current, nets_now)
            want_coded = str(spec["network"]).strip() or "nat:default"
            if want_coded != cur_coded:
                want = parse_network_spec(want_coded)
                cur_ifaces = current.get("networks") or []
                cur_iface = cur_ifaces[0] if cur_ifaces else None
                modes = (["--live"] if running else []) + ["--config"]
                # detach old interface first (by MAC when available)
                if cur_iface:
                    old_type = cur_iface.get("type") or "network"
                    # virsh wants e.g. network/bridge/hostdev
                    detach_args = ["detach-interface", final_name, "--type", old_type]
                    if cur_iface.get("mac"):
                        detach_args += ["--mac", cur_iface["mac"]]
                    elif cur_iface.get("network"):
                        detach_args += ["--source", cur_iface["network"]]
                    elif cur_iface.get("bridge"):
                        detach_args += ["--source", cur_iface["bridge"]]
                    elif cur_iface.get("source"):
                        detach_args += ["--source", cur_iface["source"]]
                    for mode in modes:
                        _try(detach_args + [mode], f"Old network interface detached ({mode})", f"detach-interface {mode}")
                if want["kind"] != "none":
                    # XML attach-device: explicit mode='bridge' for macvtap
                    # (this virsh build has no --mode flag on attach-interface,
                    #  and the default would be VEPA instead of bridge).
                    import xml.sax.saxutils as _xmlmod
                    _n = _xmlmod.escape(want["name"])
                    if want["kind"] == "bridge":
                        _iface_xml = f"<interface type='bridge'><source bridge='{_n}'/><model type='virtio'/></interface>"
                    elif want["kind"] == "macvtap":
                        _iface_xml = f"<interface type='direct'><source dev='{_n}' mode='bridge'/><model type='virtio'/></interface>"
                    else:
                        _iface_xml = f"<interface type='network'><source network='{_n}'/><model type='virtio'/></interface>"
                    import tempfile as _tf
                    with _tf.NamedTemporaryFile("w", suffix=".xml", delete=False, dir="/tmp") as _tfh:
                        _tfh.write(_iface_xml)
                        _attach_tmp = _tfh.name
                    try:
                        for mode in modes:
                            _try(["attach-device", final_name, _attach_tmp, mode],
                                 f"Network attached: {want_coded} ({mode})", f"attach-device {mode}")
                    finally:
                        try:
                            os.unlink(_attach_tmp)
                        except Exception:
                            pass
                    if want["kind"] == "macvtap":
                        warnings.append("macvtap/bridged VMs sit directly on your LAN (own IP from your router) and bypass the host firewall/UFW — that's expected for bridged networking")
                else:
                    results.append("Network interface removed (no networking)")
                # Verify result (live-detach of macvtap can lag until next boot)
                try:
                    after = summarize_vm(final_name)
                    after_count = len(after.get("networks") or [])
                    expected = 0 if want["kind"] == "none" else 1
                    if after_count != expected:
                        warnings.append(
                            f"Network change may not be fully live yet — the VM currently shows "
                            f"{after_count} interface(s) (expected {expected}). "
                            f"If the VM is running, shut it down and start it again to apply cleanly. "
                            f"Current interfaces: {after.get('networks')}")
                except Exception:
                    pass
        except Exception as e:
            warnings.append(f"network change: {e}")

    # --- Boot order ---
    if spec.get("boot_order") is not None:
        try:
            _set_boot_order(final_name, spec["boot_order"])
            results.append(f"Boot order set to: {', '.join([str(b).lower() for b in spec['boot_order']])}")
        except Exception as e:
            warnings.append(f"boot order: {e}")

    # --- ISO / CD-ROM ---
    cdrom = current.get("cdrom")
    if iso_path == "":
        if cdrom:
            dev = cdrom["target"] or "hda"
            if running:
                _try(["detach-disk", name, dev, "--live"], f"ISO detached ({dev})", "detach live")
            _try(["detach-disk", name, dev, "--config"], f"ISO detached in config ({dev})", "detach config")
        else:
            results.append("No ISO was attached; nothing to detach")
    elif staged_iso:
        import tempfile
        import xml.sax.saxutils as _xml
        if cdrom:
            dev = cdrom["target"] or "hda"
            bus_el = "ide"
            xml_str = (
                "<disk type='file' device='cdrom'><driver name='qemu' type='raw'/>"
                f"<source file='{_xml.escape(staged_iso)}'/><target dev='{_xml.escape(dev)}' bus='{bus_el}'/><readonly/></disk>"
            )
            with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as tf:
                tf.write(xml_str)
                tmp = tf.name
            try:
                if running:
                    _try(["update-device", name, tmp, "--live"], "ISO changed (live)", "update-device live")
                _try(["update-device", name, tmp, "--config"], f"ISO set to {staged_iso}", "update-device config")
            finally:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
        else:
            _try(["attach-disk", name, staged_iso, "hda", "--type", "cdrom", "--mode", "readonly"],
                 f"ISO attached: {staged_iso}", "attach-disk")

    # --- Boot type (BIOS ⇄ UEFI) - last, so it captures every other
    # inactive-XML change above; requires the VM shut off (checked upfront).
    if boot_type is not None and boot_type != (current.get("boot_type") or "bios"):
        try:
            _set_boot_type(final_name, boot_type)
            if boot_type == "uefi":
                results.append("Boot type set to UEFI (q35 + OVMF) - takes effect on next start. NOTE: this does not convert the guest disk; an OS installed in legacy BIOS/MBR mode still will not boot, and vice-versa.")
            else:
                results.append("Boot type set to BIOS (legacy SeaBIOS/i440fx) - takes effect on next start. NOTE: this does not convert the guest disk; an OS installed in UEFI/GPT mode (e.g. Home Assistant OS) will not boot under BIOS.")
        except Exception as e:
            warnings.append(f"boot type: {e}")

    return {"ok": True, "name": final_name, "results": results, "warnings": warnings}



# --- VM templates (full-copy clones) ---
TEMPLATE_DIR = POOL_DIR / "templates"
VM_TEMPLATES_META_DIR = _DATA_DIR / "vm-templates"


def _tpl_slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-._") or "template"
    return slug


def _tpl_meta_path(slug: str) -> Path:
    return VM_TEMPLATES_META_DIR / f"{_tpl_slug(slug)}.json"


def create_vm_template(source_vm: str, template_name: str) -> Dict[str, Any]:
    summary = summarize_vm(source_vm)
    state = (summary.get("state") or "").lower()
    if state in ("running", "paused"):
        raise ValueError(f"VM '{source_vm}' is running - shut it down first, then make the template (offline disk copy).")
    main_disk = next((d for d in summary.get("disks") or [] if d.get("device") != "cdrom" and d.get("source")), None)
    if not main_disk:
        raise ValueError(f"VM '{source_vm}' has no disk image to template")
    slug = _tpl_slug(template_name or source_vm)
    if _tpl_meta_path(slug).exists():
        raise ValueError(f"A VM template named '{slug}' already exists")
    src = Path(main_disk["source"])
    dest = TEMPLATE_DIR / f"{slug}.qcow2"
    def _sudo(*args, timeout=1800):
        return _run(["sudo", "-n", *args], timeout=timeout)
    _sudo("mkdir", "-p", str(TEMPLATE_DIR), timeout=30)
    _sudo("qemu-img", "convert", "-O", "qcow2", str(src), str(dest), timeout=1800)
    _sudo("chown", "libvirt-qemu:kvm", str(dest), timeout=30)
    _sudo("chmod", "644", str(dest), timeout=30)
    try:
        coded_net = coded_network_for(summary, list_networks())
    except Exception:
        coded_net = "nat:default"
    meta = {
        "slug": slug,
        "name": str(template_name or slug),
        "source_vm": source_vm,
        "disk_path": str(dest),
        "size_bytes": _disk_virtual_size(str(dest)),
        "config": {
            "memory_mb": summary.get("memory_mb") or 2048,
            "vcpus": summary.get("vcpus") or 2,
            "network": coded_net,
            "boot_order": summary.get("boot_order") or ["hd", "cdrom", "network"],
            "boot_type": summary.get("boot_type") or "bios",
        },
    }
    VM_TEMPLATES_META_DIR.mkdir(parents=True, exist_ok=True)
    _tpl_meta_path(slug).write_text(json.dumps(meta, indent=2))
    return meta


def list_vm_templates() -> List[Dict[str, Any]]:
    out = []
    if not VM_TEMPLATES_META_DIR.exists():
        return out
    for mf in sorted(VM_TEMPLATES_META_DIR.glob("*.json")):
        try:
            meta = json.loads(mf.read_text())
        except Exception:
            continue
        meta["missing"] = not _pool_exists(meta.get("disk_path") or "")
        out.append(meta)
    out.sort(key=lambda m: (m.get("name") or "").lower())
    return out


def get_vm_template(slug: str) -> Dict[str, Any]:
    mf = _tpl_meta_path(slug)
    if not mf.exists():
        raise FileNotFoundError(f"VM template not found: {slug}")
    return json.loads(mf.read_text())


def delete_vm_template(slug: str) -> Dict[str, Any]:
    meta = get_vm_template(slug)
    dest = Path(meta.get("disk_path") or "")
    # Only ever delete inside the templates pool dir
    try:
        if dest and TEMPLATE_DIR.resolve() in dest.resolve().parents:
            _run(["sudo", "-n", "/usr/bin/rm", "-f", "--", str(dest)], timeout=60, check=False)
    except Exception:
        pass
    try:
        _tpl_meta_path(slug).unlink()
    except Exception:
        pass
    return {"ok": True, "slug": slug}


def clone_vm_template_disk(meta: Dict[str, Any], vm_name: str, target_disk_gb=None) -> str:
    """Full-copy clone of a template disk into imports/<vm>.qcow2."""
    src = Path(meta.get("disk_path") or "")
    if not src.is_file() and not _pool_exists(str(src)):
        raise FileNotFoundError(f"Template disk missing: {src}")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(vm_name or "vm")).strip("_") or "vm"
    dest_dir = POOL_DIR / "imports"
    dest = dest_dir / f"{slug}.qcow2"
    def _sudo(*args, timeout=1800):
        return _run(["sudo", "-n", *args], timeout=timeout)
    _sudo("mkdir", "-p", str(dest_dir), timeout=30)
    _sudo("qemu-img", "convert", "-O", "qcow2", str(src), str(dest), timeout=1800)
    _sudo("chown", "libvirt-qemu:kvm", str(dest), timeout=30)
    _sudo("chmod", "644", str(dest), timeout=30)
    if target_disk_gb:
        _resize_staged_disk(str(dest), int(target_disk_gb))
    return str(dest)


def list_os_variants():
    if not shutil.which("osinfo-query"):
        return []
    r = _run(["osinfo-query", "os", "-f", "short-id,name"], check=False)
    if r.returncode != 0:
        return []
    out = []
    for line in r.stdout.strip().splitlines()[2:]:
        parts = line.split(None, 1)
        if len(parts) == 2:
            out.append({"id": parts[0].strip(), "name": parts[1].strip()})
    # limit to keep payload sane
    return out[:500]


def list_isos():
    """Installer ISO images found in the usual locations (for the Create-VM
    ISO picker). Returns [{path, name, size, dir}] sorted by dir/name."""
    home = Path.home()
    dirs = []
    for d in (home / "isos", home / "iso's", Path("/var/lib/libvirt/images/isos"), Path("/srv/isos")):
        if d.is_dir() and d not in dirs:
            dirs.append(d)
    out = []
    seen = set()
    for d in dirs:
        try:
            entries = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        for f in entries:
            if not f.is_file() or f.suffix.lower() not in (".iso", ".img"):
                continue
            rp = str(f)
            if rp in seen:
                continue
            seen.add(rp)
            try:
                size = f.stat().st_size
            except OSError:
                size = 0
            out.append({"path": rp, "name": f.name, "size": size, "dir": str(d)})
    return out
