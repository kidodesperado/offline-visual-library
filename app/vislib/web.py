"""The web interface's build tools: a portable Node in runtime/node,
used only to build app/web into app/web/dist (committed, so the app runs without Node).

Nothing lands outside the library: npm's cache, config, global prefix, AppData and temp
folders all point into runtime/node-data. Node is the official Windows zip, checked against
the SHA-256 pinned here and against nodejs.org's SHASUMS256.txt.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import config, paths

NODE_VERSION = "26.15.0"  # Active LTS on 2026-12-15
NODE_ZIP = f"node-v{NODE_VERSION}-win-x64.zip"
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ZIP}"
SHASUMS_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/SHASUMS256.txt"
NODE_SHA256 = "879421a4c4fc4c77a55c8e12ac1e1dadb3c4d4a52292d89d86a853468ba97f53"


class WebError(RuntimeError):
    pass


def node_dir() -> Path:
    return paths.root() / "runtime" / "node"


def node_exe() -> Path:
    return node_dir() / "node.exe"


def npm_cli() -> Path:
    return node_dir() / "node_modules" / "npm" / "bin" / "npm-cli.js"


def data_dir() -> Path:
    """npm's cache, configs, global prefix and the AppData/temp folders of the build."""
    return paths.root() / "runtime" / "node-data"


def web_dir() -> Path:
    return paths.root() / "app" / "web"


def node_version() -> str | None:
    if not node_exe().is_file():
        return None
    try:
        p = subprocess.run([str(node_exe()), "--version"], capture_output=True, text=True, timeout=30, check=False,
                           env=env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    return p.stdout.strip().lstrip("v") or None


def env() -> dict[str, str]:
    """The environment for node and npm: everything they write stays in the library."""
    d = data_dir()
    e = dict(os.environ)
    for k in list(e):
        if k.lower().startswith("npm_config_"):
            del e[k]  # a global npm setting must not leak in
    e.update({
        "PATH": str(node_dir()) + os.pathsep + e.get("PATH", ""),
        "npm_config_cache": str(d / "cache"),
        "npm_config_prefix": str(d / "prefix"),
        "npm_config_userconfig": str(d / "npmrc"),
        "npm_config_globalconfig": str(d / "npmrc-global"),
        "npm_config_update_notifier": "false",
        "npm_config_fund": "false",
        "npm_config_audit": "false",
        "npm_config_loglevel": "warn",
        "APPDATA": str(d / "appdata" / "Roaming"),
        "LOCALAPPDATA": str(d / "appdata" / "Local"),
        "TEMP": str(d / "tmp"),
        "TMP": str(d / "tmp"),
        "NODE_OPTIONS": "",
        "VITE_CJS_IGNORE_WARNING": "true",
        "NO_UPDATE_NOTIFIER": "1",
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
    })
    for sub in ("cache", "prefix", "appdata/Roaming", "appdata/Local", "tmp"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    for f in ("npmrc", "npmrc-global"):
        (d / f).touch(exist_ok=True)
    return e


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str, out: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "visual-library-setup"})
    with urllib.request.urlopen(req, timeout=60) as r, open(out, "wb") as f:  # noqa: S310 - pinned https URL
        shutil.copyfileobj(r, f, 1024 * 1024)


def install_node(say: Callable[[str], None] = print, force: bool = False) -> dict[str, Any]:
    """Download and unpack the pinned Node into runtime/node (about 40 MB download)."""
    if not force and node_version() == NODE_VERSION:
        return {"ok": True, "version": NODE_VERSION, "installed": False}
    stage = paths.cache_dir() / "downloads"
    stage.mkdir(parents=True, exist_ok=True)
    z = stage / NODE_ZIP
    if not (z.is_file() and _sha256(z) == NODE_SHA256):
        say(f"Downloading Node {NODE_VERSION} (about 40 MB) ...")
        _fetch(NODE_URL, z)
    sums = stage / f"SHASUMS256-{NODE_VERSION}.txt"
    _fetch(SHASUMS_URL, sums)
    listed = {ln.split()[1]: ln.split()[0] for ln in sums.read_text(encoding="utf-8").splitlines() if len(ln.split()) == 2}
    got = _sha256(z)
    if got != NODE_SHA256 or listed.get(NODE_ZIP) != NODE_SHA256:
        z.unlink(missing_ok=True)
        raise WebError(f"{NODE_ZIP}: checksum does not match (got {got[:12]}, nodejs.org lists "
                       f"{str(listed.get(NODE_ZIP))[:12]}, pinned {NODE_SHA256[:12]})")
    dest = node_dir()
    tmp = dest.with_name("node.partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    top = f"node-v{NODE_VERSION}-win-x64/"
    base = os.path.realpath(tmp)
    with zipfile.ZipFile(z) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if not name.startswith(top) or name == top:
                continue
            target = os.path.realpath(os.path.join(tmp, name[len(top):]))
            if not target.startswith(base + os.sep):
                raise WebError(f"zip entry escapes the folder: {info.filename}")
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as fin, open(target, "wb") as fout:
                shutil.copyfileobj(fin, fout, 1024 * 1024)
    if dest.exists():
        shutil.rmtree(dest)  # an older or broken copy (rebuildable from the zip)
    tmp.rename(dest)
    z.unlink(missing_ok=True)
    sums.unlink(missing_ok=True)
    v = node_version()
    if v != NODE_VERSION:
        raise WebError(f"Node does not start after unpacking (reports {v!r})")
    say(f"Node {v} is in runtime/node.")
    return {"ok": True, "version": v, "installed": True}


def _run(args: list[str], say: Callable[[str], None], cwd: Path | None = None) -> None:
    cmd = [str(node_exe()), *args]
    p = subprocess.run(cmd, cwd=str(cwd or web_dir()), env=env(), check=False, capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    out = "\n".join(x for x in ((p.stdout or "").strip(), (p.stderr or "").strip()) if x)
    if p.returncode != 0:
        tail = "\n".join(out.splitlines()[-40:])
        raise WebError(f"{Path(args[0]).name} {' '.join(args[1:3])} failed (exit {p.returncode}):\n{tail}")
    for line in out.splitlines()[-15:]:
        say("  " + line)


def npm(args: list[str], say: Callable[[str], None] = print) -> None:
    _run([str(npm_cli()), *args], say)


def _lock_stamp() -> str:
    lock = web_dir() / "package-lock.json"
    return _sha256(lock) if lock.is_file() else ""


def ensure_packages(say: Callable[[str], None] = print, offline: bool = False) -> bool:
    """`npm ci` when node_modules is missing or older than package-lock.json. Returns True
    when it ran. --ignore-scripts: no package runs code at install time."""
    stamp_file = web_dir() / "node_modules" / ".vl-lock-sha256"
    if stamp_file.is_file() and stamp_file.read_text(encoding="utf-8").strip() == _lock_stamp():
        return False
    say("Installing the web interface's packages (npm ci) ...")
    npm(["ci", "--ignore-scripts", "--no-fund", "--no-audit", *(["--offline"] if offline else ["--prefer-offline"])], say)
    stamp_file.write_text(_lock_stamp(), encoding="utf-8")
    return True


def build(say: Callable[[str], None] = print, offline: bool = False) -> dict[str, Any]:
    """Type-check and build app/web into app/web/dist."""
    install_node(say)
    ensure_packages(say, offline)
    say("Checking types ...")
    _run([str(web_dir() / "node_modules" / "typescript" / "bin" / "tsc"), "--noEmit", "-p", "tsconfig.json"], say)
    say("Building ...")
    _run([str(web_dir() / "node_modules" / "vite" / "bin" / "vite.js"), "build"], say)
    dist = web_dir() / "dist"
    files = [p for p in dist.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    say(f"Built app/web/dist: {len(files)} files, {size / 1024:.0f} KB.")
    return {"ok": True, "files": len(files), "kb": round(size / 1024), "node": NODE_VERSION}


def dev(say: Callable[[str], None] = print, port: int = 5173) -> int:
    """Vite's dev server on 127.0.0.1 with hot reload; /api goes to the library server."""
    install_node(say)
    ensure_packages(say)
    e = env()
    e["VL_API_PORT"] = str(config.settings().port)
    say(f"Dev server: http://127.0.0.1:{port}/ (the library server must run: vl serve). Ctrl+C stops it.")
    return subprocess.call([str(node_exe()), str(web_dir() / "node_modules" / "vite" / "bin" / "vite.js"),
                            "--host", "127.0.0.1", "--port", str(port), "--strictPort"], cwd=str(web_dir()), env=e)


def status() -> dict[str, Any]:
    dist = web_dir() / "dist" / "index.html"
    return {"node": node_version(), "pinned": NODE_VERSION,
            "packages": (web_dir() / "node_modules").is_dir(), "dist": dist.is_file(),
            "lock": json.loads((web_dir() / "package-lock.json").read_text(encoding="utf-8")).get("lockfileVersion")
            if (web_dir() / "package-lock.json").is_file() else None}
