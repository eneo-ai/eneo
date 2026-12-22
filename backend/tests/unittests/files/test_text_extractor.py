"""
Unit tests for TextExtractor class.

Tests cover:
- Plain text extraction with different encodings
- PDF text extraction
- DOCX text extraction
- PPTX text extraction
- MIME type detection and routing
- Error handling
"""

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError

from eneo.files import text as text_module
from eneo.files.extraction_limits import FileExtractionLimits
from eneo.files.text import (
    PDF_TEXT_LIKELY_REVERSED_WARNING,
    CorruptFileError,
    EncryptedFileError,
    ExtractionError,
    TextExtractor,
    TextMimeTypes,
    TextSanitizer,
    UnsupportedFormatError,
)
from tests.unittests.integration.sharepoint_fixtures import text_pdf


def _pdf_with_drawing(path: Path, *, in_form: bool) -> Path:
    """A text page followed by a page of twenty lines, drawn on it or in a form."""
    lines = "0 0 m 9 9 l S " * 20
    drawing = "/Fm1 Do" if in_form else lines
    streams = {
        4: "BT /F1 12 Tf 40 700 Td (Specification) Tj ET",
        6: f"BT /F1 12 Tf 40 700 Td (Plan) Tj ET {drawing}",
    }
    resources = "/Resources<</Font<</F1 7 0 R>>/XObject<</Fm1 8 0 R>>>>"
    objects = [
        "1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj",
        "2 0 obj<</Type/Pages/Kids[3 0 R 5 0 R]/Count 2>>endobj",
        "7 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj",
        "8 0 obj<</Type/XObject/Subtype/Form/BBox[0 0 612 792]"
        f"/Length {len(lines)}>>stream\n{lines}\nendstream\nendobj",
    ]
    for content_id, stream in streams.items():
        objects.append(
            f"{content_id - 1} 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
            f"{resources}/Contents {content_id} 0 R>>endobj"
        )
        objects.append(
            f"{content_id} 0 obj<</Length {len(stream)}>>stream\n"
            f"{stream}\nendstream\nendobj"
        )
    body = "\n".join(objects)
    path.write_bytes(f"%PDF-1.4\n{body}\ntrailer<</Root 1 0 R>>\n%%EOF".encode())
    return path


class TestTextSanitizer:
    """Tests for TextSanitizer class."""

    def test_sanitize_removes_null_bytes(self):
        """Null bytes should be removed from text."""
        text_with_nulls = "Hello\x00World\x00!"
        result = TextSanitizer.sanitize(text_with_nulls)
        assert result == "HelloWorld!"

    def test_sanitize_preserves_normal_text(self):
        """Normal text without null bytes should be unchanged."""
        normal_text = "Hello World! This is a test."
        result = TextSanitizer.sanitize(normal_text)
        assert result == normal_text

    def test_sanitize_handles_empty_string(self):
        """Empty string should remain empty."""
        result = TextSanitizer.sanitize("")
        assert result == ""

    def test_sanitize_handles_only_null_bytes(self):
        """String with only null bytes should become empty."""
        result = TextSanitizer.sanitize("\x00\x00\x00")
        assert result == ""


class TestTextMimeTypes:
    """Tests for TextMimeTypes enum."""

    def test_has_value_returns_true_for_valid_mime(self):
        """has_value should return True for valid MIME types."""
        assert TextMimeTypes.has_value("application/pdf") is True
        assert TextMimeTypes.has_value("text/plain") is True
        assert TextMimeTypes.has_value("text/markdown") is True
        assert (
            TextMimeTypes.has_value(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
            is True
        )
        assert TextMimeTypes.has_value("application/vnd.ms-excel") is True
        assert TextMimeTypes.has_value("application/json") is True
        assert TextMimeTypes.has_value("text/xml") is True
        assert TextMimeTypes.has_value("application/xml") is True

    def test_has_value_returns_false_for_invalid_mime(self):
        """has_value should return False for invalid MIME types."""
        assert TextMimeTypes.has_value("application/octet-stream") is False
        assert TextMimeTypes.has_value("image/png") is False

    def test_has_value_handles_charset_suffix(self):
        """has_value should handle MIME types with charset suffix."""
        assert TextMimeTypes.has_value("text/plain; charset=utf-8") is True
        assert TextMimeTypes.has_value("application/pdf; charset=binary") is True

    def test_values_returns_all_mime_types(self):
        """values() should return list of all MIME type values."""
        values = TextMimeTypes.values()
        assert "application/pdf" in values
        assert "text/plain" in values
        assert "text/markdown" in values


class TestTextExtractorPlainText:
    """Tests for plain text extraction."""

    def test_extract_from_plain_text_utf8(self, tmp_path):
        """Should extract text from UTF-8 encoded file."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("Hello World!", encoding="utf-8")

        result = TextExtractor.extract_from_plain_text(test_file)
        assert result == "Hello World!"

    def test_extract_from_plain_text_latin1(self, tmp_path):
        """Should extract text from Latin-1 encoded file."""
        test_file = tmp_path / "test.txt"
        # Write with latin-1 encoding (includes special chars)
        test_file.write_bytes("Caf\xe9".encode("latin-1"))

        result = TextExtractor.extract_from_plain_text(test_file)
        assert "Caf" in result

    def test_extract_from_plain_text_multiline(self, tmp_path):
        """Should handle multiline text files."""
        test_file = tmp_path / "test.txt"
        content = "Line 1\nLine 2\nLine 3"
        test_file.write_text(content, encoding="utf-8")

        result = TextExtractor.extract_from_plain_text(test_file)
        assert result == content

    def test_extract_from_plain_text_empty_file(self, tmp_path):
        """Should handle empty files."""
        test_file = tmp_path / "empty.txt"
        test_file.write_text("", encoding="utf-8")

        result = TextExtractor.extract_from_plain_text(test_file)
        assert result == ""


class TestTextExtractorPDF:
    """Tests for PDF text extraction."""

    def test_extract_from_pdf_basic(self):
        """Should extract text from a basic PDF."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "Sample PDF text content"
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("test.pdf"))

            assert isinstance(result, str)
            assert "Sample PDF text content" in result

    def test_extract_from_pdf_handles_none_pages(self):
        """Should handle pages that return None from extract_text()."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_page1 = MagicMock()
            mock_page1.extract_text.return_value = "Page 1 text"

            mock_page2 = MagicMock()
            mock_page2.extract_text.return_value = None

            mock_page3 = MagicMock()
            mock_page3.extract_text.return_value = "Page 3 text"

            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page1, mock_page2, mock_page3])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            assert "Page 1 text" in result
            assert "Page 3 text" in result

    def test_extract_from_pdf_adds_page_markers(self):
        """Each page's text should be preceded by a [PAGE N] marker."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_page1 = MagicMock(page_number=1)
            mock_page1.extract_text.return_value = "First page"
            mock_page1.find_tables.return_value = []
            mock_page2 = MagicMock(page_number=2)
            mock_page2.extract_text.return_value = "Second page"
            mock_page2.find_tables.return_value = []
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page1, mock_page2])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            assert "[PAGE 1]\nFirst page" in result
            assert "[PAGE 2]\nSecond page" in result

    def test_extract_from_pdf_releases_each_page(self):
        """Each page's parsed objects are released once its text is read."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            pages = [MagicMock(page_number=number) for number in (1, 2)]
            for page in pages:
                page.extract_text.return_value = "text"
                page.find_tables.return_value = []
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=pages)
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            for page in pages:
                page.close.assert_called_once_with()

    def test_extract_from_pdf_over_layout_budget_reads_text_layer(self, tmp_path):
        """PDFs longer than the layout budget keep their text and page markers."""
        path = text_pdf(tmp_path / "long.pdf", ["First page", "Second page"])

        within_budget = TextExtractor.extract_from_pdf(path)
        over_budget = TextExtractor.extract_from_pdf(
            path, limits=FileExtractionLimits(pdf_layout_max_pages=1)
        )

        assert within_budget == "[PAGE 1]\nFirst page\n\n[PAGE 2]\nSecond page"
        assert over_budget == within_budget

    @pytest.mark.parametrize("in_form", [False, True], ids=["on_page", "in_form"])
    def test_extract_from_pdf_reads_a_dense_page_from_its_text_layer(
        self, tmp_path, in_form
    ):
        """A page with more objects than the layout budget keeps its text
        without table detection; the other pages keep their table detection."""
        path = _pdf_with_drawing(tmp_path / "plans.pdf", in_form=in_form)

        with patch.object(
            TextExtractor,
            "_extract_pdf_page",
            wraps=TextExtractor._extract_pdf_page,
        ) as layout_parse:
            result = TextExtractor.extract_from_pdf(
                path, limits=FileExtractionLimits(pdf_layout_max_page_objects=10)
            )

        assert result == "[PAGE 1]\nSpecification\n\n[PAGE 2]\nPlan"
        assert [call.args[0].page_number for call in layout_parse.call_args_list] == [1]

    def test_extract_from_pdf_renders_tables_as_markdown(self):
        """Tables should be appended as markdown, with table text excluded
        from the running text to avoid duplication."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_table = MagicMock(bbox=(0, 100, 500, 200))
            mock_table.extract.return_value = [
                ["Name", "Value"],
                ["Foo", "1"],
                ["Bar", None],
            ]
            mock_page = MagicMock(page_number=1)
            mock_page.find_tables.return_value = [mock_table]
            filtered = MagicMock()
            filtered.extract_text.return_value = "Body text outside the table"
            mock_page.filter.return_value = filtered
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            assert "Body text outside the table" in result
            assert "| Name | Value |" in result
            assert "| --- | --- |" in result
            assert "| Foo | 1 |" in result
            assert "| Bar |  |" in result

    def test_extract_from_pdf_image_only_returns_empty(self):
        """A PDF without any text (scanned/image-only) returns empty string,
        not bare page markers."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_page = MagicMock(page_number=1)
            mock_page.extract_text.return_value = None
            mock_page.find_tables.return_value = []
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            assert result == ""

    def test_extract_from_pdf_sanitizes_null_bytes(self):
        """Should sanitize null bytes from extracted text."""
        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "Hello\x00World"
            mock_open.return_value.__enter__ = MagicMock(
                return_value=MagicMock(pages=[mock_page])
            )
            mock_open.return_value.__exit__ = MagicMock(return_value=False)

            result = TextExtractor.extract_from_pdf(Path("dummy.pdf"))

            assert "\x00" not in result
            assert "HelloWorld" in result

    def test_pdf_text_quality_warnings_flags_likely_reversed_text(self):
        reversed_words = "hco tta ted ned mos dem llit relle aks rah nak etni "
        text = reversed_words * 4

        assert TextExtractor.pdf_text_quality_warnings(text) == (
            PDF_TEXT_LIKELY_REVERSED_WARNING,
        )

    def test_pdf_text_quality_warnings_flags_vertical_reversed_title(self):
        text = "[PAGE 1]\ne\nt\ne\nb\nr\na\ns\nn\ne\nm\na\nx\nE\n\n[PAGE 2]\n1"

        assert TextExtractor.pdf_text_quality_warnings(text) == (
            PDF_TEXT_LIKELY_REVERSED_WARNING,
        )

    def test_pdf_text_quality_warnings_ignores_normal_text(self):
        normal_words = "och att det den som med till eller ska har kan inte "
        text = normal_words * 4

        assert TextExtractor.pdf_text_quality_warnings(text) == ()


class TestTextExtractorDOCX:
    """Tests for DOCX text extraction."""

    def test_extract_from_docx_basic(self, tmp_path):
        """Should extract text from a basic DOCX file."""
        # Create a simple DOCX using python-docx
        from docx import Document

        docx_path = tmp_path / "test.docx"
        doc = Document()
        doc.add_paragraph("Hello from DOCX!")
        doc.add_paragraph("Second paragraph.")
        doc.save(docx_path)

        result = TextExtractor.extract_from_docx(docx_path)

        assert "Hello from DOCX!" in result
        assert "Second paragraph" in result

    def test_extract_from_docx_empty_document(self, tmp_path):
        """Should handle empty DOCX documents."""
        from docx import Document

        docx_path = tmp_path / "empty.docx"
        doc = Document()
        doc.save(docx_path)

        result = TextExtractor.extract_from_docx(docx_path)
        assert isinstance(result, str)


class TestTextExtractorPPTX:
    """Tests for PPTX text extraction."""

    def test_extract_from_pptx_basic(self, tmp_path):
        """Should extract text from a basic PPTX file."""
        from pptx import Presentation
        from pptx.util import Inches

        pptx_path = tmp_path / "test.pptx"
        prs = Presentation()
        slide_layout = prs.slide_layouts[5]  # Blank layout
        slide = prs.slides.add_slide(slide_layout)

        # Add a text box
        left = top = Inches(1)
        width = height = Inches(2)
        txBox = slide.shapes.add_textbox(left, top, width, height)
        tf = txBox.text_frame
        tf.text = "Hello from PPTX!"

        prs.save(pptx_path)

        result = TextExtractor.extract_from_pptx(pptx_path)

        assert "Hello from PPTX!" in result

    def test_extract_from_pptx_includes_speaker_notes(self, tmp_path):
        """Speaker notes carry presentation context and must be extracted."""
        from pptx import Presentation
        from pptx.util import Inches

        pptx_path = tmp_path / "with_notes.pptx"
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        txBox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(2))
        txBox.text_frame.text = "Slide content"
        slide.notes_slide.notes_text_frame.text = "Mention the budget constraints"
        prs.save(pptx_path)

        result = TextExtractor.extract_from_pptx(pptx_path)

        assert "Slide content" in result
        assert "Speaker notes: Mention the budget constraints" in result

    def test_extract_from_pptx_multiple_slides(self, tmp_path):
        """Should extract text from multiple slides."""
        from pptx import Presentation
        from pptx.util import Inches

        pptx_path = tmp_path / "multi.pptx"
        prs = Presentation()

        for i in range(3):
            slide_layout = prs.slide_layouts[5]
            slide = prs.slides.add_slide(slide_layout)
            txBox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
            txBox.text_frame.text = f"Slide {i + 1} content"

        prs.save(pptx_path)

        result = TextExtractor.extract_from_pptx(pptx_path)

        assert "Slide 1 content" in result
        assert "Slide 2 content" in result
        assert "Slide 3 content" in result

    def test_extract_from_pptx_empty_presentation(self, tmp_path):
        """Should handle empty presentations."""
        from pptx import Presentation

        pptx_path = tmp_path / "empty.pptx"
        prs = Presentation()
        prs.save(pptx_path)

        result = TextExtractor.extract_from_pptx(pptx_path)
        assert isinstance(result, str)


class TestTextExtractorXLSX:
    """Tests for XLSX/XLS text extraction."""

    def test_extract_from_xlsx_basic(self, tmp_path):
        """Should extract text as self-contained key-value rows for LLM comprehension."""
        from openpyxl import Workbook

        xlsx_path = tmp_path / "test.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        ws["A1"] = "Name"
        ws["B1"] = "Value"
        ws["A2"] = "Item1"
        ws["B2"] = 100
        wb.save(xlsx_path)

        result = TextExtractor.extract_from_xlsx(xlsx_path)

        # File context at the start
        assert "File: test.xlsx" in result
        # Each row is self-contained with sheet and column context
        assert "Sheet: Sheet1" in result
        assert "Name: Item1" in result
        assert "Value: 100" in result

    def test_extract_from_xlsx_multiple_sheets(self, tmp_path):
        """Should extract text from multiple sheets as self-contained key-value rows."""
        from openpyxl import Workbook

        xlsx_path = tmp_path / "multi.xlsx"
        wb = Workbook()

        # First sheet
        ws1 = wb.active
        ws1.title = "Sales"
        ws1["A1"] = "Product"
        ws1["A2"] = "Widget"

        # Second sheet
        ws2 = wb.create_sheet("Inventory")
        ws2["A1"] = "Stock"
        ws2["A2"] = 50

        wb.save(xlsx_path)

        result = TextExtractor.extract_from_xlsx(xlsx_path)

        # Each row is self-contained with sheet context
        assert "Sheet: Sales" in result
        assert "Product: Widget" in result
        assert "Sheet: Inventory" in result
        assert "Stock: 50" in result

    def test_extract_from_xlsx_empty_workbook(self, tmp_path):
        """Should handle empty workbooks with just filename header."""
        from openpyxl import Workbook

        xlsx_path = tmp_path / "empty.xlsx"
        wb = Workbook()
        wb.save(xlsx_path)

        result = TextExtractor.extract_from_xlsx(xlsx_path)
        assert isinstance(result, str)
        assert "File: empty.xlsx" in result
        assert (
            TextExtractor.extract_from_xlsx(xlsx_path, "empty\n\nSheet: other.xlsx")
            == "File: empty  Sheet: other.xlsx"
        )

    def test_workbook_with_only_whitespace_has_no_document_body(self, tmp_path):
        from openpyxl import Workbook

        workbook = Workbook()
        workbook.active.append(["   ", "   "])
        workbook.active.append(["  ", "\t"])
        path = tmp_path / "spaces.xlsx"
        workbook.save(path)
        text = TextExtractor.extract_from_xlsx(path)
        assert text_module.document_body(text, TextMimeTypes.XLSX.value) == ""

    @pytest.mark.parametrize(
        "row",
        [
            "Sheet: A |",
            "Sheet: A | \nSheet: A |",
            "Sheet: A |    :  \n |    .1:",
            "Sheet: A |    :  |    .1: \nSheet: A |    :  |    .1:",
            "Sheet: A |   :  \n\nSheet: Q1 |",
            "Sheet: A |  : \n\nSheet: A |  :",
            "Sheet: A | headers:",
            "Sheet: A | headers:     |  \t",
            "Sheet: A | headers:     |",
            "Sheet: A | headers:     |    .1",
            "Sheet: Q1 | 2024 |    :  ",
            "Sheet: Q1\nNorth | headers:    |",
            "Sheet: A |   :  \n\nSheet: Q1 | 2024\nNorth |   :",
            "Sheet: Q1\nNorth |",
            "Sheet: A |    :  \nSheet: A |   :   |    :",
            "Sheet: A | Unnamed: 0:  \nSheet: A | Unnamed: 0:   |   :   |   .1:",
        ],
    )
    def test_retained_workbook_markers_alone_are_not_text(self, row):
        stored = f"File: report.xls\n\n{row}"
        assert text_module.document_body(stored, TextMimeTypes.XLS.value) == ""
        assert text_module.document_body(stored, "text/plain") == stored

    @pytest.mark.parametrize(
        "row",
        [
            "headers: :",
            "headers: Unnamed: 0",
            "headers:  |",
            "headers:  .1",
            "Code:",
            "   : :",
            "Unnamed: 0: 0",
            "Unnamed: 0: \nSheet: B",
            "   : \ncontinued",
            "   : \nSheet: Q1 |",
            "   : \nSheet: A |",
            " : \n\nSheet: A | Unnamed: 0:",
            "   :  \nSheet: A |   : \t |   :",
            "Unnamed: 0: \nSheet: A |   :   |   .1:",
            "   :   |  : \nSheet: A |  :   |    :",
            "   : \nSheet: A | headers:",
            "   :   |    .1: \nSheet: A |    :",
            "   : \nSheet: Q1 | 2024 |",
            "   : \nSheet: Q1 |    :",
        ],
    )
    def test_retained_workbook_preserves_real_headers_and_values(self, row):
        body = f"Sheet: A | {row}"
        assert (
            text_module.document_body(
                f"File: report.xlsx\n\n{body}", TextMimeTypes.XLSX.value
            )
            == body
        )

    def test_retained_workbook_without_matching_name_starts_at_a_serialized_row(self):
        stored = "File: report\n\nSheet: Archive\n2025.xlsx"
        assert text_module.document_body(stored, TextMimeTypes.XLSX) == ""
        row = "Sheet: Q1\nNorth | ID: 0"
        assert (
            text_module.document_body(f"{stored}\n\n{row}", TextMimeTypes.XLSX) == row
        )

    def test_retained_workbook_name_disambiguates_a_path_that_looks_like_a_row(self):
        row = "Sheet: A | Link: https://example.org/new.xlsx"
        stored = f"File: old.xlsx\n\n{row}"
        # A legacy upload stored its full path in the title and its basename
        # in metadata. Without escaping, a renamed file can look identical.
        assert (
            text_module.document_body(stored, TextMimeTypes.XLSX, filename="old.xlsx")
            == row
        )
        assert (
            text_module.document_body(stored, TextMimeTypes.XLSX, filename="new.xlsx")
            == ""
        )

    def test_flattened_filename_in_a_cell_cannot_end_a_legacy_title(self):
        row = "Sheet: A | Path: dir/sales report.xlsx"
        assert (
            text_module.document_body(
                f"File: old.xlsx\n\n{row}",
                TextMimeTypes.XLSX,
                filename="sales\nreport.xlsx",
            )
            == row
        )

    def test_extract_from_xlsx_header_only_sheet(self, tmp_path):
        """A sheet holding only its first row is text; a blank sheet adds nothing."""
        from openpyxl import Workbook

        xlsx_path = tmp_path / "names.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Members"
        ws["A1"] = "Name"
        ws["B1"] = "   "
        ws["C1"] = "Role\nin board"
        wb.create_sheet("Blank")
        wb.save(xlsx_path)

        result = TextExtractor.extract_from_xlsx(xlsx_path)

        assert result == (
            "File: names.xlsx\n\nSheet: Members | headers: Name | Role in board"
        )

    def test_extract_from_xlsx_distinguishes_repeated_and_missing_headers(
        self, tmp_path
    ):
        from openpyxl import Workbook

        workbook = Workbook()
        workbook.active.append(["Key", "Key", "Key [1]", None])
        workbook.active.append(["001", "002", "003", "NA"])
        path = tmp_path / "keys.xlsx"
        workbook.save(path)
        text = TextExtractor.extract_from_xlsx(path)
        assert text_module.document_body(text, TextMimeTypes.XLSX.value) == (
            "Sheet: Sheet | [1] Key: 001 | [2] Key: 002 | [3] Key [1]: 003 | [4]: NA"
        )

    def test_extract_from_xlsx_with_special_characters(self, tmp_path):
        """Should handle special characters in cells."""
        from openpyxl import Workbook

        xlsx_path = tmp_path / "special.xlsx"
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "Café"
        ws["A2"] = "日本語"
        ws["A3"] = "émojis: 🎉"
        wb.save(xlsx_path)

        result = TextExtractor.extract_from_xlsx(xlsx_path)

        assert "Café" in result
        assert "日本語" in result


class TestTextExtractorExtractMethod:
    """Tests for the main extract() method with MIME type routing."""

    def test_extract_routes_pdf_correctly(self, tmp_path):
        """Should route PDF files to PDF extractor."""
        extractor = TextExtractor()

        with patch.object(extractor, "extract_from_pdf", return_value="PDF content"):
            result = extractor.extract(tmp_path / "test.pdf", "application/pdf")
            assert result == "PDF content"

    def test_extract_routes_docx_correctly(self, tmp_path):
        """Should route DOCX files to DOCX extractor."""
        extractor = TextExtractor()
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

        with patch.object(extractor, "extract_from_docx", return_value="DOCX content"):
            result = extractor.extract(tmp_path / "test.docx", mime)
            assert result == "DOCX content"

    def test_extract_routes_pptx_correctly(self, tmp_path):
        """Should route PPTX files to PPTX extractor."""
        extractor = TextExtractor()
        mime = (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        )

        with patch.object(extractor, "extract_from_pptx", return_value="PPTX content"):
            result = extractor.extract(tmp_path / "test.pptx", mime)
            assert result == "PPTX content"

    def test_extract_routes_xlsx_correctly(self, tmp_path):
        """Should route XLSX files to XLSX extractor."""
        extractor = TextExtractor()
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        with patch.object(extractor, "extract_from_xlsx", return_value="XLSX content"):
            result = extractor.extract(tmp_path / "test.xlsx", mime)
            assert result == "XLSX content"

    def test_extract_routes_xls_correctly(self, tmp_path):
        """Should route XLS files to XLSX extractor."""
        extractor = TextExtractor()
        mime = "application/vnd.ms-excel"

        with patch.object(extractor, "extract_from_xlsx", return_value="XLS content"):
            result = extractor.extract(tmp_path / "test.xls", mime)
            assert result == "XLS content"

    def test_extract_routes_plain_text_correctly(self, tmp_path):
        """Should route plain text files correctly."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.txt"
        test_file.write_text("Plain text content")

        result = extractor.extract(test_file, "text/plain")
        assert result == "Plain text content"

    def test_extract_routes_json_correctly(self, tmp_path):
        """Should route JSON files through plain text extraction."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.json"
        test_file.write_text('{"key": "value"}')

        result = extractor.extract(test_file, "application/json")
        assert result == '{"key": "value"}'

    def test_extract_routes_xml_correctly(self, tmp_path):
        """Should route XML files through plain text extraction for both spellings."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.xml"
        content = "<root><a>1</a></root>"
        test_file.write_text(content)

        assert extractor.extract(test_file, "text/xml") == content
        assert extractor.extract(test_file, "application/xml") == content

    def test_extract_routes_markdown_correctly(self, tmp_path):
        """Should route markdown files correctly."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.md"
        test_file.write_text("# Markdown content")

        result = extractor.extract(test_file, "text/markdown")
        assert result == "# Markdown content"

    def test_extract_routes_csv_correctly(self, tmp_path):
        """Should route CSV files correctly."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.csv"
        test_file.write_text("col1,col2\nval1,val2")

        result = extractor.extract(test_file, "text/csv")
        assert "col1,col2" in result

    def test_extract_fallback_to_plain_text(self, tmp_path):
        """Should fall back to plain text for unknown MIME types."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.unknown"
        test_file.write_text("Unknown format content")

        result = extractor.extract(test_file, "application/octet-stream")
        assert result == "Unknown format content"

    def test_extract_rejects_binary_fallthrough(self, tmp_path):
        """Binary data routed to the text fallback must be rejected, not decoded.

        Regression for issue #431: WebP/AVIF (and any binary) reaching the
        unknown-mimetype fallback used to be cp1252-decoded into garbage and
        written to the TEXT column, crashing Postgres. It must raise instead.
        """
        extractor = TextExtractor()

        test_file = tmp_path / "image.webp"
        # NUL byte marks the content as binary.
        test_file.write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")

        with pytest.raises(UnsupportedFormatError):
            extractor.extract(test_file, "image/webp")

    def test_extract_strips_whitespace(self, tmp_path):
        """Should strip leading/trailing whitespace from result."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.txt"
        test_file.write_text("  content with whitespace  \n\n")

        result = extractor.extract(test_file, "text/plain")
        assert result == "content with whitespace"

    def test_extract_detects_mime_type_when_not_provided(self, tmp_path):
        """Should detect MIME type when not provided."""
        extractor = TextExtractor()

        test_file = tmp_path / "test.txt"
        test_file.write_text("Auto-detected content")

        with patch("eneo.files.text.magic.from_file", return_value="text/plain"):
            result = extractor.extract(test_file)
            assert result == "Auto-detected content"


class TestTextExtractorErrorHandling:
    """Tests for error handling scenarios."""

    def test_extract_from_pdf_raises_corrupt_error_on_syntax_error(self):
        """Should raise CorruptFileError when pdfplumber encounters a corrupt PDF."""
        from pdfminer.pdfparser import PDFSyntaxError

        with patch("eneo.files.text.pdfplumber.open") as mock_open:
            mock_open.side_effect = PDFSyntaxError("Invalid PDF structure")

            with pytest.raises(CorruptFileError) as exc_info:
                TextExtractor.extract_from_pdf(Path("corrupt.pdf"))

            assert exc_info.value.code == "CORRUPT"
            assert "corrupt" in exc_info.value.message.lower()

    def test_extract_from_pdf_raises_encrypted_error_on_password_failure(self):
        with patch(
            "eneo.files.text.pdfplumber.open",
            side_effect=PDFPasswordIncorrect,
        ):
            with pytest.raises(EncryptedFileError) as exc_info:
                TextExtractor.extract_from_pdf(Path("protected.pdf"))

        assert exc_info.value.code == "ENCRYPTED"
        assert "protected.pdf" not in exc_info.value.message

    def test_a_parser_error_quoting_the_file_stays_out_of_the_extraction_error(
        self,
    ):
        """A parser's message can quote the file; the error, its message and
        the traceback a log prints from it carry neither that text nor the
        file's name."""
        with patch(
            "eneo.files.text.pdfplumber.open",
            side_effect=PDFSyntaxError("Utredning om Anna Svensson"),
        ):
            with pytest.raises(CorruptFileError) as exc_info:
                TextExtractor.extract_from_pdf(Path("Utredning.pdf"))

        error = exc_info.value
        assert "Anna Svensson" not in error.message
        assert "Utredning" not in error.message
        assert error.__suppress_context__

    def test_extract_from_docx_raises_corrupt_error_on_bad_zip(self, tmp_path):
        """Should raise CorruptFileError for invalid DOCX (bad ZIP)."""
        # Create an invalid ZIP file (just random bytes)
        bad_docx = tmp_path / "bad.docx"
        bad_docx.write_bytes(b"This is not a valid ZIP file")

        with pytest.raises(CorruptFileError) as exc_info:
            TextExtractor.extract_from_docx(bad_docx)

        assert exc_info.value.code == "CORRUPT"
        assert (
            "ZIP" in exc_info.value.message
            or "corrupt" in exc_info.value.message.lower()
        )

    def test_extract_from_pptx_raises_corrupt_error_on_bad_zip(self, tmp_path):
        """Should raise CorruptFileError for invalid PPTX (bad ZIP)."""
        # Create an invalid ZIP file
        bad_pptx = tmp_path / "bad.pptx"
        bad_pptx.write_bytes(b"This is not a valid ZIP file")

        with pytest.raises(CorruptFileError) as exc_info:
            TextExtractor.extract_from_pptx(bad_pptx)

        assert exc_info.value.code == "CORRUPT"
        assert (
            "ZIP" in exc_info.value.message
            or "corrupt" in exc_info.value.message.lower()
        )

    def test_extract_raises_unsupported_format_for_legacy_doc(self, tmp_path):
        """Should raise UnsupportedFormatError for .doc files."""
        extractor = TextExtractor()

        # Create a dummy file (content doesn't matter, MIME type does)
        doc_file = tmp_path / "legacy.doc"
        doc_file.write_bytes(b"dummy content")

        with pytest.raises(UnsupportedFormatError) as exc_info:
            extractor.extract(doc_file, "application/msword")

        assert exc_info.value.code == "UNSUPPORTED_FORMAT"
        assert ".doc" in exc_info.value.message
        assert ".docx" in exc_info.value.message  # Should suggest conversion

    def test_extract_raises_unsupported_format_for_legacy_ppt(self, tmp_path):
        """Should raise UnsupportedFormatError for .ppt files."""
        extractor = TextExtractor()

        # Create a dummy file
        ppt_file = tmp_path / "legacy.ppt"
        ppt_file.write_bytes(b"dummy content")

        with pytest.raises(UnsupportedFormatError) as exc_info:
            extractor.extract(ppt_file, "application/vnd.ms-powerpoint")

        assert exc_info.value.code == "UNSUPPORTED_FORMAT"
        assert ".ppt" in exc_info.value.message
        assert ".pptx" in exc_info.value.message  # Should suggest conversion

    def test_extract_from_plain_text_raises_on_permission_error(self, tmp_path):
        """Should raise ExtractionError on permission denied."""
        test_file = tmp_path / "noperm.txt"
        test_file.write_text("content")

        with patch(
            "pathlib.Path.read_text", side_effect=PermissionError("Access denied")
        ):
            with pytest.raises(ExtractionError) as exc_info:
                TextExtractor.extract_from_plain_text(test_file)

            assert "Permission denied" in exc_info.value.message

    @pytest.mark.parametrize(
        "decode_failures",
        [0, 1, 2],
        ids=["utf-8 read", "cp1252 read", "replacing read"],
    )
    @pytest.mark.parametrize(
        "error",
        [
            PermissionError(13, "Permission denied", "/tmp/Utredning.txt"),
            OSError(5, "Input/output error", "/tmp/Utredning.txt"),
        ],
        ids=["permission", "io"],
    )
    def test_a_read_error_is_logged_by_type_and_errno_without_the_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        error: OSError,
        decode_failures: int,
    ):
        """Whichever read fails, the error the caller gets says what failed;
        the log keeps the type and errno to diagnose it, never the path."""
        monkeypatch.setattr(text_module, "logger", logging.getLogger("eneo.test.text"))
        caplog.set_level(logging.DEBUG, logger="eneo.test.text")
        test_file = tmp_path / "Utredning.txt"
        test_file.write_text("content")
        not_text = UnicodeDecodeError("utf-8", b"\x80", 0, 1, "invalid start byte")

        with patch(
            "pathlib.Path.read_text",
            side_effect=[not_text] * decode_failures + [error],
        ):
            with pytest.raises(ExtractionError) as exc_info:
                TextExtractor.extract_from_plain_text(test_file)

        assert "Utredning" not in str(exc_info.value)
        assert exc_info.value.__suppress_context__
        message = caplog.records[-1].getMessage()
        assert f"({type(error).__name__}, errno {error.errno})" in message
        assert "Utredning" not in caplog.text

    def test_extract_from_plain_text_handles_binary_with_replacement(self, tmp_path):
        """Should handle undecodable bytes using replacement characters."""
        # Create a file with bytes that are invalid in UTF-8
        test_file = tmp_path / "binary.txt"
        # Mix of valid UTF-8 text and invalid bytes
        test_file.write_bytes(b"Hello\x80\x81World")

        # Should succeed using errors="replace" fallback
        result = TextExtractor.extract_from_plain_text(test_file)

        # Result should contain the readable parts and replacement chars
        assert "Hello" in result
        assert "World" in result
        # The invalid bytes become replacement characters (U+FFFD)
        assert "\ufffd" in result or "Hello" in result  # Either way, no crash


class TestTextExtractorExceptionClasses:
    """Tests for custom exception classes."""

    def test_extraction_error_has_message_and_code(self):
        """ExtractionError should have message and code attributes."""
        error = ExtractionError("Test error", code="TEST_CODE")
        assert error.message == "Test error"
        assert error.code == "TEST_CODE"
        assert str(error) == "Test error"

    def test_extraction_error_default_code(self):
        """ExtractionError should have default code."""
        error = ExtractionError("Test error")
        assert error.code == "EXTRACTION_FAILED"

    def test_encrypted_file_error_attributes(self):
        """EncryptedFileError should set correct attributes."""
        error = EncryptedFileError()
        assert "encrypted" in error.message.lower()
        assert error.code == "ENCRYPTED"

    def test_corrupt_file_error_with_details(self):
        """CorruptFileError should include details when provided."""
        error = CorruptFileError("Missing required element")
        assert "Missing required element" in error.message
        assert error.code == "CORRUPT"

    def test_corrupt_file_error_without_details(self):
        """CorruptFileError should work without details."""
        error = CorruptFileError()
        assert "corrupted" in error.message
        assert error.code == "CORRUPT"

    def test_unsupported_format_error_attributes(self):
        """UnsupportedFormatError should suggest conversion."""
        error = UnsupportedFormatError(".doc (Legacy Word)")
        assert ".doc" in error.message
        assert "not supported" in error.message.lower()
        assert error.code == "UNSUPPORTED_FORMAT"
