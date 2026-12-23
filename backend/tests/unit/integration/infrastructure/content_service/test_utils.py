"""Synced spreadsheets: what a download is indexed as, and what is kept of it."""

import io

import pytest
from openpyxl import Workbook

from eneo.files import tabular_index
from eneo.integration.infrastructure.content_service import utils
from eneo.integration.infrastructure.content_service.utils import (
    extract_download,
    extract_every_row,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TSV = "text/tab-separated-values"


def _workbook(rows: int) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Sales"
    sheet.append(["Month", "Amount"])
    for row in range(rows):
        sheet.append([f"month-{row}", row])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _tsv(rows: int) -> bytes:
    lines = "".join(f"{index}\t{index * 2}\n" for index in range(rows))
    return f"n\tdouble\n{lines}".encode()


async def test_a_small_workbook_is_indexed_whole_and_keeps_its_bytes():
    payload = _workbook(2)

    result = await extract_download(payload, XLSX, "sales.xlsx")

    assert result.original is not None and result.original.data == payload
    assert not result.is_table_sample
    assert "month-1" in (result.text or "")


async def test_a_large_workbook_is_sampled_the_way_an_upload_is():
    # Extraction runs in a child process, so the real budget has to be passed.
    result = await extract_download(_workbook(6_000), XLSX, "sales.xlsx")

    assert result.is_table_sample
    assert (result.text or "").startswith("File: sales.xlsx\n\nLarge table: 6000 rows.")
    assert 'Sheet "Sales" (6000 rows): Month, Amount' in (result.text or "")
    assert "month-5999" not in (result.text or "")


async def test_a_large_delimited_file_is_sampled_with_its_own_delimiter(monkeypatch):
    monkeypatch.setattr(tabular_index, "TABULAR_INDEX_MAX_CHARS", 300)

    result = await extract_download(_tsv(100), TSV, "pairs.tsv")

    assert result.is_table_sample
    assert "Table (100 rows): n, double" in (result.text or "")


async def test_every_row_is_available_when_the_original_cannot_be_kept(monkeypatch):
    monkeypatch.setattr(tabular_index, "TABULAR_INDEX_MAX_CHARS", 300)
    result = await extract_download(_tsv(100), TSV, "pairs.tsv")
    assert result.original is not None

    complete = await extract_every_row(result.original)

    assert not complete.is_table_sample
    assert "99\t198" in (complete.text or "")


async def test_other_files_keep_no_bytes_and_are_never_sampled(monkeypatch):
    monkeypatch.setattr(tabular_index, "TABULAR_INDEX_MAX_CHARS", 10)

    result = await extract_download(b"a long note, " * 20, "text/plain", "notes.txt")

    assert result.original is None and not result.is_table_sample
    assert (result.text or "").count("a long note") == 20


@pytest.mark.parametrize("payload", [b"", b"\x00\x01binary"])
async def test_a_file_without_text_still_reports_why(payload):
    result = await utils.extract_download(payload, "text/csv", "empty.csv")

    assert result.text is None and result.skip_reason
