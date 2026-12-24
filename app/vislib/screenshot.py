"""`vl screenshot`: headless Microsoft Edge screenshot of a page.

Targets: an HTML file in the library, a full http://127.0.0.1 URL, or an app route like
``/stats`` (needs the running server, data/server.json).
Edge runs with its own profile in data/cache/edge-profile, so nothing is written to the
user's Edge profile; it never loads anything but the given local target.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from . import paths

EDGE_CANDIDATES = (
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe",
)


class ScreenshotError(RuntimeError):
    pass


def edge_exe() -> Path:
    for c in EDGE_CANDIDATES:
        p = Path(os.path.expandvars(c))
        if p.is_file():
            return p
    found = shutil.which("msedge")
    if found:
        return Path(found)
    raise ScreenshotError("Microsoft Edge not found")


def resolve_target(target: str) -> str:
    if target.startswith(("http://127.0.0.1", "http://localhost")):
        return target
    if target.startswith(("http://", "https://")):
        raise ScreenshotError("only local pages (127.0.0.1) can be screenshotted")
    p = Path(target)
    if not p.is_absolute():
        p = paths.root() / target
    if p.is_file():
        if not paths.is_within(p, paths.root()):
            raise ScreenshotError(f"{p} is outside the library")
        return p.resolve().as_uri()
    if target.startswith("/"):
        from . import server  # noqa: PLC0415

        d = server.running_server()  # not only server.json: it may have come along with a copied folder
        if d is None:
            raise ScreenshotError("the app server of this library is not running; start it first")
        return f"http://127.0.0.1:{int(d['port'])}{target}"
    raise ScreenshotError(f"not a file in the library, a local URL or an app route: {target}")


def default_out(url: str) -> Path:
    name = Path(urlparse(url).path).stem or "page"
    d = paths.cache_dir() / "screens"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.png"


def take(target: str, out: Path | None = None, width: int = 1400, height: int = 1800, timeout: float = 90) -> Path:
    url = resolve_target(target)
    out = out or default_out(url)
    if not out.is_absolute():  # relative to the library root, not to Edge's working folder
        out = paths.root() / out
    out = Path(os.path.abspath(out))
    if not paths.is_within(out, paths.root()):
        raise ScreenshotError(f"the screenshot must go inside the library: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    profile = paths.cache_dir() / "edge-profile"
    cmd = [
        str(edge_exe()), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
        "--disable-component-update", "--allow-file-access-from-files", f"--user-data-dir={profile}",
        f"--window-size={width},{height}", "--virtual-time-budget=5000", f"--screenshot={out}", url,
    ]
    detail = ""
    for _attempt in range(3):  # headless Edge sometimes exits without writing (profile still locked)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
            detail = (p.stderr or "").strip().splitlines()[-1:] or [""]
            detail = detail[0][:200]
        except subprocess.TimeoutExpired as e:
            raise ScreenshotError(f"Edge did not finish in {timeout:.0f} s") from e
        if out.is_file() and out.stat().st_size > 0:
            return out
        time.sleep(2)
    raise ScreenshotError(f"Edge wrote no screenshot ({detail})")
