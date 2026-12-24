"""`vl verify-copy SRC DST`: is DST a complete copy of the library at SRC?

Read-only on both sides. Same file list and sizes for the whole tree, except what is made anew
where it is missing (uv's own files in ``runtime/venv``, ``app/web/node_modules``) and the
runtime-only ``data/server.json``; SHA-256 equal for the originals (``sources/``),
``data/library.db`` and ``data/userdata/``. The app runs the packages in ``runtime/venv``
directly, so a copy that has them must have them all; one without them builds them
at its first start. Stop the app and run ``vl db checkpoint`` before copying, or the database
files differ.
"""

from __future__ import annotations

import os
import time
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import paths
from .importer import sha256_file
from .trouble import trouble

EXCLUDE_DIRS = ("runtime/venv", "app/web/node_modules")
PACKAGES = "runtime/venv/Lib/site-packages"  # the one part of runtime/venv that counts
EXCLUDE_FILES = ("data/server.json",)
HASHED_DIRS = ("sources", "data/userdata")
HASHED_FILES = ("data/library.db", "data/library.db-wal")
SHOW = 50  # names listed per kind of difference; the counts are always complete


class CopyCheckError(RuntimeError):
    pass


def _key(rel: str) -> str:
    return unicodedata.normalize("NFC", rel)


def _walk(root: Path, errors: list[str], packages: bool = True) -> Iterator[tuple[str, int]]:
    """(relative POSIX path, size) of every file under ``root``; links are not followed."""
    stack = ["", PACKAGES] if packages and (root / PACKAGES).is_dir() else [""]
    while stack:
        rel_dir = stack.pop()
        if rel_dir in EXCLUDE_DIRS or (rel_dir.startswith(PACKAGES) and rel_dir.endswith("/__pycache__")):
            continue
        here = root / rel_dir if rel_dir else root
        try:
            with os.scandir(paths.long_path(here)) as it:
                entries = list(it)
        except OSError as e:
            errors.append(f"{rel_dir or '.'}: cannot read ({trouble(e)})")
            continue
        for e in entries:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            try:
                if e.is_symlink() or e.is_junction():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(rel)
                elif e.is_file(follow_symlinks=False) and rel not in EXCLUDE_FILES:
                    yield _key(rel), e.stat(follow_symlinks=False).st_size
            except OSError as err:
                errors.append(f"{rel}: cannot read ({trouble(err)})")


def _hashed(rel: str) -> bool:
    return rel in HASHED_FILES or any(rel.startswith(d + "/") for d in HASHED_DIRS)


def verify(src: Path, dst: Path, say: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = say or (lambda m: None)
    src, dst = Path(src).resolve(), Path(dst).resolve()
    for p, name in ((src, "source"), (dst, "copy")):
        if not p.is_dir():
            raise CopyCheckError(f"the {name} folder does not exist: {p}")
    same = False
    try:
        same = os.path.samefile(src / "library.toml", dst / "library.toml")
    except OSError:
        pass
    if same or paths.overlaps_real(src, dst):
        raise CopyCheckError("the two folders are the same or one is inside the other")
    if not (src / "library.toml").is_file():
        raise CopyCheckError(f"{src} is not a Visual Library folder (no library.toml)")
    t0 = time.monotonic()
    errors: list[str] = []
    packages = (dst / PACKAGES).is_dir()
    say(f"Listing {src} ...")
    a = dict(_walk(src, errors, packages))
    say(f"Listing {dst} ...")
    b = dict(_walk(dst, errors, packages))
    only_src = sorted(set(a) - set(b))
    only_dst = sorted(set(b) - set(a))
    size_diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    to_hash = sorted(k for k in set(a) & set(b) if a[k] == b[k] and _hashed(k))
    total = sum(a[k] for k in to_hash)
    say(f"Comparing the contents of {len(to_hash):,} files ({total / 1024**3:.1f} GB on each side) ...")
    hash_diff: list[str] = []
    done = 0
    next_report = 2 * 1024**3
    for k in to_hash:
        try:
            if sha256_file(src / k) != sha256_file(dst / k):
                hash_diff.append(k)
        except OSError as e:
            errors.append(f"{k}: cannot read ({trouble(e)})")
        done += a[k]
        if done >= next_report:
            say(f"  {done / 1024**3:.1f} of {total / 1024**3:.1f} GB")
            next_report += 2 * 1024**3
    warnings = []
    if a.get("data/library.db-wal"):
        warnings.append("the source database has unsaved changes in data/library.db-wal: stop the app and run "
                        "vl db checkpoint before copying")
    if not packages:
        warnings.append("the copy has no Python packages (runtime/venv): its first start builds them from "
                        "runtime/uv-cache, which takes a few minutes")
    ok = not (only_src or only_dst or size_diff or hash_diff or errors)
    return {
        "ok": ok,
        "source": str(src),
        "copy": str(dst),
        "files": len(a),
        "bytes": sum(a.values()),
        "hashed_files": len(to_hash),
        "hashed_bytes": total,
        "missing_in_copy": len(only_src),
        "extra_in_copy": len(only_dst),
        "size_differs": len(size_diff),
        "content_differs": len(hash_diff),
        "errors": len(errors),
        "examples": {
            "missing_in_copy": only_src[:SHOW],
            "extra_in_copy": only_dst[:SHOW],
            "size_differs": size_diff[:SHOW],
            "content_differs": hash_diff[:SHOW],
            "errors": errors[:SHOW],
        },
        "warnings": warnings,
        "seconds": round(time.monotonic() - t0, 1),
        "excluded": list(EXCLUDE_DIRS) + list(EXCLUDE_FILES),
    }
