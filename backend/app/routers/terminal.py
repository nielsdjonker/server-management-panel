import asyncio
import os
import pty
import fcntl
import struct
import termios
import json
import signal

from typing import Optional
from fastapi import APIRouter, WebSocket

from ..auth import verify_token_string, is_root_elevated

router = APIRouter(prefix="/api/terminal", tags=["terminal"])


def _set_winsize(fd, rows: int, cols: int):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


@router.websocket("/ws")
async def terminal_ws(websocket: WebSocket, token: str = "", cols: int = 120, rows: int = 30, mode: str = ""):
    payload = verify_token_string(token)
    if not payload or not payload.get("sub"):
        await websocket.close(code=4401)
        return
    want_root = (mode or "").lower() == "root"
    if want_root and not is_root_elevated():
        await websocket.close(code=4403)
        return

    await websocket.accept()

    # Sanitize size
    try:
        cols = max(20, min(400, int(cols)))
        rows = max(10, min(200, int(rows)))
    except Exception:
        cols, rows = 120, 30

    master_fd, slave_fd = pty.openpty()
    try:
        _set_winsize(slave_fd, rows, cols)
    except Exception:
        pass

    env = os.environ.copy()
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("COLORTERM", "truecolor")
    env.setdefault("HOME", "/home/voidserver")
    env.setdefault("SHELL", "/bin/bash")
    env.setdefault("LANG", "C.UTF-8")

    pid = os.fork()
    if pid == 0:
        # Child process
        try:
            os.close(master_fd)
            os.dup2(slave_fd, 0)
            os.dup2(slave_fd, 1)
            os.dup2(slave_fd, 2)
            if slave_fd > 2:
                os.close(slave_fd)
            if want_root:
                # sudo tickets are per-session: root-enable cached credentials
                # in THIS (uvicorn) session, so sudo must run before setsid().
                # The root helper then does setsid+ctty and execs the shell.
                helper = (
                    "import os, fcntl, termios\n"
                    "os.setsid()\n"
                    "try:\n fcntl.ioctl(0, termios.TIOCSCTTY, 0)\nexcept Exception:\n pass\n"
                    "os.chdir('/root')\n"
                    "_e=dict(os.environ); _e.update(HOME='/root', USER='root', LOGNAME='root', SHELL='/bin/bash')\n"
                    "os.execvpe('/bin/bash', ['/bin/bash','-l'], _e)\n"
                )
                os.execvpe("/usr/bin/sudo", ["/usr/bin/sudo", "-n", "/usr/bin/python3", "-c", helper], env)
            else:
                os.setsid()
                try:
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
                except Exception:
                    pass
                cwd = env.get("HOME", "/home/voidserver")
                try:
                    os.chdir(cwd)
                except Exception:
                    os.chdir("/")
                os.execvpe("/bin/bash", ["/bin/bash", "-l"], env)
        except Exception:
            os._exit(1)

    # Parent process
    os.close(slave_fd)

    # non-blocking master
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    closed = {"value": False}

    async def read_pty():
        try:
            while not closed["value"]:
                await asyncio.sleep(0.02)
                try:
                    data = os.read(master_fd, 65536)
                except BlockingIOError:
                    # check if child exited
                    try:
                        res = os.waitpid(pid, os.WNOHANG)
                        if res[0] != 0:
                            break
                    except Exception:
                        pass
                    continue
                except OSError:
                    break
                if not data:
                    break
                try:
                    await websocket.send_text(data.decode("utf-8", errors="ignore"))
                except Exception:
                    break
        except Exception:
            pass
        finally:
            closed["value"] = True

    async def write_pty():
        try:
            while not closed["value"]:
                msg = await websocket.receive()
                msg_type = msg.get("type")
                if msg_type == "websocket.disconnect":
                    break
                if "text" in msg and msg["text"] is not None:
                    text = msg["text"]
                    if text.startswith("{"):
                        try:
                            obj = json.loads(text)
                            if obj.get("type") == "resize":
                                r = max(10, min(200, int(obj.get("rows", rows))))
                                c = max(20, min(400, int(obj.get("cols", cols))))
                                try:
                                    _set_winsize(master_fd, r, c)
                                except Exception:
                                    pass
                                continue
                        except Exception:
                            pass
                    try:
                        os.write(master_fd, text.encode("utf-8"))
                    except OSError:
                        break
                elif "bytes" in msg and msg["bytes"] is not None:
                    try:
                        os.write(master_fd, msg["bytes"])
                    except OSError:
                        break
        except Exception:
            pass
        finally:
            closed["value"] = True

    t_read = asyncio.create_task(read_pty())
    t_write = asyncio.create_task(write_pty())
    done, pending = await asyncio.wait({t_read, t_write}, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()

    try:
        os.close(master_fd)
    except Exception:
        pass
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    try:
        await asyncio.sleep(0.05)
        os.waitpid(pid, os.WNOHANG)
    except Exception:
        pass
    try:
        await websocket.close()
    except Exception:
        pass


# ------------------------------------------------------ container terminal
# Interactive shell inside a Docker container (docker exec under a PTY),
# mirroring the host terminal websocket above. Used by the Terminal button
# next to Logs in the container/app Manage popups.

import re as _re
import subprocess as _subprocess


def _container_running(name: str) -> Optional[bool]:
    try:
        r = _subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", name],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            return None
        return r.stdout.strip().lower() == "true"
    except Exception:
        return None


@router.websocket("/container/ws")
async def container_terminal_ws(
    websocket: WebSocket,
    container: str = "",
    token: str = "",
    cols: int = 120,
    rows: int = 30,
    shell: str = "",
):
    async def _reject(code: int):
        # Accept first so the browser receives the specific close code
        # (4401/4404/4409) instead of a generic HTTP 403 handshake failure.
        try:
            await websocket.accept()
            await websocket.close(code=code)
        except Exception:
            pass

    payload = verify_token_string(token)
    if not payload or not payload.get("sub"):
        await _reject(4401)
        return
    name = (container or "").strip()
    if not name or not _re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", name):
        await _reject(4404)
        return
    state = _container_running(name)
    if state is None:
        await _reject(4404)
        return
    if not state:
        await _reject(4409)
        return

    await websocket.accept()

    try:
        cols = max(20, min(400, int(cols)))
        rows = max(10, min(200, int(rows)))
    except Exception:
        cols, rows = 120, 30

    master_fd, slave_fd = pty.openpty()
    try:
        _set_winsize(slave_fd, rows, cols)
    except Exception:
        pass

    sh = (shell or "").strip()
    exec_args = ["docker", "exec", "-it", "-e", "TERM=xterm-256color", "-e", "COLORTERM=truecolor", name]
    if sh:
        exec_args += [sh]
    else:
        # Prefer bash when the image has it, otherwise POSIX sh.
        exec_args += ["sh", "-c", "if command -v bash >/dev/null 2>&1; then exec bash; else exec sh; fi"]

    env = os.environ.copy()
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("COLORTERM", "truecolor")
    env.setdefault("HOME", "/home/voidserver")
    env.setdefault("LANG", "C.UTF-8")

    pid = os.fork()
    if pid == 0:
        try:
            os.close(master_fd)
            os.dup2(slave_fd, 0)
            os.dup2(slave_fd, 1)
            os.dup2(slave_fd, 2)
            if slave_fd > 2:
                os.close(slave_fd)
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except Exception:
                pass
            os.execvpe(exec_args[0], exec_args, env)
        except Exception:
            try:
                os.write(2, b"Could not start container shell (is docker installed?)\r\n")
            except Exception:
                pass
            os._exit(1)

    os.close(slave_fd)

    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    closed = {"value": False}

    async def read_pty():
        try:
            while not closed["value"]:
                await asyncio.sleep(0.02)
                try:
                    data = os.read(master_fd, 65536)
                except BlockingIOError:
                    try:
                        res = os.waitpid(pid, os.WNOHANG)
                        if res[0] != 0:
                            break
                    except Exception:
                        pass
                    continue
                except OSError:
                    break
                if not data:
                    break
                try:
                    await websocket.send_text(data.decode("utf-8", errors="ignore"))
                except Exception:
                    break
        except Exception:
            pass
        finally:
            closed["value"] = True

    async def write_pty():
        try:
            while not closed["value"]:
                msg = await websocket.receive()
                msg_type = msg.get("type")
                if msg_type == "websocket.disconnect":
                    break
                if "text" in msg and msg["text"] is not None:
                    text = msg["text"]
                    if text.startswith("{"):
                        try:
                            obj = json.loads(text)
                            if obj.get("type") == "resize":
                                r = max(10, min(200, int(obj.get("rows", rows))))
                                c = max(20, min(400, int(obj.get("cols", cols))))
                                try:
                                    _set_winsize(master_fd, r, c)
                                except Exception:
                                    pass
                                continue
                        except Exception:
                            pass
                    try:
                        os.write(master_fd, text.encode("utf-8"))
                    except OSError:
                        break
                elif "bytes" in msg and msg["bytes"] is not None:
                    try:
                        os.write(master_fd, msg["bytes"])
                    except OSError:
                        break
        except Exception:
            pass
        finally:
            closed["value"] = True

    t_read = asyncio.create_task(read_pty())
    t_write = asyncio.create_task(write_pty())
    done, pending = await asyncio.wait({t_read, t_write}, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()

    try:
        os.close(master_fd)
    except Exception:
        pass
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    try:
        await asyncio.sleep(0.05)
        os.waitpid(pid, os.WNOHANG)
    except Exception:
        pass
    try:
        await websocket.close()
    except Exception:
        pass
