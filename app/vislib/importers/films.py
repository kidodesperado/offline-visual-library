"""Films and series, one folder per title (``vislib.importers.titles`` does the work)."""

from .titles import TitlesImporter

IMPORTER = TitlesImporter("films")
