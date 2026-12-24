"""iPhone photos (HEIC) and other HEIF pictures, readable by Pillow. Importing this
module is enough; ``importers.base`` does it, and with it everything that opens an original.

The reader turns a photo the right way up itself and shows its main picture first (a file can
hold several: a burst, a depth map).
"""

from __future__ import annotations

from . import log

ENDINGS = (".heic", ".heif", ".hif")
FORMAT = "HEIF"  # what Pillow calls such a picture

try:
    from PIL import AvifImagePlugin  # noqa: F401 - asked before the reader below, which cannot decode AVIF but would claim some
    from pillow_heif import register_heif_opener

    register_heif_opener()
    READY = True
except Exception as e:  # noqa: BLE001 - its DLL may not load on another PC: everything else works without it
    log.get("vislib.heic").warning("HEIC photos cannot be read here: %s", e)
    READY = False
