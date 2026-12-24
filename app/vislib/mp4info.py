"""Read the box structure of an MP4/MOV file without decoding it.

Used to check a video original on import (without ffmpeg; OpenCV cannot open
non-ASCII paths on Windows): the top-level boxes must tile the file exactly (a truncated
download fails), ``moov`` must be there with a parsable ``mvhd``, and media data
(``mdat`` or fragments) must exist. Also gives duration and the video track's size."""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

from . import paths

MAX_MOOV = 64 * 1024 * 1024  # a sane moov is a few MB at most
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"udta"}


class Mp4Error(Exception):
    pass


@dataclass
class Mp4Info:
    duration_s: float | None
    width: int | None
    height: int | None
    brand: str


def _boxes(buf: bytes, start: int, end: int) -> list[tuple[bytes, int, int]]:
    """(type, payload start, box end) of the boxes in buf[start:end]."""
    out = []
    i = start
    while i < end:
        if end - i < 8:
            raise Mp4Error("a box header is cut off")
        size, typ = struct.unpack(">I4s", buf[i:i + 8])
        head = 8
        if size == 1:
            if end - i < 16:
                raise Mp4Error("a box header is cut off")
            size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            head = 16
        elif size == 0:
            size = end - i
        if size < head or i + size > end:
            raise Mp4Error(f"box '{typ.decode('latin-1')}' runs past its parent")
        out.append((typ, i + head, i + size))
        i += size
    return out


def _mvhd(b: bytes) -> float | None:
    if len(b) < 20:
        raise Mp4Error("mvhd is too short")
    version = b[0]
    if version == 1:
        if len(b) < 32:
            raise Mp4Error("mvhd is too short")
        timescale, duration = struct.unpack(">IQ", b[20:32])
        unknown = duration == 0xFFFFFFFFFFFFFFFF
    else:
        timescale, duration = struct.unpack(">II", b[12:20])
        unknown = duration == 0xFFFFFFFF
    # fragmented files often leave 0 or all ones ("unknown") here
    return duration / timescale if timescale and duration and not unknown else None


def _track(buf: bytes, start: int, end: int) -> tuple[bytes | None, int | None, int | None]:
    """(handler type, width, height) of one trak."""
    handler = w = h = None
    stack = [(start, end)]
    while stack:
        s, e = stack.pop()
        for typ, ps, pe in _boxes(buf, s, e):
            if typ == b"tkhd" and pe - ps >= 84:
                w, h = (v >> 16 for v in struct.unpack(">II", buf[pe - 8:pe]))
            elif typ == b"hdlr" and handler is None and pe - ps >= 12:  # a MOV has a second one, deeper, for its data
                handler = buf[ps + 8:ps + 12]
            elif typ in CONTAINERS:
                stack.append((ps, pe))
    return handler, w, h


def read(path: Path) -> Mp4Info:
    """Check the structure and return duration and video size; raises Mp4Error."""
    lp = paths.long_path(path)
    size = os.path.getsize(lp)
    moov = None
    brand = ""
    media = False
    with open(lp, "rb") as fh:
        pos = 0
        first = True
        while pos < size:
            fh.seek(pos)
            head = fh.read(16)
            if len(head) < 8:
                raise Mp4Error("the file ends inside a box header (cut off?)")
            n, typ = struct.unpack(">I4s", head[:8])
            if first and typ not in (b"ftyp", b"styp", b"free", b"skip", b"wide"):
                raise Mp4Error("not an MP4/MOV file (no ftyp box at the start)")
            hl = 8
            if n == 1:
                if len(head) < 16:
                    raise Mp4Error("the file ends inside a box header (cut off?)")
                n, hl = struct.unpack(">Q", head[8:16])[0], 16
            elif n == 0:
                n = size - pos
            if n < hl or pos + n > size:
                raise Mp4Error(f"box '{typ.decode('latin-1')}' runs past the end of the file (cut off?)")
            first = False
            if typ == b"ftyp":
                brand = head[hl:hl + 4].decode("latin-1", "replace").strip() if len(head) >= hl + 4 else ""
            elif typ == b"moov":
                if n - hl > MAX_MOOV:
                    raise Mp4Error("the moov box is implausibly large")
                fh.seek(pos + hl)
                moov = fh.read(n - hl)
            elif typ in (b"mdat", b"moof"):
                media = True
            pos += n
    if moov is None:
        raise Mp4Error("no moov box (the index of the video is missing)")
    if not media:
        raise Mp4Error("no media data in the file")
    duration = None
    width = height = None
    have_mvhd = False
    for typ, ps, pe in _boxes(moov, 0, len(moov)):
        if typ == b"mvhd":
            duration = _mvhd(moov[ps:pe])
            have_mvhd = True
        elif typ == b"trak":
            handler, w, h = _track(moov, ps, pe)
            if handler == b"vide" and width is None and w:
                width, height = w, h
    if not have_mvhd:
        raise Mp4Error("no mvhd box in moov")
    return Mp4Info(duration, width, height, brand)
