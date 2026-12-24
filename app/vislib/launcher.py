"""Opening and stopping the app; the desktop shortcut.

* ``open_app(url)``: Microsoft Edge as an app window (``--app=``: no tabs, no address bar),
  the default browser when Edge is missing or this is not Windows.
* ``stop()``: `vl stop`: asks the server named in ``data/server.json`` to shut down (the
  same POST the app uses, with its header) and waits until the process has ended.
* ``make_shortcut()`` / ``shortcut_target()``: "Offline Visual Library" on the desktop, pointing
  at ``Start Library.bat`` of this folder. After the library moves it follows (``follow``; also
  `vl doctor --fix`).
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from . import log, paths
from .trouble import trouble

SHORTCUT_NAME = "Offline Visual Library.lnk"
START_BAT = "Start Library.bat"
ICON = Path("app") / "assets" / "library.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class LauncherError(RuntimeError):
    pass


# ------------------------------------------------------------------ app window

OURS = ("PYTHON", "UV_", "VL_", "HF_", "TRANSFORMERS_", "TORCH_", "PYTORCH_", "CUDA_CACHE_")


def outside_env() -> dict[str, str]:
    """The environment for a program that is not part of the library: without what the wrappers
    set for our own Python, uv and models, which would mislead every program started from there."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(OURS)}


def _outside(*command: str) -> None:
    """Start such a program. Its folder is Windows' own: one that kept the library's as its
    current folder (a browser goes on running) would hold a stick back from being removed."""
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # noqa: S603
                     close_fds=True, env=outside_env(), cwd=os.environ.get("SystemRoot"))


def open_app(url: str) -> str:
    """Open ``url`` in an Edge app window; returns "edge" or "browser"."""
    if os.name == "nt":
        from . import screenshot  # noqa: PLC0415

        try:
            edge = screenshot.edge_exe()
        except Exception:  # noqa: BLE001 - no Edge: the default browser
            edge = None
        if edge is not None:
            try:
                _outside(str(edge), f"--app={url}")
                return "edge"
            except OSError as e:
                log.get("vislib.launcher").warning("Edge did not start: %s", e)
        try:
            system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
            _outside(str(system / "rundll32.exe"), "url.dll,FileProtocolHandler", url)
            return "browser"
        except OSError as e:
            log.get("vislib.launcher").warning("the default browser did not start: %s", e)
    webbrowser.open(url)
    return "browser"


# ------------------------------------------------------------------ stop

def _post_shutdown(port: int) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback, never a proxy
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"", method="POST",
                                 headers={"X-Visual-Library": "1"})
    with opener.open(req, timeout=15) as r:
        r.read()


def _state() -> dict[str, Any] | None:
    from . import server  # noqa: PLC0415

    try:
        d = json.loads(server.server_state_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and int(d.get("pid", 0)) > 0 else None
    except (OSError, ValueError, TypeError):
        return None


def _created_at(pid: int) -> float | None:
    """When a process started (Unix time), or None if unknown."""
    if os.name != "nt":
        return None
    k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [ctypes.c_ulonglong() for _ in range(4)]
        if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return None
        return t[0].value / 1e7 - 11644473600  # FILETIME (100 ns since 1601) -> Unix time
    finally:
        k.CloseHandle(h)


def _same_process(st: dict[str, Any]) -> bool:
    """Is the process with server.json's pid the one that wrote it? A pid reused by another
    program after a reboot or crash started after the file's time stamp."""
    from datetime import datetime  # noqa: PLC0415

    born = _created_at(int(st["pid"]))
    try:
        started = datetime.fromisoformat(str(st.get("started_at", "")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return born is None
    return born is None or born <= started + 5


def stop(wait_s: float | None = None) -> dict[str, Any]:
    """Stop the running library server. The server stops a running update cleanly on its way out
    (up to ``server.STOP_WAIT_S``), so this waits longer than that."""
    from . import server  # noqa: PLC0415

    wait_s = server.STOP_WAIT_S + 30 if wait_s is None else wait_s
    d = server.running_server()
    # server.json that came along with a copied folder names the other folder's server: not ours to stop
    st = _state() if d is None and not server.other_folder() else None
    if st is not None and server._pid_alive(int(st["pid"])) and _same_process(st):
        for _ in range(5):  # starting or busy: ask again for a few seconds
            time.sleep(1)
            d = server.running_server()
            if d is not None:
                break
        else:
            raise LauncherError("the library did not answer (it may be starting or busy); try again in a moment")
    if d is None:
        state = server.server_state_file()
        stale = state.is_file()
        if stale:
            try:
                state.unlink()  # runtime-only file of a server that is gone
            except OSError:
                pass
        return {"ok": True, "was_running": False, "removed_stale_state": stale}
    pid, port = int(d["pid"]), int(d["port"])
    try:
        _post_shutdown(port)
    except TimeoutError:
        pass  # the request was sent; the wait below tells whether it worked
    except OSError as e:
        if server._pid_alive(pid):
            raise LauncherError(f"the server did not accept the stop request ({trouble(e)})") from e
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if not server._pid_alive(pid):
            return {"ok": True, "was_running": True, "pid": pid, "port": port}
        time.sleep(0.2)
    raise LauncherError(f"the server (pid {pid}) is still running after {int(wait_s)} s")


# ------------------------------------------------------------------ desktop shortcut

def desktop_dir() -> Path:
    """The user's desktop (follows a OneDrive-redirected desktop)."""
    if os.name != "nt":
        return Path.home() / "Desktop"
    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) != 0:  # type: ignore[attr-defined]
        raise LauncherError("cannot find the desktop folder")
    return Path(buf.value)


def shortcut_path() -> Path:
    return desktop_dir() / SHORTCUT_NAME


def _powershell(script: str, env: dict[str, str]) -> str:
    """Run a fixed PowerShell script; values travel in environment variables, never in the code."""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script],  # noqa: S603
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                       env={**os.environ, **env}, creationflags=NO_WINDOW, check=False)
    if r.returncode != 0:
        lines = [x.strip() for x in (r.stderr or r.stdout).splitlines() if x.strip()]
        raise LauncherError(lines[0] if lines else f"PowerShell failed ({r.returncode})")
    return r.stdout.strip()


# The window of the start is minimised (7): it only has to be there. The argument tells
# Start Library.bat so: when it has a question, it asks in a window that can be seen.
_MAKE = (
    "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "trap{[Console]::Error.WriteLine($_.Exception.Message);exit 1};"
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:VL_LNK);"
    "$s.TargetPath=$env:VL_TARGET;$s.Arguments='-Minimised';$s.WorkingDirectory=$env:VL_WORKDIR;"
    "$s.IconLocation=$env:VL_ICON;$s.Description='Open the Visual Library';$s.WindowStyle=7;$s.Save()"
)
_READ = (
    "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "trap{[Console]::Error.WriteLine($_.Exception.Message);exit 1};"
    "(New-Object -ComObject WScript.Shell).CreateShortcut($env:VL_LNK).TargetPath"
)


def make_shortcut(where: Path | None = None, root: Path | None = None) -> Path:
    """The shortcut for this library, or for the one in ``root``."""
    if os.name != "nt":
        raise LauncherError("desktop shortcuts are made on Windows only")
    root = root or paths.root()
    target = root / START_BAT
    if not target.is_file():
        raise LauncherError(f"{START_BAT} is missing from the library folder")
    lnk = (where or desktop_dir()) / SHORTCUT_NAME
    icon = root / ICON
    _powershell(_MAKE, {"VL_LNK": str(lnk), "VL_TARGET": str(target), "VL_WORKDIR": str(root),
                        "VL_ICON": f"{icon},0" if icon.is_file() else f"{target},0"})
    if not lnk.is_file():
        raise LauncherError("the shortcut was not created")
    log.get("vislib.launcher").info("desktop shortcut made")
    return lnk


def shortcut_target(lnk: Path | None = None) -> str | None:
    """Where the desktop shortcut points (None when there is none)."""
    lnk = lnk or shortcut_path()
    if os.name != "nt" or not lnk.is_file():
        return None
    return _powershell(_READ, {"VL_LNK": str(lnk)}) or None


def shortcut_state(lnk: Path | None = None) -> str:
    """"none", "here" (this folder's Start Library.bat), "gone" (its target no longer exists:
    the folder moved) or "other" (another library copy that still exists)."""
    t = shortcut_target(lnk)
    if t is None:
        return "none"
    if paths.same_path(t, paths.root() / START_BAT):
        return "here"
    return "other" if os.path.isfile(t) else "gone"


def follow(old: Path | str, new: Path | None = None, where: Path | None = None) -> bool:
    """The library has moved from ``old`` to ``new`` (default: here): the desktop shortcut that
    opened it there opens it here. One that opens anything else is left alone. True: changed."""
    t = shortcut_target((where or desktop_dir()) / SHORTCUT_NAME)
    if t is None or not paths.same_path(t, Path(old) / START_BAT):
        return False
    make_shortcut(where, new)
    return True


def shortcut_ok(lnk: Path | None = None) -> bool | None:
    """True: points at this folder's Start Library.bat; False: elsewhere; None: no shortcut."""
    s = shortcut_state(lnk)
    return None if s == "none" else s == "here"


def remove_shortcut(where: Path | None = None) -> bool:
    lnk = (where or desktop_dir()) / SHORTCUT_NAME
    if lnk.is_file():
        lnk.unlink()
        return True
    return False

