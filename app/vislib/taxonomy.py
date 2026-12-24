"""The editable taxonomy (``app/vislib/taxonomy.yaml``): facet groups and how
folder names and data files map to tags. Read with ``yaml.safe_load``, validated, reloaded
when the file changes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

FILE = Path(__file__).with_name("taxonomy.yaml")
_cache: tuple[int, int, dict[str, Any]] | None = None


class TaxonomyError(Exception):
    pass


def _need(d: Any, key: str, kind: type, where: str) -> Any:
    if not isinstance(d, dict) or key not in d:
        raise TaxonomyError(f"taxonomy.yaml: '{where}{key}' is missing")
    if not isinstance(d[key], kind):
        raise TaxonomyError(f"taxonomy.yaml: '{where}{key}' must be a {kind.__name__}")
    return d[key]


def _validate(t: Any) -> dict[str, Any]:
    if not isinstance(t, dict) or t.get("version") != 1:
        raise TaxonomyError("taxonomy.yaml: 'version: 1' is missing")
    for g, facets in _need(t, "groups", dict, "").items():
        if not isinstance(facets, list) or not all(isinstance(f, str) and f for f in facets):
            raise TaxonomyError(f"taxonomy.yaml: groups.{g} must be a list of facet names")
    src = _need(t, "sources", dict, "")
    for role, facet in _need(t, "credit_tags", dict, "").items():
        if not isinstance(role, str) or not isinstance(facet, str) or not facet.strip():
            raise TaxonomyError(f"taxonomy.yaml: credit_tags.{role} must name a facet")
    for kind in ("films", "games"):
        tt = _need(src, kind, dict, "sources.")
        for k in ("source", "type", "video_type", "folder_facet"):
            if not _need(tt, k, str, f"sources.{kind}.").strip():
                raise TaxonomyError(f"taxonomy.yaml: sources.{kind}.{k} must be a non-empty name")
    bk = _need(src, "books", dict, "sources.")
    for k in ("artbook", "reference", "format_facet"):
        _need(bk, k, str, "sources.books.")
    for k in ("artbook_words", "reference_words", "junk_words", "junk_values"):
        if not all(isinstance(x, str) and x.strip() for x in _need(bk, k, list, "sources.books.")):
            raise TaxonomyError(f"taxonomy.yaml: sources.books.{k} must be a list of words")
    fo = _need(src, "folders", dict, "sources.")
    for k in ("source", "collection_facet", "folder_facet"):
        if not _need(fo, k, str, "sources.folders.").strip():
            raise TaxonomyError(f"taxonomy.yaml: sources.folders.{k} must be a non-empty name")
    if not all(isinstance(x, str) and x.strip() for x in _need(fo, "skip_folders", list, "sources.folders.")):
        raise TaxonomyError("taxonomy.yaml: sources.folders.skip_folders must be a list of folder names")
    for k in ("category_folders", "folder_names"):
        for name, shown in (_need(fo, k, dict, "sources.folders.") or {}).items():
            if not isinstance(name, str) or not name.strip():
                raise TaxonomyError(f"taxonomy.yaml: sources.folders.{k}: {name!r} must be a folder name in quotes")
            if not isinstance(shown, str) or not shown.strip():
                raise TaxonomyError(f"taxonomy.yaml: sources.folders.{k}.{name} must be a non-empty name")
    if t.get("values") is None:  # an empty "values:" section (all renames commented out)
        t["values"] = {}
    if not isinstance(t["values"], dict):
        raise TaxonomyError("taxonomy.yaml: values must map facets to renames")
    for facet, m in t["values"].items():
        if m is None:
            t["values"][facet] = {}
            continue
        if not isinstance(m, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                              for k, v in m.items()):
            raise TaxonomyError(f"taxonomy.yaml: values.{facet} must map source values to non-empty shown values")
    return t


def load() -> dict[str, Any]:
    """The taxonomy, re-read when taxonomy.yaml changed (size or mtime)."""
    global _cache
    st = os.stat(FILE)
    if _cache is None or _cache[:2] != (st.st_mtime_ns, st.st_size):
        with open(FILE, encoding="utf-8") as fh:
            try:
                data = yaml.safe_load(fh)
            except yaml.YAMLError as e:
                raise TaxonomyError(f"taxonomy.yaml cannot be read: {e}") from None
        _cache = (st.st_mtime_ns, st.st_size, _validate(data))
    return _cache[2]


def source(kind: str) -> dict[str, Any]:
    return load()["sources"][kind]


def credit_tags() -> dict[str, str]:
    """The roles of credits that give a tag -> the facet of the people in them."""
    return dict(load()["credit_tags"])


def value(facet: str, v: str) -> str:
    """A source value as the app shows it (``values`` renames), else unchanged."""
    return str(load()["values"].get(facet, {}).get(v, v))


def group_of(facet: str) -> str:
    for g, facets in load()["groups"].items():
        if facet in facets:
            return str(g)
    return "Other"
