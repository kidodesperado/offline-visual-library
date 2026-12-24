"""How the user likes the app to look (theme, picture size, open groups...), kept in the
library itself. The page used to keep it in the browser only, which knows the
library by its address: on another PC, or on another port, everything was back to the start.

A small file of its own (``data/userdata/view.json``), which goes along with a copy: in the
database every change of the picture size would throw the counted filters away.

Short texts by name, as the page wrote them; the server never looks into them."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from . import inbox, log, paths

FILE = "data/userdata/view.json"
MAX_BYTES = 64 * 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}")
_LOCK = threading.Lock()


def path() -> Path:
    return paths.root() / FILE


def read() -> dict[str, str]:
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}


def write(prefs: dict[str, Any]) -> dict[str, str]:
    """Replace them all. ValueError (a sentence) when it is not what the page sends."""
    if not all(isinstance(k, str) and _NAME.fullmatch(k) and isinstance(v, str) for k, v in prefs.items()):
        raise ValueError("These view settings are not in the right form.")
    data = json.dumps(prefs, ensure_ascii=False, sort_keys=True).encode("utf-8")  # half characters: a ValueError too
    if len(data) > MAX_BYTES:
        raise ValueError("These view settings are too long.")
    with _LOCK:
        if prefs != read():
            try:
                path().parent.mkdir(parents=True, exist_ok=True)
                inbox.write_whole(path(), data)
            except OSError as e:  # a full drive: the page keeps them until it is closed
                log.get("vislib.prefs").warning("the view settings could not be saved: %s", e)
    return dict(prefs)
