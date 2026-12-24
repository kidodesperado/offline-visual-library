"""Config files: library.toml (portable) and machine.toml (this PC).

Safety under tests: with ``VL_TESTING=1`` loading config from the real
library root is refused, and watch folders outside the temp root are refused.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import drives, paths


class ConfigError(RuntimeError):
    pass


# One class for every test-safety refusal, raised by paths.root() and by this module.
TestingSafetyError = paths.TestingSafetyError


def _check_root_allowed(root: Path) -> None:
    if paths.testing() and (paths.same_path(root, paths.code_root()) or paths.same_real_path(root, paths.code_root())):
        raise TestingSafetyError(
            f"VL_TESTING=1: refusing to load config from the real library root {root}"
        )


def _read_toml(f: Path) -> dict[str, Any]:
    try:
        with f.open("rb") as fh:
            return tomllib.load(fh)
    except UnicodeDecodeError as e:  # changed by a program that writes in the letters of this PC, as PowerShell does
        raise ConfigError(f"{f.name} is not saved as UTF-8") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{f.name} is not valid TOML: {e}") from e


def load_library() -> dict[str, Any]:
    root = paths.root()
    _check_root_allowed(root)
    f = root / "library.toml"
    if not f.is_file():
        raise ConfigError(f"library.toml missing in {root}")
    return _read_toml(f)


def load_machine() -> dict[str, Any]:
    """machine.toml; a missing file means no watch folders."""
    root = paths.root()
    _check_root_allowed(root)
    f = root / "machine.toml"
    return _read_toml(f) if f.is_file() else {}


@dataclass(frozen=True)
class Watch:
    kind: str
    path: Path
    collection: str | None = None
    mode: str | None = None
    own: bool = False  # a folder of the user's own, not a download pile: always copied, never cleaned up
    mixed: bool = False  # one part of a folder that can hold anything (kind "auto"): it takes its share only
    # the sorted files of one add (vislib.inbox), never from machine.toml: the add's id, and for
    # each file (rel_key of its path in here) the path it had in what the user dropped
    batch: str | None = None
    came_from: dict[str, str] = field(default_factory=dict, compare=False, repr=False)

    @property
    def key(self) -> str:
        """Stable id of this watch folder for the hash cache: kind + short hash of its path
        (case-insensitive). No absolute path is stored; a new PC simply starts a new cache."""
        norm = os.path.normcase(os.path.normpath(str(self.path))).rstrip("\\/")
        k = f"{self.kind}:{hashlib.sha1(norm.encode('utf-8')).hexdigest()[:12]}"
        return f"add:{self.batch}:{k}" if self.batch else k


def expand_user_path(raw: str) -> Path:
    if raw == "~" or raw.startswith(("~/", "~\\")):
        home = Path(os.environ.get("USERPROFILE") or Path.home())
        return Path(os.path.normpath(home / raw[2:])) if len(raw) > 1 else home
    return Path(os.path.normpath(raw))


SOURCE_KINDS = ("books", "films", "games", "folders")
WATCH_KINDS = (*SOURCE_KINDS, "auto")  # auto: whatever is in the folder, each file by its own importer
IMPORT_MODES = ("copy", "move")


def watch_folders(machine: dict[str, Any] | None = None) -> list[Watch]:
    """Watch folders from machine.toml, validated: one per ``[[watch]]``, one of
    each kind on the same path for ``kind = "auto"`` (``importers.mixed`` shares the files out).

    The user's own folders (``folders``, ``auto`` and any entry with ``own = true``, which the
    app writes for each folder added in it) are always copied: ``mode = "move"`` is refused there.
    """
    return [w for entry in watch_entries(machine) for w in entry]


def watch_entries(machine: dict[str, Any] | None = None) -> list[tuple[Watch, ...]]:
    """The same, one tuple per ``[[watch]]`` table in the order of the file."""
    m = load_machine() if machine is None else machine
    out: list[tuple[Watch, ...]] = []
    entries = m.get("watch", []) or []
    if not isinstance(entries, list):
        raise ConfigError("machine.toml: [[watch]] must be a list of tables")
    for i, w in enumerate(entries, start=1):
        where = f"machine.toml [[watch]] #{i}"
        if not isinstance(w, dict) or "kind" not in w or "path" not in w:
            raise ConfigError(f"{where} needs kind and path")
        kind, raw = str(w["kind"]), str(w["path"])
        if kind not in WATCH_KINDS:
            raise ConfigError(f"{where}: kind must be one of {', '.join(WATCH_KINDS)}, not {kind!r}")
        if not (raw == "~" or raw.startswith(("~/", "~\\")) or os.path.isabs(raw)):
            raise ConfigError(f"{where}: path must be absolute or start with ~, not {raw!r}")
        mode = w.get("mode")
        if mode is not None and mode not in ("copy", "move"):
            raise ConfigError(f"{where}: mode must be copy or move, not {mode!r}")
        own = w.get("own", False)
        if not isinstance(own, bool):
            raise ConfigError(f"{where}: own must be true or false, not {own!r}")
        own = own or kind in ("folders", "auto")
        if own:
            if mode == "move":
                raise ConfigError(f"{where}: plain folders are always copied, never moved (remove mode = \"move\")")
            mode = "copy"
        p = expand_user_path(raw)
        r = paths.root()
        inside = paths.is_within(p, r) or paths.is_within(paths.real(p), paths.real(r))
        contains = paths.is_within(r, p) or paths.is_within(paths.real(r), paths.real(p))
        if contains or (not paths.testing() and not inside and paths.overlaps_real(p, r)):
            raise ConfigError(f"{where}: a watch folder cannot contain the library (it would import the library "
                              f"itself): {p}")
        if paths.testing() and not inside:
            raise TestingSafetyError(f"VL_TESTING=1: refusing watch folder outside the temp root: {p}")
        if inside and not paths.testing():
            raise ConfigError(f"{where}: a watch folder cannot be inside the library: {p}")
        collection = w.get("collection")
        if kind in ("folders", "auto"):
            collection = check_collection(str(collection if collection is not None else p.name), where)
        watch = Watch(kind="folders" if kind == "auto" else kind, path=p, collection=collection, mode=mode, own=own,
                      mixed=kind == "auto")
        parts = [Watch(kind=k, path=p, mode=mode, own=True, mixed=True) for k in SOURCE_KINDS if k != "folders"] if kind == "auto" else []
        out.append((*parts, watch))
    for a_i, entry in enumerate(out):  # entries are compared, never the parts of an "auto" one
        a = entry[-1]
        for b in (e[-1] for e in out[a_i + 1:]):
            if paths.is_within(a.path, b.path) or paths.is_within(b.path, a.path):
                raise ConfigError(f"machine.toml: watch folders overlap: {a.path} and {b.path}")
            if a.kind == b.kind == "folders" and str(a.collection).casefold() == str(b.collection).casefold():
                raise ConfigError(f"machine.toml: two folders watches have the collection {a.collection!r}; "
                                  f"give each its own collection = \"...\"")
    return out


RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def collection_problem(name: str) -> str | None:
    """Why Windows cannot have a folder with this name, as a sentence for the user (None: it can)."""
    name = paths.nfc(name).strip()
    bad = re.search(r'[\\/:*?"<>|\x00-\x1f\x7f\ud800-\udfff]', name)
    if not name:
        return "Give the folder a name."
    if bad:
        c = bad.group()
        return f"A folder name can't have {c} in it." if "!" <= c <= "~" else "A folder name can't have control characters in it."
    if name.endswith("."):
        return "A folder name can't end with a dot."
    if len(name) > 100:
        return "That folder name is too long: 100 letters at most."
    if name.split(".")[0].strip().casefold() in RESERVED_NAMES:
        return f"Windows keeps the name {name} for itself. Choose another one."
    return None


def check_collection(name: str, where: str = "machine.toml") -> str:
    """A folders collection is a folder name inside the library (sources/folders/<name>/):
    it must be a valid, short Windows folder name."""
    name = paths.nfc(name).strip()
    if collection_problem(name):
        raise ConfigError(f"{where}: collection {name!r} is not a usable folder name (no \\ / : * ? \" < > |, "
                          f"not CON/PRN/AUX/NUL/COM1-9/LPT1-9, at most 100 characters, no dot at the end)")
    return name


def import_mode(machine: dict[str, Any] | None = None) -> str:
    m = load_machine() if machine is None else machine
    mode = str((m.get("import") or {}).get("mode", "copy"))
    if mode not in IMPORT_MODES:
        raise ConfigError(f"machine.toml import.mode must be copy or move, not {mode!r}")
    return mode


def effective_mode(w: Watch, machine: dict[str, Any] | None = None) -> str:
    """The import mode for one watch folder: its own mode, else import.mode."""
    return w.mode or import_mode(machine)


# --- library.toml, typed and validated --------------------------------------------

@dataclass(frozen=True)
class Disk:
    min_free_gb: float  # the floor of the drive this library is on (see _floor_here)
    warn_free_gb: float
    budget_gb: float  # how big the library may grow here (see _limit_here)
    cache_gb: float
    floor_key: str = "disk.min_free_gb"  # the setting that floor comes from, for messages


def _floor_here(disk: Disk, other: float) -> Disk:
    """``disk.min_free_gb`` keeps Windows' own drive from filling up. A library on any other
    drive (a copy on a stick, one moved to a second disk) only keeps ``disk.min_free_other_gb``."""
    if drives.is_system(str(paths.root())):
        return disk
    return replace(disk, min_free_gb=other, warn_free_gb=max(other, min(disk.warn_free_gb, 2 * other)),
                   floor_key="disk.min_free_other_gb")


def _limit_here(disk: Disk) -> Disk:
    """``disk.budget_gb`` is meant for Windows' own drive. The user may allow more on this PC
    (``[disk] budget_gb`` in machine.toml, set in the app: ``disklimit``), and a library on any
    other drive may fill it."""
    try:
        mine = (load_machine().get("disk") or {}).get("budget_gb")
    except (ConfigError, AttributeError):  # said where the watched folders are read
        mine = None
    if isinstance(mine, (int, float)) and not isinstance(mine, bool) and 0 < mine < 1e6:
        return replace(disk, budget_gb=float(mine))
    if disk.floor_key == "disk.min_free_gb":
        return disk
    return replace(disk, budget_gb=shutil.disk_usage(paths.long_path(paths.root())).total // 1024**3)


@dataclass(frozen=True)
class Settings:
    name: str
    disk: Disk
    host: str
    port: int
    workers_cpu: int
    workers_gpu: int
    thumb_size: int
    thumb_format: str
    models: dict[str, str]
    books: dict[str, float]


def _get(lib: dict[str, Any], dotted: str, typ: type | tuple[type, ...]) -> Any:
    cur: Any = lib
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConfigError(f"library.toml: {dotted} is missing")
        cur = cur[part]
    if isinstance(cur, bool) or not isinstance(cur, typ):
        raise ConfigError(f"library.toml: {dotted} has the wrong type ({type(cur).__name__})")
    return cur


def settings(lib: dict[str, Any] | None = None) -> Settings:
    """library.toml as typed settings. The defaults live in the file; a missing or invalid
    key is an error that names the key (code does not invent values)."""
    lib = load_library() if lib is None else lib
    num = (int, float)
    disk = Disk(*(float(_get(lib, f"disk.{k}", num)) for k in ("min_free_gb", "warn_free_gb", "budget_gb", "cache_gb")))
    other = float(_get(lib, "disk.min_free_other_gb", num))
    if min(disk.min_free_gb, disk.warn_free_gb, disk.budget_gb, disk.cache_gb, other) < 0:
        raise ConfigError("library.toml: [disk] values cannot be negative")
    if disk.warn_free_gb < disk.min_free_gb:
        raise ConfigError("library.toml: disk.warn_free_gb must be at least disk.min_free_gb")
    disk = _limit_here(_floor_here(disk, other))
    host = _get(lib, "server.host", str)
    if host not in ("127.0.0.1", "localhost"):
        raise ConfigError(f"library.toml: server.host must be 127.0.0.1 (the app is local only), not {host!r}")
    port = _get(lib, "server.port", int)
    if not 1024 <= port <= 65535:
        raise ConfigError(f"library.toml: server.port must be 1024-65535, not {port}")
    cpu, gpu = _get(lib, "workers.cpu", int), _get(lib, "workers.gpu", int)
    if not 1 <= cpu <= 64 or gpu not in (0, 1):
        raise ConfigError("library.toml: workers.cpu must be 1-64 and workers.gpu 0 or 1")
    size, fmt = _get(lib, "thumbs.size", int), _get(lib, "thumbs.format", str)
    if not 64 <= size <= 2048 or fmt not in ("webp", "jpg"):
        raise ConfigError("library.toml: thumbs.size must be 64-2048 and thumbs.format webp or jpg")
    models = {k: str(v) for k, v in (_get(lib, "models", dict)).items()}
    for k, v in models.items():
        if v and (not re.fullmatch(r"[A-Za-z0-9._-]+", v) or v in (".", "..")):
            raise ConfigError(f"library.toml: models.{k} must be a folder name under models/, not {v!r}")
    books = {k: float(v) for k, v in (_get(lib, "books", dict)).items()
             if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return Settings(name=str(_get(lib, "library.name", str)), disk=disk, host=host, port=port, workers_cpu=cpu,
                    workers_gpu=gpu, thumb_size=size, thumb_format=fmt, models=models, books=books)


@dataclass(frozen=True)
class Machine:
    mode: str
    watches: tuple[Watch, ...]
    gpu_device: int
    backup_mirror: Path | None


def machine_settings(machine: dict[str, Any] | None = None) -> Machine:
    """machine.toml with its defaults: no file = no watch folders, mode copy, GPU 0 (CPU mode
    is automatic without an NVIDIA GPU), no backup mirror."""
    m = load_machine() if machine is None else machine
    gpu = (m.get("gpu") or {}).get("device", 0)
    if isinstance(gpu, bool) or not isinstance(gpu, int) or gpu < 0:
        raise ConfigError(f"machine.toml: gpu.device must be 0 or more, not {gpu!r}")
    mirror_raw = (m.get("backup") or {}).get("mirror")
    mirror = expand_user_path(str(mirror_raw)) if mirror_raw else None
    if mirror is not None and paths.is_within(mirror, paths.root()):
        raise ConfigError("machine.toml: backup.mirror must be outside the library (another disk)")
    return Machine(mode=import_mode(m), watches=tuple(watch_folders(m)), gpu_device=gpu, backup_mirror=mirror)
