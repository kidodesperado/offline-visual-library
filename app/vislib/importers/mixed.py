"""A watched folder of the user's own can hold anything (kind "auto"): artbooks, own pictures, and
folders of films and games with their ``_info.json``. It is sorted file by file, as files added by
hand are (``vislib.inbox``): each importer looks at the same folder and takes its own share only.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from .. import paths
from . import titles
from .base import media_of


@lru_cache(maxsize=50_000)  # the importers ask about the same data files, one after the other
def _kind(info_file: str, _size: int, _mtime_ns: int) -> str | None:
    info = titles.info_of(Path(info_file))
    return titles.source_of(info) if info else None


def kind_of(info_file: Path) -> str | None:
    """``films`` or ``games`` for the ``_info.json`` of a title's folder, None when it is not one."""
    try:
        st = os.stat(paths.long_path(info_file))
    except OSError:
        return None
    return _kind(str(info_file), st.st_size, st.st_mtime_ns)


def share(files: list[Path], kind: str) -> list[Path]:
    """The files of one importer: for ``films`` and ``games`` what lies in a folder with such an
    ``_info.json`` or in a folder below it, with the data files; for ``folders`` all others."""
    infos = {f.parent: k for f in files if f.name.lower() == titles.INFO_FILE and (k := kind_of(f))}
    if not infos:
        return files if kind == "folders" else []

    @lru_cache(maxsize=None)
    def owner(folder: Path) -> str:
        if folder in infos:
            return infos[folder]
        return owner(folder.parent) if folder.parent != folder else "folders"

    return [f for f in files if (owner(f.parent) if media_of(f) in ("image", "video", "sidecar") else "folders") == kind]
