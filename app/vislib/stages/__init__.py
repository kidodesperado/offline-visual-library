"""Processing stages. Each module registers its stage with vislib.jobs on import;
1.9 adds thumb, color and phash, later phases add extract, ocr, embed, autotag and caption."""

from . import autotag, books, captions, describe, embed, evolution, media, quality, segment, spreads  # noqa: F401  pages (2.1); thumb, color, phash (1.9); segment (2.3); captions, credits (2.6); dpi + quality sweep (2.7); embed (3.1); autotag (4.1); describe (4.3)
from .. import dups, review  # noqa: E402, F401  sweeps: duplicate groups, the review screen
