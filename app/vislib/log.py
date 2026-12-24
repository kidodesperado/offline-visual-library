"""Rotating log files under data/logs/ (library code doesn't print).

The file handler follows the current library root (rebuilt when it changes). Under
VL_TESTING no log file is written. Logging never raises: a broken root must not turn a
clean error message into a traceback.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import paths

_handler: RotatingFileHandler | None = None
_handler_dir: Path | None = None


def get(name: str = "vislib") -> logging.Logger:
    global _handler, _handler_dir
    base = logging.getLogger("vislib")
    base.setLevel(logging.INFO)
    try:
        if paths.testing():
            target = None
        else:
            target = paths.logs_dir()
        if target != _handler_dir:
            if _handler is not None:
                base.removeHandler(_handler)
                _handler.close()
                _handler = None
            _handler_dir = target
            if target is not None:
                target.mkdir(parents=True, exist_ok=True)
                h = RotatingFileHandler(target / "vl.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
                h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
                base.addHandler(h)
                _handler = h
    except Exception:  # noqa: BLE001 - logging must never break a command
        # never keep writing to a previous root's log
        if _handler is not None:
            base.removeHandler(_handler)
            _handler.close()
            _handler = None
        _handler_dir = None
    if not base.handlers:
        base.addHandler(logging.NullHandler())
    return logging.getLogger(name)
