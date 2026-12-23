"""Which synced files keep their original bytes, and the stub for one too heavy to extract."""

from eneo.files.tabular_index import is_table_index_text
from eneo.integration.infrastructure.content_service.originals import (
    build_tabular_placeholder_text,
    original_media_type,
    retain_original_bytes,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class TestAllowlist:
    def test_tabular_extensions_are_retained_with_their_media_type(self):
        assert original_media_type("Budget 2026.XLSX") == XLSX
        assert original_media_type("export.csv") == "text/csv"
        assert original_media_type("export.tsv") == "text/tab-separated-values"
        assert retain_original_bytes("a/b/report.xlsx")

    def test_other_documents_keep_text_only(self):
        for name in ("deck.pptx", "policy.docx", "scan.pdf", "notes.txt", "noext"):
            assert original_media_type(name) is None
            assert not retain_original_bytes(name)

    def test_header_decides_only_without_an_extension(self):
        assert original_media_type("download", "text/csv; charset=utf-8") == "text/csv"
        assert original_media_type("deck.pptx", XLSX) is None
        assert original_media_type("download", "application/pdf") is None


class TestPlaceholder:
    def test_names_the_file_and_points_to_the_tools(self):
        text = build_tabular_placeholder_text("sales.xlsx")
        assert text.startswith("Spreadsheet: sales.xlsx")
        assert is_table_index_text(text)

    def test_stub_is_bounded(self):
        assert len(build_tabular_placeholder_text("x" * 5000)) <= 2000
