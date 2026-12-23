"""Which synced originals are kept, and the schema stub for unreadable workbooks.

A synced document normally survives only as extracted text. Tabular files are
the exception: a spreadsheet's value lies in computing over it, which needs
the bytes, so their originals are retained and handed to analysis tools as
signed references. This module is the one place that decides which files
that applies to.
"""

from __future__ import annotations

from collections.abc import Mapping

from eneo.files.tabular_index import PLACEHOLDER_NOTICE

# Extension -> media type of the originals a sync keeps. Growing this list is
# the whole change needed to hand another kind of file to tools.
RETAINED_ORIGINALS: Mapping[str, str] = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
}
_EXTENSION_BY_MEDIA_TYPE = {media: ext for ext, media in RETAINED_ORIGINALS.items()}
PLACEHOLDER_MAX_CHARS = 2000


def _extension(filename: str) -> str:
    name = filename.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def original_media_type(filename: str, content_type: str | None = None) -> str | None:
    """The media type to store the original under, or None when it is not kept.

    The file name decides; the response header only helps when the name has
    no extension.
    """
    extension = _extension(filename)
    if extension:
        return RETAINED_ORIGINALS.get(extension)
    if content_type:
        base = content_type.split(";", 1)[0].strip().lower()
        if base in _EXTENSION_BY_MEDIA_TYPE:
            return base
    return None


def retain_original_bytes(filename: str, content_type: str | None = None) -> bool:
    return original_media_type(filename, content_type) is not None


def build_tabular_placeholder_text(filename: str) -> str:
    """What a table is indexed under when extraction hit a resource limit.

    The parser gave up in its sandbox, so the workbook is not opened here
    either: search finds the file by name and the table tools open the
    original.
    """
    return "\n".join([f"Spreadsheet: {filename}", PLACEHOLDER_NOTICE])[
        :PLACEHOLDER_MAX_CHARS
    ]
