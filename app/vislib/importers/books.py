"""Books: artbooks and reference books.

One file = one ``book`` item and one Work; the stages make its pages, pictures and text later.
Any subfolder of a watched folder works. Formats: PDF and EPUB (opened with PyMuPDF), CBZ and
CBR (comic archives, judged by their content, ZIP or RAR, not by the extension) and AZW3
(Kindle: structure and DRM check; only DRM-free books are usable).

The title is the cleaned file name: the title field inside a PDF is mostly empty or says
nothing ("image.pdf"), so it only goes into the search text. The source id is the file's path
in the watch folder without a browser copy suffix (" (1)"), so a good re-download of a damaged
book replaces it. A different file under a taken id is another edition (``editions = True``);
exact copies are caught by their hash, and the clean name is scanned first so it is the one kept.
"""

from __future__ import annotations

import os
import re
import struct
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pymupdf

from .. import db, paths, taxonomy
from ..config import Watch
from ..trouble import trouble
from .base import BOOK_EXT, IMAGE_EXT, Candidate, ItemDraft, RawMeta, WorkDraft, is_partial, is_placeholder, walk_files

pymupdf.TOOLS.mupdf_display_errors(False)  # MuPDF prints CSS/XREF chatter for many books
pymupdf.TOOLS.mupdf_display_warnings(False)

FORMAT = {".pdf": "PDF", ".epub": "EPUB", ".cbz": "CBZ", ".cbr": "CBR", ".azw3": "AZW3"}
# a bracket with a web address in it says where a file came from, not what the book is called
SITE = re.compile(r"\s*[(\[][^()\[\]]*(?<![\w.-])(?:(?:www\.)?(?:[a-z0-9-]+\.)*[a-z0-9-]{3,}\.(?:com|net|org|info|io|co|me|[a-z]{2})"
                  r"|(?:[a-z0-9-]+\.)+(?:com|net|org|info))\b[^()\[\]]*[)\]]", re.I)
COPY_SUFFIX = re.compile(r"\s*\(\d{1,2}\)$")
TAIL = 64 * 1024  # a PDF ends with %%EOF; every healthy book measured has it in its last 4 KB
RAR4 = b"Rar!\x1a\x07\x00"
RAR5 = b"Rar!\x1a\x07\x01\x00"
FONT_OBFUSCATION = {b"http://www.idpf.org/2008/embedding", b"http://ns.adobe.com/pdf/enc#RC"}


class BookError(Exception):
    """A book that cannot be used. The text is stored as the error: it never holds a path."""


def clean_title(stem: str) -> str:
    """A readable title from a file name: no web address in brackets, no " (1)" copy suffix,
    "_ " as the colon it stands for, underscores as spaces when they stand for spaces,
    CamelCase words split."""
    t = SITE.sub("", paths.nfc(stem))
    t = COPY_SUFFIX.sub("", t)
    t = re.sub(r"(?<=\w)_ +", ": ", t)  # "Drawing Trees_ A Field Guide" (a ':' in the real title)
    if "_" in t and t.count("_") > t.count(" "):
        t = t.replace("_", " ")
    if " " not in t.strip() and len(re.findall(r"[a-z][A-Z]", t)) >= 2:
        t = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", t)  # "TheArtOfRain" -> "The Art Of Rain"
    t = " ".join(t.split()).strip(" -_.:")
    return t or stem


def _words(text: str) -> str:
    """Folded words with single spaces around them, for whole-word phrase matching."""
    return f" {' '.join(re.sub(r'[^0-9a-z]+', ' ', db.fold(text)).split())} "


def _key_rel(rel: str) -> str:
    """The source id: the watch-folder path without a copy suffix ("X (1).pdf" -> "x.pdf")."""
    p = Path(rel)
    return paths.rel_key(p.with_name(COPY_SUFFIX.sub("", p.stem) + p.suffix).as_posix())


@contextmanager
def _doc(path: Path, filetype: str) -> Iterator[Any]:
    """Open with PyMuPDF. Its error texts hold the file path, so only fixed texts leave here."""
    try:
        doc = pymupdf.open(paths.long_path(path), filetype=filetype)
    except Exception:  # noqa: BLE001 - FileDataError, EmptyFileError, RuntimeError ...
        pymupdf.TOOLS.mupdf_warnings(reset=True)
        raise BookError(f"damaged {filetype.upper()} file: it cannot be opened") from None
    try:
        yield doc
    finally:
        doc.close()
        pymupdf.TOOLS.mupdf_warnings(reset=True)  # flush and drop: MuPDF keeps every message otherwise


def _container(path: Path) -> str:
    with open(paths.long_path(path), "rb") as fh:
        head = fh.read(1024)
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(RAR4) or head.startswith(RAR5):
        return "rar"
    if b"%PDF-" in head:  # readers accept the header anywhere in the first 1024 bytes
        return "pdf"
    return "?"


def _meta(m: dict[str, Any]) -> dict[str, str]:
    return {k: " ".join(str(m[k]).split()) for k in ("title", "author", "subject", "keywords")
            if m.get(k) and str(m[k]).strip()}


def _pdf(path: Path) -> dict[str, Any]:
    with open(paths.long_path(path), "rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(max(0, size - TAIL))
        tail = fh.read()
    if b"%%EOF" not in tail:
        raise BookError("the file is cut off (incomplete download or copy)")
    with _doc(path, "pdf") as doc:
        if not doc.is_pdf:
            raise BookError("not a PDF file")
        if doc.needs_pass:
            raise BookError("password-protected: its pages cannot be read")
        if doc.page_count == 0:
            raise BookError("the book has no pages")
        doc.load_page(0)
        return {"pages": doc.page_count, "meta": _meta(doc.metadata or {}),
                "repaired": bool(getattr(doc, "is_repaired", False))}


def _epub(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(paths.long_path(path)) as z:
        names = set(z.namelist())
        if "META-INF/rights.xml" in names:
            raise BookError("DRM-protected EPUB: its pages cannot be read")
        if "META-INF/encryption.xml" in names:
            algs = set(re.findall(rb'Algorithm="([^"]+)"', z.read("META-INF/encryption.xml")))
            if algs - FONT_OBFUSCATION:
                raise BookError("DRM-protected EPUB: its pages cannot be read")
        if z.testzip() is not None:
            raise BookError("damaged archive: a part fails its checksum")
        images = sum(Path(n).suffix.lower() in IMAGE_EXT for n in names)
    with _doc(path, "epub") as doc:
        if not str((doc.metadata or {}).get("format", "")).upper().startswith("EPUB"):
            raise BookError("not an EPUB file")
        if doc.chapter_count == 0:
            raise BookError("the book has no chapters")
        doc.load_page((0, 0))  # lays out chapter 0 only; page_count would lay out the whole book
        return {"chapters": doc.chapter_count, "images": images, "meta": _meta(doc.metadata or {})}


def _zip_pages(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(paths.long_path(path)) as z:
        if z.testzip() is not None:
            raise BookError("damaged archive: a page fails its checksum")
        pages = sum(Path(n).suffix.lower() in IMAGE_EXT for n in z.namelist() if not n.endswith("/"))
    if pages == 0:
        raise BookError("the archive has no page images")
    return {"pages": pages, "container": "ZIP"}


def _vint(b: bytes, i: int) -> tuple[int, int]:
    """A RAR5 variable-length integer at ``b[i]``: (value, next index)."""
    v = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise BookError("damaged archive: a block header is broken")
        c = b[i]
        v |= (c & 0x7F) << shift
        i += 1
        shift += 7
        if not c & 0x80:
            return v, i


def _rar(path: Path) -> dict[str, Any]:
    """Walk the RAR block chain (headers only, no decompression): every block must fit in
    the file. RAR 2.x and "-en" archives have no end block, so a chain that ends exactly at
    the end of the file is complete too. Encrypted archives cannot be read (no password)."""
    cut = BookError("the archive is cut off (incomplete download or copy)")
    locked = BookError("password-protected: its pages cannot be read")
    files = 0
    with open(paths.long_path(path), "rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(0)
        rar5 = fh.read(8) == RAR5
        pos = 8 if rar5 else 7
        while pos < size:
            fh.seek(pos)
            if rar5:
                pre = fh.read(14)
                hsize, i = _vint(pre, 4)
                if hsize < 2 or hsize > 2 * 1024 * 1024:
                    raise BookError("damaged archive: a block header is broken")
                fh.seek(pos + i)
                h = fh.read(hsize)
                if len(h) < hsize:
                    raise cut
                htype, j = _vint(h, 0)
                flags, j = _vint(h, j)
                extra = data = 0
                if flags & 1:
                    extra, j = _vint(h, j)
                if flags & 2:
                    data, j = _vint(h, j)
                if htype == 4:  # archive encryption header: names and data are encrypted
                    raise locked
                if htype == 5:  # end of archive
                    break
                if htype == 2:
                    files += 1
                    k = hsize - extra
                    while 0 <= k < hsize:  # extra records of a file header; type 1 = encryption
                        rsize, k2 = _vint(h, k)
                        rtype, _ = _vint(h, k2)
                        if rtype == 1:
                            raise locked
                        if rsize == 0:
                            break
                        k = k2 + rsize
                nxt = pos + i + hsize + data
            else:
                h = fh.read(36)
                if len(h) < 7:
                    raise cut
                htype, flags, hsize = h[2], struct.unpack("<H", h[3:5])[0], struct.unpack("<H", h[5:7])[0]
                if hsize < 7:
                    raise BookError("damaged archive: a block header is broken")
                add = struct.unpack("<I", h[7:11])[0] if flags & 0x8000 and len(h) >= 11 else 0
                if htype in (0x74, 0x7A) and flags & 0x100 and len(h) >= 36:
                    add += struct.unpack("<I", h[32:36])[0] << 32
                if htype == 0x73 and flags & 0x0080:  # headers encrypted
                    raise locked
                if htype == 0x74:
                    files += 1
                    if flags & 0x0004:  # file data encrypted
                        raise locked
                if htype == 0x7B:  # end of archive
                    break
                nxt = pos + hsize + add
            if nxt > size:
                raise cut
            pos = nxt
    if files == 0:
        raise BookError("the archive has no page images")
    return {"container": "RAR"}  # its pages are counted when they are read (7-Zip)


def _mobi(path: Path) -> dict[str, Any]:
    """Check a Kindle AZW3/MOBI (Palm database) file: structure, record table, DRM."""
    with open(paths.long_path(path), "rb") as fh:
        head = fh.read(78)
        if len(head) < 78 or head[60:68] != b"BOOKMOBI":
            raise BookError("not a Kindle book (no BOOKMOBI header)")
        n = struct.unpack(">H", head[76:78])[0]
        table = fh.read(8 * n)
        if n == 0 or len(table) < 8 * n:
            raise BookError("the file is cut off (record table)")
        offsets = [struct.unpack(">I", table[i * 8:i * 8 + 4])[0] for i in range(n)]
        size = fh.seek(0, 2)
        if any(b <= a for a, b in zip(offsets, offsets[1:])) or offsets[-1] >= size:
            raise BookError("the file is cut off (records point past its end)")
        fh.seek(offsets[0])
        rec0 = fh.read(16)
        if len(rec0) < 16:
            raise BookError("the file is cut off (first record)")
    if struct.unpack(">H", rec0[12:14])[0] != 0:
        raise BookError("DRM-protected Kindle book: its pages cannot be read")
    name = head[:32].split(b"\0", 1)[0].decode("latin-1", "replace").replace("_", " ").strip()
    return {"records": n, "meta": {"title": name} if name else {}}


def inspect(path: Path) -> dict[str, Any]:
    """Validate a book by its content and return what it tells about itself. Raises
    BookError for a book that cannot be used (OSError if it cannot be read at all)."""
    ext = path.suffix.lower()
    kind = _container(path)
    if ext == ".pdf":
        if kind != "pdf":
            raise BookError("not a PDF file" if kind == "?" else f"not a PDF file (it is a {kind.upper()} archive)")
        return _pdf(path)
    if ext == ".epub":
        if kind != "zip":
            raise BookError("not an EPUB file")
        return _epub(path)
    if ext in (".cbz", ".cbr"):  # misnamed comic archives are common: go by the content
        if kind == "zip":
            return _zip_pages(path)
        if kind == "rar":
            return _rar(path)
        raise BookError("not a comic archive (neither ZIP nor RAR)")
    if ext == ".azw3":
        return _mobi(path)
    raise BookError("unknown book format")


class BooksImporter:
    kind = "books"
    editions = True  # another file under a used name is another edition

    def scan(self, watch: Watch) -> Iterable[Candidate]:
        files: list[tuple[bool, str, Path]] = []
        for f in walk_files(watch.path):
            if is_partial(f) or f.suffix.lower() not in BOOK_EXT:
                continue
            try:
                if is_placeholder(f, os.stat(paths.long_path(f)).st_size):
                    continue  # still downloading: next run
            except OSError:
                continue  # gone meanwhile
            rel = f.relative_to(watch.path).as_posix()
            files.append((bool(COPY_SUFFIX.search(f.stem)), rel, f))
        for _copy, rel, f in sorted(files, key=lambda x: (x[0], x[1])):  # "X.pdf" before "X (1).pdf"
            yield Candidate(watch, f, rel, source_key=_key_rel(rel))

    def check(self, path: Path) -> str | None:
        try:
            inspect(path)
        except BookError as e:
            return str(e)
        except zipfile.BadZipFile:
            return "damaged archive (not a complete ZIP)"
        except OSError as e:
            return f"cannot read the book ({trouble(e)})"
        except Exception as e:  # noqa: BLE001 - zlib/LZMA/MuPDF errors on damaged data; never their text (paths)
            name = type(e).__name__ if type(e).__name__ != "error" else f"{type(e).__module__}.error"  # zlib.error
            return f"damaged {FORMAT.get(path.suffix.lower(), 'book')} file: it cannot be read ({name})"
        return None

    @staticmethod
    def damaged_copy(error: str) -> bool:
        """A locked or DRM book is whole: under a used name it is another (broken) edition,
        not a damaged copy to skip."""
        return not error.startswith(("password-protected", "DRM-protected"))

    def read_metadata(self, cand: Candidate) -> RawMeta:
        assert cand.main is not None
        ext = cand.main.suffix.lower()
        data: dict[str, Any] = {"format": FORMAT.get(ext, ext.lstrip(".").upper())}
        try:
            info = inspect(cand.main)
        except Exception:  # noqa: BLE001 - check() reports a damaged book
            info = {}
        data.update({k: info[k] for k in ("pages", "chapters", "records", "meta", "container") if k in info})
        error = "the file needed repair to open; some pages may be missing" if info.get("repaired") else None
        return RawMeta(data, error)

    def to_items(self, cand: Candidate, meta: RawMeta) -> list[ItemDraft]:
        tx = taxonomy.source("books")
        d = meta.data
        title = clean_title(Path(cand.rel).stem)
        n = COPY_SUFFIX.search(Path(cand.rel).stem)
        if n and "#" in (cand.source_key or ""):  # an edition: another book has the name without the number
            title += f" {n.group().strip()}"
        words = _words(title)
        reference = not any(_words(w) in words for w in tx["artbook_words"]) \
            and any(_words(w) in words for w in tx["reference_words"])
        fmt = d.get("format") or FORMAT.get(Path(cand.rel).suffix.lower(), "")
        tags = [("Source", taxonomy.value("Source", tx["reference"] if reference else tx["artbook"]))]
        if fmt:
            tags.append((tx["format_facet"], taxonomy.value(tx["format_facet"], fmt)))
        junk_words = [_words(j) for j in tx["junk_words"]]
        junk_values = {_words(j) for j in tx["junk_values"]}
        found = {k: v for k, v in (d.get("meta") or {}).items()
                 if _words(v).strip() and _words(v) not in junk_values and _words(v) != words
                 and not any(j in _words(v) for j in junk_words)}
        counts = {k: d[k] for k in ("pages", "chapters", "records") if d.get(k) is not None}
        wmeta = {"format": fmt or None, **counts, "container": d.get("container"),
                 "file_metadata": found or None, "reference": reference}
        imeta = {"format": fmt or None, **counts, "file_name": Path(cand.rel).name}
        caption = "; ".join(found.values())
        return [ItemDraft(item_key=f"books:{cand.source_key}", kind="book", title=title, tags=tags,
                          work=WorkDraft("book", f"book:{cand.source_key}", title,
                                         meta={k: v for k, v in wmeta.items() if v is not None}),
                          texts=[(k, v) for k, v in (("title", title), ("source_caption", caption)) if v],
                          meta={k: v for k, v in imeta.items() if v is not None})]


IMPORTER = BooksImporter()
