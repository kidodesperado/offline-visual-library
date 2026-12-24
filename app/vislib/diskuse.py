"""What takes the space, and what may go: in words for the user, with real numbers.

* ``parts()``: the library's folder in eight parts a person can tell apart.
* ``room()``: how much is free on the library's drive and why the app stops where it stops.
* ``clear()``: empties the temporary files. Only ``data/cache`` is ever touched, and there only
  what is made again by itself; marks and notes (the pause of the descriptions, where copies
  are) and everything a running program holds stay.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Any

from . import config, log, paths

GB = 1024**3
# id, title, what it is; the folders (first match wins) are in _part_of
PARTS: tuple[tuple[str, str, str], ...] = (
    ("originals", "Originals", "Your books, pictures and videos in full size. The app never changes or deletes them."),
    ("thumbs", "Small pictures", "What the grid shows. Made again if they are missing."),
    ("database", "Search, tags and descriptions", "The database, with everything you set yourself."),
    ("models", "Search by meaning and descriptions", "The AI models you have downloaded. They work without the internet."),
    ("app", "The app", "The app itself with the programs it needs."),
    ("repair", "Repair files", "Kept so that Repair Library works without the internet."),
    ("backups", "Backups", "Your tags, lists and notes, and the database as it was before updates of the app. Old ones go by themselves."),
    ("cache", "Temporary files", "Can be cleared: made again when needed."),
)
# data/cache: these stay. The pause and state of the descriptions, notes about copies, stop
# signals of running programs, the graphics driver's compiled programs (a slow start without)
KEEP = ("describe-", "copy-", "db-", "update-stop-", "cuda", "tmp")
YOUNG_S = 600  # a file written this recently may still be in use


def _part_of(rel: str) -> str:
    """The part a file belongs to, from its path below the library's folder (/ between)."""
    top, _, rest = rel.partition("/")
    if top == "data":
        first = rest.partition("/")[0]
        if first in ("cache", "logs"):
            return "cache"
        if first in ("thumbs", "pack"):
            return "thumbs"
        if first == "inbox":  # files that are being added, on their way there (vislib.inbox)
            return "originals"
        return "backups" if first == "userdata" else "database"
    if top == "runtime" and rest.startswith("uv-cache/"):
        return "repair"
    return {"sources": "originals", "models": "models"}.get(top, "app")


def parts() -> list[dict[str, Any]]:
    """Every part with its bytes, in one walk through the folder (some seconds). What a link leads
    to is not looked at; a file with two names (the packages, and what they are repaired from)
    counts once, for the app."""
    base = paths.long_path(paths.root(), always=True)
    total = dict.fromkeys((p[0] for p in PARTS), 0)
    seen: set[tuple[int, int]] = set()
    stack, last = [""], ["runtime\\uv-cache\\" if os.name == "nt" else "runtime/uv-cache/"]
    while stack or last:
        rel = stack.pop() if stack else last.pop()
        try:
            with os.scandir(f"{base}\\{rel}" if os.name == "nt" else f"{base}/{rel}") as it:
                for e in it:
                    here = f"{rel}{e.name}"
                    if e.is_junction() or e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(here + ("\\" if os.name == "nt" else "/"))
                        if stack[-1] in last:
                            stack.pop()
                        continue
                    st = os.lstat(e.path) if rel.startswith("runtime") else e.stat(follow_symlinks=False)  # only lstat counts names
                    if st.st_nlink > 1 and (st.st_dev, st.st_ino) in seen:
                        continue
                    if st.st_nlink > 1:
                        seen.add((st.st_dev, st.st_ino))
                    total[_part_of(here.replace("\\", "/"))] += st.st_size
        except OSError:
            continue  # gone meanwhile
    waits = 0 if _downloading() else _unfinished()
    more = {"cache": f" {words(waits)} of it belong to a download that was stopped: after clearing, that begins anew."} if waits else {}
    return [{"id": i, "title": t, "note": n + more.get(i, ""), "bytes": total[i]} for i, t, n in PARTS]


def _unfinished() -> int:
    """What has arrived of models that are not here yet."""
    from . import models  # noqa: PLC0415 - it needs this module

    return sum(models.folder_size(models.staging(s)) for s in models.REGISTRY.values())


def words(n: float) -> str:
    """A size as Windows counts it: 640 MB, 1.4 GB, 28 GB."""
    if n < 1000 * 1024**2:
        return f"{max(1, round(n / 1024**2))} MB" if n > 0 else "0 MB"
    g = n / GB
    return f"{g:.1f}".rstrip("0").rstrip(".") + " GB" if g < 100 else f"{round(g):,} GB"


def room(free: int | None = None) -> dict[str, Any]:
    """Free space on the library's drive, in a sentence. ``state``: ok, low (soon too little)
    or full (nothing new is made or added until there is more room)."""
    disk = config.settings().disk
    free = shutil.disk_usage(paths.long_path(paths.root())).free if free is None else free
    floor, warn = disk.min_free_gb * GB, disk.warn_free_gb * GB
    drive = paths.root().drive or "the drive"
    keeps = (f"The library keeps {words(floor)} free there, so that Windows has room to work."
             if disk.floor_key == "disk.min_free_gb" else f"The library keeps {words(floor)} free there.")
    if free < floor:
        state, text = "full", (f"{drive} has {words(free)} free. {keeps} Nothing new is added or made until there is "
                               f"{words(floor - free)} more room; everything else works.")
    elif free < warn:
        state, text = "low", f"{drive} has {words(free)} free. {keeps} That leaves {words(free - floor)} for new files."
    else:
        state, text = "ok", f"{drive} has {words(free)} free."
    return {"state": state, "text": text, "free": int(free), "floor": int(floor)}


def _downloading() -> bool:
    """Is a model on its way at the moment? Then its files stay; those of a download that was stopped may go."""
    from . import jobs, models  # noqa: PLC0415 - models needs this module

    return jobs.lock_owner(models.lock_file()) is not None


def _clearable() -> list[tuple[str, int]]:
    """Files below data/cache that may go: (path, size)."""
    base = paths.long_path(paths.cache_dir(), always=True)
    keep = (*KEEP, *(("downloads",) if _downloading() else ()))
    now, out = time.time(), []
    for folder, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(folder, d))]  # what is behind a link is not ours
        if folder == base:
            dirs[:] = [d for d in dirs if not d.startswith(keep)]
            files = [f for f in files if not f.startswith(keep)]
        for f in files:
            p = os.path.join(folder, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if now - st.st_mtime > YOUNG_S:
                out.append((p, st.st_size))
    return out


def clearable_bytes() -> int:
    return sum(n for _p, n in _clearable())


def clear() -> dict[str, Any]:
    """Delete the temporary files that are made again by themselves. Files in use stay."""
    freed = left = 0
    folders = set()
    for p, n in _clearable():
        try:
            os.unlink(p)
            freed += n
            folders.add(os.path.dirname(p))
        except OSError:
            left += 1  # in use, or read-only
    base = paths.long_path(paths.cache_dir(), always=True)
    for f in sorted(folders, key=len, reverse=True):
        while f != base and len(f) > len(base):
            try:
                os.rmdir(f)  # only when it is empty
            except OSError:
                break
            f = os.path.dirname(f)
    log.get("vislib.diskuse").info("temporary files cleared: %d bytes, %d in use", freed, left)
    return {"freed": freed, "in_use": left}
