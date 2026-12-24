"""What went wrong, in plain English. It needs nothing of the app, so everything can use it.

* ``trouble(e)``: an error with a file, in a few words. Windows' own text comes in the language
  of the PC ("Zugriff verweigert"), so ``OSError.strerror`` must never reach the screen.
* ``said(e)`` and ``told(e)``: any error for a report or the command line, without and with its type.
* ``plain(text)``: why a file cannot be shown, and what the user can do. The checks of the
  importers give a short exact text ("no moov box ..."); the database and the log keep that one,
  also what older imports stored. It is put into plain words here, only when it is shown.
"""

from __future__ import annotations

import errno
import os
import re

WINDOWS = {  # its error number -> what happened
    5: "Windows does not allow it", 19: "the drive is write-protected", 21: "the drive is not ready",
    23: "the disk cannot read it", 32: "another program is using it", 33: "another program is using it",
    39: "the disk is full", 112: "the disk is full", 126: "a part of a program (a DLL) is missing",
    206: "its path is too long", 1117: "the disk cannot read it", 1392: "the disk is damaged there",
    10061: "nothing answers there"}
GONE = "it is not there any more"


def trouble(e: BaseException) -> str:
    """What went wrong with a file, in English."""
    inner = getattr(e, "reason", None)  # urllib wraps the real one
    e = inner if isinstance(inner, OSError) else e
    code, number = getattr(e, "winerror", None), getattr(e, "errno", None)  # open() gives only errno
    if code in WINDOWS:
        return WINDOWS[code]
    if number == errno.ENOSPC:
        return WINDOWS[112]
    if isinstance(e, OSError) and code is None and number is None and str(e):
        return str(e)  # not from Windows: our own words, or Pillow's
    if isinstance(e, FileNotFoundError):
        return GONE
    if code:
        return f"Windows error {code}"
    if isinstance(e, PermissionError):
        return WINDOWS[5]
    return os.strerror(number).lower() if isinstance(e, OSError) and number else type(e).__name__


def said(e: BaseException) -> str:
    """The text of an error that may be one of ours (its own words) or one with a file."""
    return trouble(e) if isinstance(e, OSError) else str(e)


def told(e: BaseException) -> str:
    """Any error for a report: its type and what happened. A file is named without its folders."""
    name = os.path.basename(e.filename) if isinstance(e, OSError) and isinstance(e.filename, str) else ""
    return f"{type(e).__name__}: {said(e)}" + (f" ({name})" if name else "")


# ------------------------------------------------------------------ files that cannot be shown

_IT = {"image": "picture", "video": "video", "book": "book"}
_AGAIN = {"image": "Save or download it again."}  # for the others: "Download it again."
DAMAGED = "This {it} is damaged: it cannot be opened. {again}"
_KNOWN = "|".join(re.escape(x) for x in dict.fromkeys([*WINDOWS.values(), GONE]))

# What a check says (the first that fits) -> what the user reads. Everything else is DAMAGED.
PLAIN: tuple[tuple[str, str], ...] = (
    (r"password-protected", "This {it} is protected with a password, so it cannot be opened. Save a copy without the "
                            "password and add that one."),
    (r"DRM-protected", "This {it} is copy-protected (DRM): only the program it was bought for can open it."),
    (r"needed repair", "This {it} is damaged in some places: a few pages may be missing. {again}"),
    # another kind of file under this name
    (r"not a PDF file \(it is a (?P<what>\w+) archive\)", "This is not a PDF but a {what} archive. Unzip it first, then add the folder."),
    (r"not a PDF file", "This is not a PDF, although its name says so. {again}"),
    (r"not an EPUB file", "This is not an EPUB book, although its name says so. {again}"),
    (r"not a Kindle book", "This is not a Kindle book, although its name says so. {again}"),
    (r"not a comic archive", "This is not a comic book file, although its name says so. {again}"),
    (r"not a recognised image", "This is not a picture, or it is damaged: it cannot be opened. {again}"),
    (r"unknown book format", "The library does not know this kind of book. Save it as PDF or EPUB and add that one."),
    # a part of it, or all of it, is not there
    (r"cut off|truncated|\(the index of the video is missing\)|no media data", "This {it} is not complete: a part of it is missing. {again}"),
    (r"no page images|No page images", "There are no pictures in this book."),
    (r"has no pages|has no chapters", "There are no pages in this book."),
    (r"Kindle \(AZW3\)", "The pages of a Kindle book cannot be shown. Turn it into a PDF or EPUB first, for example with the "
                         "free program Calibre, and add that one."),
    # reading it did not work
    (r"MemoryError", "This {it} is too large for the memory that is free now. Close other programs, then add it again."),
    (rf"cannot read .*?(?P<why>{_KNOWN})", "This {it} could not be read: {why}. Add it again."),
    (r"cannot read the (?:book|video)", "This {it} could not be read when it was added. Add it again."),
    (r"changed while it was imported", "This {it} changed while it was being added. Add it again."),
    # one page of a book
    (r"no longer in the book|outside its page", "This page is not in the book any more."),
    (r"page image is damaged", "The picture of this page is damaged in the book."),
    (r"not been read from its book yet", "This page is not ready yet. Press Update."),
    (r"original file is missing", "The original file of this book is missing."),
    (r"tar\.exe", "This comic book (CBR) can only be opened on Windows 10 or later. Save it as CBZ or PDF and add that one."),
    (r"took too long", "Opening this book took too long. Try it again."),
)


def plain(text: str | None, media: str = "book") -> str:
    """Why a picture, video or book (``media`` as in the database: image, video, book) cannot be
    shown, in words for the user."""
    words = {"it": _IT.get(media, "file"), "again": _AGAIN.get(media, "Download it again.")}
    for rx, say in PLAIN:
        m = re.search(rx, text or "")
        if m:
            return say.format(**words, **m.groupdict())
    return DAMAGED.format(**words)
