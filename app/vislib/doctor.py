"""`vl doctor`: health checks and safe repairs (checks grow with later tasks).

Every check returns status ok / warn / fail. ``fix=True`` applies only safe repairs:
missing folders, the Visual C++ DLLs in runtime/vcruntime, uv's own settings after a move,
data/.last_root.
"""

from __future__ import annotations

import importlib
import math
import os
import shutil
import site
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config, copyinfo, diskuse, gpu, packages, paths, vcruntime
from .trouble import said, told, trouble

GB = 1024**3

REQUIRED_DIRS = (
    "sources",
    "data/thumbs",
    "data/cache",
    "data/userdata/backups/db",
    "data/quarantine",
    "data/logs",
    "models",
)


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str
    fixed: list[str] = field(default_factory=list)


def _ok(name: str, detail: str) -> Check:
    return Check(name, "ok", detail)


def _warn(name: str, detail: str) -> Check:
    return Check(name, "warn", detail)


def _fail(name: str, detail: str) -> Check:
    return Check(name, "fail", detail)


def _uv() -> Path:
    return paths.runtime_dir() / "bin" / "uv.exe"


def _mend() -> str:
    """What to do when files of the program itself are damaged or missing. A copy the app made has
    nothing to repair itself with; one that was moved or copied by hand has."""
    return copyinfo.REPAIR if copyinfo.is_copy() and not _uv().is_file() else "Double-click Repair Library.bat."


# --- checks ----------------------------------------------------------------------

def check_root() -> Check:
    from . import opening  # noqa: PLC0415

    r = paths.root()
    why = opening.refusal()  # a network drive, also behind a letter; no right to write; a full drive
    if why:
        return _fail("root", why)
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        od = os.environ.get(env)
        if od and paths.is_within(r, od):
            return _warn("root", f"{r} is inside OneDrive. A program that keeps files in step with the internet can damage "
                                 "the library's database: close the library, then move its folder to a place outside OneDrive")
    if not (r / "library.toml").is_file():
        return _fail("root", f"library.toml missing in {r}")
    return _ok("root", str(r))


def check_moved(fix: bool) -> Check:
    """A new place is fine: nothing in the library stores where it is."""
    last = paths.read_last_root()
    cur = str(paths.root())
    if last is not None and paths.same_path(last, cur):
        return _ok("moved", "not moved since the last start")
    if last is None:
        c = _ok("moved", "first start here")
    elif paths.same_real_path(last, cur):
        # same folder reached another way (junction, symlink, subst): not a move
        c = _ok("moved", f"same folder as {last}")
    else:
        c = _ok("moved", f"opened at a new place, nothing to repair (it was in {last})")
    if fix:
        from . import relocate  # noqa: PLC0415

        relocate.note_root()
        if paths.same_path(paths.read_last_root() or "", cur):
            c.fixed.append("data/.last_root")
    return c


def _pyvenv_cfg() -> Path:
    return paths.runtime_dir() / "venv" / "pyvenv.cfg"


def _managed_python_home() -> Path | None:
    base = paths.runtime_dir() / "python"
    if not base.is_dir():
        return None
    # Skip uv's minor-version junction (cpython-3.12-...): its target is absolute and
    # points at the old folder after a move.
    cands = [d for d in base.glob("cpython-3.12.*") if not d.is_junction() and (d / "python.exe").is_file()]
    return max(cands, key=_python_version_key) if cands else None


def _python_version_key(d: Path) -> tuple[int, ...]:
    """cpython-3.12.16-windows-x86_64-none -> (3, 12, 16); numeric, so 3.12.16 > 3.12.9."""
    try:
        return tuple(int(x) for x in d.name.split("-")[1].split("."))
    except (IndexError, ValueError):
        return (0,)


def _really_within(child: Path | str, parent: Path | str) -> bool:
    """is_within after links and subst drives are resolved: uv's own link to its Python can
    point into the folder the library was copied from."""
    return paths.is_within(os.path.realpath(child), os.path.realpath(parent))


def check_runtime(fix: bool) -> Check:
    """Does this process run the library's own Python with the library's own packages, the way
    the wrappers start it? Nothing in that start knows where the library is."""
    rt = paths.runtime_dir()
    pydir, packs = rt / "python", packages.site_dir()
    problems: list[str] = []
    notes: list[str] = []
    fixed: list[str] = []
    if sys.version_info[:2] != (3, 12):
        problems.append(f"Python {sys.version.split()[0]}, expected 3.12")
    home = _managed_python_home()
    if home is None:
        problems.append(f"Python 3.12 missing in runtime/python. {_mend()}")
    elif not _really_within(sys.executable, pydir):
        problems.append(f"runs {sys.executable}, not the Python in runtime/python; start it with vl.cmd or vl.sh")
    if not any(paths.same_real_path(p, packs) for p in sys.path if p):
        problems.append("does not use the packages in runtime/venv; start it with vl.cmd or vl.sh")
    if site.ENABLE_USER_SITE:
        problems.append(f"uses this Windows user's own Python packages too ({site.getusersitepackages()})")
    # what Windows' registry adds for another Python of this PC comes last: untidy, not harmful
    here = paths.code_root()
    foreign = [p for p in sys.path if p and not paths.is_within(p, here) and not _really_within(p, here)]
    if foreign:
        notes.append("Python also looks outside the library: " + "; ".join(foreign))
    if home is not None and fix and _uv().is_file() and _refresh_uv(home):
        fixed.append("runtime/venv settings for uv")
    detail = f"Python {sys.version.split()[0]} in runtime/python, packages in runtime/venv"
    if problems:
        c = _fail("runtime", "; ".join(problems + notes))
    elif notes:
        c = _warn("runtime", "; ".join([detail, *notes]))
    else:
        c = _ok("runtime", detail)
    c.fixed = fixed
    return c


def _refresh_uv(home: Path) -> bool:
    """After a move uv would throw the whole environment away at its next `vl uv sync`, because
    runtime/venv still names the old place. Tell it the new one; the packages stay as they are.
    The app itself never reads this."""
    if paths.testing():  # tests never write the real runtime
        return False
    try:
        text = _pyvenv_cfg().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""
    old = next((v.strip() for k, _, v in (ln.partition("=") for ln in text.splitlines()) if k.strip() == "home"), "")
    if old and _really_within(old, home.parent) and (Path(old) / "python.exe").is_file():
        return False
    try:
        p = subprocess.run([str(_uv()), "venv", "--quiet", "--allow-existing",  # noqa: S603
                            "--python", str(home / "python.exe"), str(paths.runtime_dir() / "venv")],
                           capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def check_vcruntime(fix: bool = False) -> Check:
    """Windows' own Visual C++ runtime, else the library's copy of it (runtime/vcruntime)."""
    fixed: list[str] = []
    if fix:
        try:
            fixed = [f"runtime/vcruntime/{n}" for n in vcruntime.refresh()]
        except OSError as e:
            return _warn("vcruntime", f"the Visual C++ DLLs could not be copied into runtime/vcruntime: {trouble(e)}")
    s = vcruntime.status()
    name = f"Visual C++ runtime {s['version']}".strip()
    lacks = s["windows_lacks"]
    gone = [n for n in lacks if n in s["library_lacks"]]
    if gone:
        return _fail("vcruntime", f"Microsoft's Visual C++ runtime is missing ({', '.join(gone)}). "
                                  + (copyinfo.REPAIR if copyinfo.is_copy() else VC_REDIST_HINT))
    if s["library"]:
        return _ok("vcruntime", f"the library uses its own {name} (runtime/vcruntime): this Windows has "
                                + ("none" if len(lacks) == len(vcruntime.DLLS) else "no 64-bit " + ", ".join(lacks)))
    c = _ok("vcruntime", f"{name} from Windows")
    c.detail += ("; no copy for another PC yet (vl doctor --fix makes one)" if s["library_lacks"]
                 else "; the library's own copy is ready for a PC without it")
    c.fixed = fixed
    return c


VC_REDIST_HINT = (
    "Double-click Repair Library.bat: it downloads it for the library. Or install it for the whole PC, from "
    "https://aka.ms/vc14/vc_redist.x64.exe (Windows asks for an administrator)"
)


def _on_the_processor(torch: str | None, card: dict[str, Any] | None, drv: dict[str, Any]) -> Check:
    """The PyTorch without CUDA was installed. That is all right, unless the card could be used."""
    now = f"works on the processor, without a graphics card (PyTorch {torch})"
    main = str(drv.get("driver", "")).split(".")[0]
    old_driver = main.isdigit() and int(main) < gpu.DRIVER_MIN
    why = "driver" if card is None and old_driver else gpu.why_not(card)  # such a driver cannot tell what the card is
    if copyinfo.is_copy() or why in ("none", "old", "small"):
        return _ok("gpu", now)
    again = "then double-click Install Library.bat"
    if why == "driver":
        return _ok("gpu", f"{now}. {drv.get('name') or 'The NVIDIA card'} may make it much faster with a newer driver: this one is "
                          f"{drv.get('driver')}, {gpu.DRIVER_MIN} is needed. Install it with the NVIDIA app, {again}")
    return _warn("gpu", f"{now}. {card and card['name']} would make it much faster: close the library, {again}")


def check_gpu(
    probe_fn: Callable[[], dict[str, Any]] = gpu.probe,
    driver_fn: Callable[[], dict[str, Any]] = gpu.nvidia_driver,
    card_fn: Callable[[], dict[str, Any] | None] = gpu.card,
) -> Check:
    """Torch + CUDA + GPU: version, CUDA available, capability and arch list,
    a real matmul, free VRAM; detects CPU-only mode."""
    drv = driver_fn()
    r = probe_fn()
    drv_txt = f"driver {drv['driver']}" if drv.get("driver") else "no NVIDIA driver found"
    if "error" in r:
        msg = r["error"]
        if "out of memory" in msg.lower():
            return _warn("gpu", "the graphics card's memory is full at the moment; close games and other programs that use it")
        if r.get("hint") == "vcruntime":
            msg += "; Microsoft's Visual C++ runtime is probably missing. " + VC_REDIST_HINT
        return _fail("gpu", msg)
    if not r.get("cuda_available"):
        if not r.get("cuda_build"):
            return _on_the_processor(r.get("torch"), card_fn(), drv)
        if not drv.get("present"):
            return _warn("gpu", f"CPU-only mode: no NVIDIA GPU or driver; processing will be very slow (torch {r.get('torch')})")
        main = str(drv.get("driver", "")).split(".")[0]
        if main.isdigit() and int(main) < gpu.DRIVER_MIN:  # an old card may never get a newer one
            return _warn("gpu", f"CPU-only mode: {drv_txt} is older than this PyTorch needs ({gpu.DRIVER_MIN}); "
                                "processing will be very slow. If there is a newer one for this card, the NVIDIA app installs it")
        return _fail(
            "gpu",
            f"CPU-only mode: CUDA not available with {drv_txt} (torch {r.get('torch')}, CUDA {r.get('cuda_build')}); "
            "update the GPU driver with the NVIDIA app",
        )
    cap = tuple(r.get("capability") or ())
    sm = f"sm_{cap[0]}{cap[1]}" if len(cap) == 2 else "sm_?"
    archs = r.get("arch_list") or []
    if not gpu.covers(cap, archs):
        if len(cap) == 2 and cap < min(gpu.kernels(archs), default=(0, 0)):
            return _warn("gpu", f"CPU-only mode: {r.get('name')} ({sm}) is too old for this PyTorch (it needs "
                                f"sm_{'%d%d' % min(gpu.kernels(archs))} or newer); processing will be very slow")
        return _fail("gpu", f"this PyTorch build has no kernels for {r.get('name')} ({sm}); arch list {archs}")
    if r.get("vram_total_mb", gpu.SMALLEST_MB) < gpu.SMALLEST_MB:
        return _warn("gpu", f"CPU-only mode: {r.get('name')} has only {r['vram_total_mb'] / 1024:.1f} GB of memory, the search "
                            f"model needs {gpu.SMALLEST_MB / 1024:.1f}; processing will be very slow")
    err = r.get("matmul_max_err")
    if not isinstance(err, (int, float)) or not math.isfinite(err) or err > 1e-2:
        return _fail("gpu", f"GPU matmul gave wrong results (max error {err})")
    detail = (
        f"{r.get('name')} ({sm}), torch {r.get('torch')} (CUDA {r.get('cuda_build')}), {drv_txt}; "
        f"VRAM {r.get('vram_free_mb', 0) / 1024:.1f} of {r.get('vram_total_mb', 0) / 1024:.1f} GB free; "
        f"matmul ok, fp16 {r.get('fp16_tflops')} TFLOPS"
    )
    if r.get("vram_free_mb", 0) < 1024:
        return _warn("gpu", detail + "; less than 1 GB VRAM free: close games or other GPU apps")
    return _ok("gpu", detail)


def check_imports(quick: bool = False) -> Check:
    """Not ``quick``: the whole app, as its server does. A damaged file of the app or of Python
    itself is in no list that ``check_packages`` could compare."""
    v = sqlite3.sqlite_version_info
    if v < (3, 35, 0):
        return _fail("imports", f"SQLite {sqlite3.sqlite_version} too old (need 3.35+)")
    if not quick:
        try:
            importlib.import_module("vislib.server")
        except Exception as e:  # noqa: BLE001 - whatever it is, the app does not start
            return _fail("imports", f"the app does not start: {told(e)}. {_mend()}")
    return _ok("imports", ("core modules import" if quick else "the app imports") + f"; SQLite {sqlite3.sqlite_version}")


def check_packages(quick: bool = False) -> Check:
    """Every package pinned in app/uv.lock is installed at that version, with all its files
    (catches a half-finished sync and a copy of the library that is not whole)."""
    try:
        r = packages.check(files=not quick)
    except packages.PackagesError as e:
        return _fail("packages", str(e))
    if not r.ok:
        return _fail("packages", f"{r.text()}. {_mend()}")
    return _ok("packages", f"{r.total} locked packages installed" + ("" if quick else ", all their files present"))


def check_offline_env() -> Check:
    bad = [k for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE") if os.environ.get(k) != "1"]
    cr = paths.code_root()
    for var in ("HF_HOME", "TORCH_HOME", "CUDA_CACHE_PATH", "PYTORCH_KERNEL_CACHE_PATH"):
        v = os.environ.get(var, "")
        if not (v and (paths.is_within(v, cr) or paths.is_within(os.path.realpath(v), os.path.realpath(cr)))):
            bad.append(f"{var}={v or '(unset)'} outside the library")
    if bad:
        return _fail("offline", "offline environment not set: " + ", ".join(bad))
    return _ok("offline", "HF offline; model, torch and CUDA caches inside the library")


def check_dirs(fix: bool) -> Check:
    r = paths.root()
    missing = [d for d in REQUIRED_DIRS if not (r / d).is_dir()]
    if not missing:
        return _ok("dirs", "library folders present")
    if fix:
        for d in missing:
            (r / d).mkdir(parents=True, exist_ok=True)
        c = _ok("dirs", "created " + ", ".join(missing))
        c.fixed = list(missing)
        return c
    return _warn("dirs", "missing " + ", ".join(missing) + "; run vl doctor --fix")


def check_disk(lib: dict[str, Any], quick: bool) -> Check:
    try:
        disk = config.settings(lib).disk
    except config.ConfigError as e:
        return _fail("disk", str(e))
    min_free, warn_free, budget = disk.min_free_gb, disk.warn_free_gb, disk.budget_gb
    free = shutil.disk_usage(paths.root()).free / GB
    parts = [f"{free:.1f} GB free (floor {min_free:g}, warn {warn_free:g})"]
    status = "ok"
    if free < min_free:
        status = "fail"
    elif free < warn_free:
        status = "warn"
    if not quick:
        used = sum(p["bytes"] for p in diskuse.parts()) / GB  # a file with two names counts once
        parts.append(f"library {used:.1f} GB of {budget:g} GB budget")
        if used > budget:
            status = "fail"
    return Check("disk", status, "; ".join(parts))


def check_watch(machine: dict[str, Any]) -> Check:
    try:
        watches = [e[-1] for e in config.watch_entries(machine)]  # a folder for books and pictures once
    except config.TestingSafetyError:
        raise
    except (KeyError, TypeError, config.ConfigError) as e:
        return _fail("watch", str(e))
    if not watches:
        return _ok("watch", "no watched folders (files are added in the app)")
    missing = [str(w.path) for w in watches if not w.path.is_dir()]
    detail = f"{len(watches)} watched folder" + ("s" if len(watches) != 1 else "")
    if missing:
        return _warn("watch", detail + "; not found on this PC: " + "; ".join(missing))
    return _ok("watch", detail)


def check_import_mode(machine: dict[str, Any]) -> Check:
    try:
        return _ok("import_mode", config.import_mode(machine))
    except config.ConfigError as e:
        return _fail("import_mode", str(e))


# --- runner ----------------------------------------------------------------------

def check_db(quick: bool = False, fix: bool = False) -> Check:
    """``quick``: the schema and what the last full look found; reading a database of 1 GB takes
    from ten seconds to more than a minute. ``fix``: only the index for searching words is damaged:
    it is made new, from the texts in the database."""
    from . import db, dbcheck  # noqa: PLC0415

    p = db.db_path()
    if not p.exists():
        return _ok("db", "no database yet (created by the first import)")
    try:
        conn = db.connect(readonly=True)
    except (db.DatabaseError, sqlite3.Error) as e:
        return _fail("db", f"cannot open data/library.db: {e}")
    try:
        qc, kind = dbcheck.known() if quick else dbcheck.examine()
        v, latest = db.user_version(conn), db.latest_version()
    except (sqlite3.Error, OSError) as e:
        return _fail("db", f"data/library.db unreadable: {said(e)}")
    finally:
        conn.close()
    fixed: list[str] = []
    if kind == "search" and fix and v == latest:
        try:
            qc = dbcheck.mend_search()
        except (db.DatabaseError, sqlite3.Error, OSError) as e:
            return _fail("db", f"the index for searching words is damaged and could not be made new: {said(e)} "
                               "(close the library, then try again)")
        fixed = ["index for searching words"] if qc == "ok" else []
    if qc != "ok":
        return _fail("db", "the index for searching words is damaged; run vl doctor --fix" if kind == "search" else
                     f"integrity check failed: {qc} (do not write to it; see docs/troubleshooting.md)")
    if v > latest:
        return _fail("db", f"schema v{v} is newer than this app (v{latest})")
    if v < latest:
        return _warn("db", f"schema v{v}, the app will migrate it to v{latest} on next start (with a backup)")
    backups = sorted(db.backups_dir().glob("library-*.db")) if db.backups_dir().exists() else []
    read = "not read in full (--quick)" if quick else "integrity ok"
    c = _ok("db", f"schema v{v}, {read}, {len(backups)} automatic backup(s)")
    c.fixed = fixed
    return c


def check_backup() -> Check:
    """Age of the newest user data zip (last backup age)."""
    from . import backup  # noqa: PLC0415

    age = backup.age_days()
    if age is None:
        return _ok("backup", "no user data backup yet (the app makes one each day it runs)")
    newest = backup.latest()
    text = f"newest user data backup {newest.name if newest else ''}, {age:.0f} day(s) old"
    if age > 14 and newest is not None and backup.changed_since(newest):
        return _warn("backup", text + ", and the user data changed since; run vl backup")
    return _ok("backup", text)


def check_shortcut(fix: bool) -> Check:
    """The desktop shortcut, if there is one, must open this folder (it breaks when the folder moves)."""
    from . import launcher  # noqa: PLC0415

    try:
        state = launcher.shortcut_state()
    except (launcher.LauncherError, OSError) as e:
        return _warn("shortcut", f"cannot read the desktop shortcut: {said(e)}")
    if state == "none":
        return _ok("shortcut", "no desktop shortcut (vl shortcut makes one)")
    if state == "here":
        return _ok("shortcut", "desktop shortcut opens this library")
    if state == "other":  # a second copy (a backup on another drive) must not take the shortcut over
        return _ok("shortcut", "the desktop shortcut opens another copy of the library "
                               "(vl shortcut makes it open this one)")
    if fix:  # its folder is gone: the library moved here
        try:
            launcher.make_shortcut()
        except (launcher.LauncherError, OSError) as e:
            return _warn("shortcut", f"the desktop shortcut points elsewhere and could not be fixed: {said(e)}")
        c = _ok("shortcut", "desktop shortcut pointed elsewhere; now opens this library")
        c.fixed.append("desktop shortcut")
        return c
    return _warn("shortcut", "the desktop shortcut opens a folder that no longer exists; run vl doctor --fix")


def run(quick: bool = False, fix: bool = False) -> dict[str, Any]:
    checks: list[Check] = []
    try:
        lib = config.load_library()
        machine = config.load_machine()
    except config.ConfigError as e:
        checks.append(_fail("config", str(e)))
        return _result(checks)
    checks.append(check_root())
    try:
        config.settings(lib)
        config.machine_settings(machine)
    except config.ConfigError as e:
        checks.append(_fail("config", str(e)))
    else:
        checks.append(_ok("config", "library.toml and machine.toml valid"))
    checks.append(check_dirs(fix))
    checks.append(check_moved(fix))
    checks.append(check_runtime(fix))
    checks.append(check_vcruntime(fix))
    checks.append(check_imports(quick))
    checks.append(check_packages(quick))
    checks.append(check_offline_env())
    if quick or paths.testing():  # the probe imports torch in a child process: seconds, not ms
        checks.append(_ok("gpu", "not probed (--quick)" if quick else "not probed under tests"))
    else:
        checks.append(check_gpu())
    checks.append(check_db(quick, fix))
    checks.append(check_disk(lib, quick))
    checks.append(check_watch(machine))
    checks.append(check_import_mode(machine))
    checks.append(check_backup())
    if not (quick or paths.testing()):  # reading a .lnk starts PowerShell: about a second
        checks.append(check_shortcut(fix))
    return _result(checks)


def _result(checks: list[Check]) -> dict[str, Any]:
    return {
        "ok": all(c.status != "fail" for c in checks),
        "root": str(paths.root()),
        "checks": [asdict(c) for c in checks],
    }
