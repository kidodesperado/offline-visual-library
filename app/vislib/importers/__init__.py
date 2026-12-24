"""Source importers. ``get(kind)`` returns the importer of a source kind, or
None when there is none."""

from __future__ import annotations

import importlib

from .base import Importer

_EXTRA: dict[str, Importer] = {}  # registered at runtime (tests, later plug-ins)


def register(imp: Importer) -> None:
    _EXTRA[imp.kind] = imp


def unregister(kind: str) -> None:
    _EXTRA.pop(kind, None)


def get(kind: str) -> Importer | None:
    if kind in _EXTRA:
        return _EXTRA[kind]
    try:
        mod = importlib.import_module(f"{__name__}.{kind}")
    except ModuleNotFoundError as e:
        if e.name == f"{__name__}.{kind}":
            return None
        raise
    return getattr(mod, "IMPORTER", None)
