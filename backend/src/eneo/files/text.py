import asyncio
import logging
import math
import multiprocessing
import os
import re
import signal
import time
import zipfile
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import Enum
from multiprocessing.process import BaseProcess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final, Literal

import magic
import pdfplumber
import pptx
from docx2python import docx2python
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pptx.exc import PackageNotFoundError
from pydantic import BaseModel, TypeAdapter

from eneo.files.extraction_limits import (
    FileExtractionLimits,
    get_file_extraction_limits,
)
from eneo.main import process_scratch

logger = logging.getLogger(__name__)

# Use half the reported CPUs for PDF parsing, with at least one slot and a
# two-CPU fallback when the CPU count is unavailable.
_PDF_EXTRACTION_SEMAPHORE = asyncio.Semaphore(max(1, (os.cpu_count() or 2) // 2))


# =============================================================================
# Custom Exceptions
# =============================================================================


class ExtractionError(Exception):
    """Base exception for text extraction failures.

    An error names what went wrong, never the file: its message is logged and
    returned to the client, and a file's name is often what it is about, which
    retention removes with the file. Nor does it carry a parser's own text,
    which can quote the file's content.
    """

    def __init__(self, message: str, code: str = "EXTRACTION_FAILED"):
        self.message = message
        self.code = code
        super().__init__(self.message)


PdfExtractionLimit = Literal["pages", "extracted_bytes", "seconds"]


@dataclass(frozen=True, slots=True)
class PdfExtractionLimits:
    max_pages: int
    max_extracted_bytes: int
    timeout_seconds: int


class PdfExtractionLimitExceeded(ExtractionError):
    """Raised when PDF text extraction exceeds a deployment ceiling."""

    def __init__(
        self,
        limit: PdfExtractionLimit,
        measured: int | float,
        ceiling: int,
        *,
        reason: Literal["extraction_capacity"] | None = None,
    ):
        self.limit: PdfExtractionLimit = limit
        self.measured = measured
        self.ceiling = ceiling
        self.reason = reason
        super().__init__(
            f"PDF extraction exceeds {limit} limit ({measured} > {ceiling})"
        )


class _PdfLimitResult(BaseModel):
    limit: PdfExtractionLimit
    measured: int | float
    ceiling: int


class _PdfErrorResult(BaseModel):
    kind: Literal["encrypted", "corrupt", "error"]
    # The exception's type only: a parser's own text can quote the file.
    error_type: str


_PDF_RESULT: TypeAdapter[str | _PdfLimitResult | _PdfErrorResult] = TypeAdapter(
    str | _PdfLimitResult | _PdfErrorResult
)


class NoExtractableTextError(ExtractionError):
    """Raised when extraction or transcription produces no usable text."""

    def __init__(self) -> None:
        super().__init__("The file contains no extractable text", "NO_EXTRACTABLE_TEXT")


class ExtractionLimitError(ExtractionError):
    def __init__(self, limit: str):
        self.limit = limit
        super().__init__(f"The file exceeded the {limit}", "EXTRACTION_LIMIT")


class PdfPageLimitError(ExtractionLimitError):
    def __init__(self, max_pages: int):
        super().__init__(f"PDF page limit ({max_pages} pages)")


class EncryptedFileError(ExtractionError):
    """Raised for password-protected files."""

    def __init__(self) -> None:
        super().__init__("The file is encrypted/password-protected", "ENCRYPTED")


class CorruptFileError(ExtractionError):
    """Raised for corrupted or malformed files."""

    def __init__(self, details: str = ""):
        message = "The file is corrupted or malformed"
        if details:
            message = f"{message}. {details}"
        super().__init__(message, "CORRUPT")


class UnsupportedFormatError(ExtractionError):
    """Raised for unsupported file formats."""

    def __init__(self, format_type: str):
        super().__init__(
            f"Format '{format_type}' not supported. "
            "Please convert the file to a supported format.",
            "UNSUPPORTED_FORMAT",
        )


# =============================================================================
# MIME Types
# =============================================================================


class MimeTypesBase(str, Enum):
    @classmethod
    def has_value(cls, value: str) -> bool:
        base_value = value.split(";")[0].strip()
        return any(base_value == item.value for item in cls)

    @classmethod
    def values(cls) -> list[str]:
        return [item.value for item in cls]


class TextMimeTypes(MimeTypesBase):
    # Text formats the extractor can handle. Doubles as the upload/attachment
    # allowlist (see limits.limit_service). The crawler maintains its own
    # download policy in crawler.parse_html.CRAWLABLE_DOCUMENT_MIMETYPES — keep
    # the two concerns separate so changing one never silently affects the other.
    # Supported formats
    MD = "text/markdown"
    TXT = "text/plain"
    PDF = "application/pdf"
    DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    TEXT_CSV = "text/csv"
    APP_CSV = "application/csv"
    PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    XLS = "application/vnd.ms-excel"
    JSON = "application/json"
    # Browsers and libmagic disagree on the XML mimetype, so accept both spellings
    XML = "text/xml"
    XML_APP = "application/xml"

    # Legacy formats (for detection/rejection only)
    DOC = "application/msword"
    PPT = "application/vnd.ms-powerpoint"


# =============================================================================
# Text Processing
# =============================================================================

_WORKBOOK_TYPES: Final = (TextMimeTypes.XLSX, TextMimeTypes.XLS)
_WORKBOOK_TITLE: Final = "File: "
_WORKBOOK_TITLE_END: Final = re.compile(r"\s*(?:\n\n(?=Sheet: )|\Z)")
_WORKBOOK_HEADERS: Final = "headers:"
# Sheet names can contain newlines and pipes, but no colon. Consume the
# full prefix before treating any following line as a cell continuation.
_WORKBOOK_ROW_PREFIX: Final = r"Sheet: [^:]+ \|"
_WORKBOOK_ROWS: Final = re.compile(rf"^{_WORKBOOK_ROW_PREFIX}", re.MULTILINE)


def _workbook_has_text(body: str) -> bool:
    """Read legacy rows without splitting a multiline cell at every newline."""
    rows = _WORKBOOK_ROWS.finditer(body)
    row = next(rows, None)
    previous: list[str] | None = None
    while row is not None:
        following = next(rows, None)
        end = following.start() if following else len(body)
        cells = body[row.end() : end].removeprefix(" ").rstrip("\n")
        # A cell can end in a newline. A new sheet also needs a new name.
        sheet_end = following is None or following[0] != row[0]
        if sheet_end and following is not None and not body.endswith("\n\n", 0, end):
            return True

        if cells.startswith(_WORKBOOK_HEADERS):
            # A header-only sheet cannot have another row.
            if previous is not None or not sheet_end or _headers_have_text(cells):
                return True
        else:
            columns = _blank_workbook_columns(cells)
            if columns is None:
                return True
            # Forward filling retained every populated column in order, even
            # when new columns appeared between them. Otherwise this apparent
            # row is a continuation of cell text, not an empty row.
            if previous:
                remaining = iter(columns)
                if any(label not in remaining for label in previous):
                    return True
            previous = None if sheet_end else columns
        row = following
    return False


def _headers_have_text(cells: str) -> bool:
    headers = cells.removeprefix(_WORKBOOK_HEADERS).removeprefix(" ")
    if not headers:
        return False
    columns = headers.removesuffix(" |").split(" | ")
    # Older exports skipped empty labels and only suffixed duplicates.
    # A leading separator or a first label like " .1" is cell data
    # from a column named "headers", not an empty header list.
    if not columns[0] or columns[0].strip():
        return True
    return any(
        header.strip() and not re.fullmatch(r"\s+\.[0-9]+", header)
        for header in columns[1:]
    )


def _blank_workbook_columns(cells: str) -> list[str] | None:
    """Return labels in order, or None if a label or value contains real text."""
    # A row can have no pairs. Within a row every separator must join two
    # pairs, otherwise the pipe itself is cell text.
    if not cells.strip():
        return []
    columns: list[str] = []
    for pair in cells.split(" | "):
        # Pandas named missing headers and suffixed duplicate labels.
        # Even a whitespace-only label has at least one character.
        match = re.fullmatch(r"(Unnamed: [0-9]+|\s+(?:\.[0-9]+)?):\s*", pair)
        if not match:
            return None
        columns.append(match[1])
    return columns


def is_workbook_mimetype(mimetype: object) -> bool:
    return (
        isinstance(mimetype, str)
        and mimetype.partition(";")[0].strip().lower() in _WORKBOOK_TYPES
    )


def _workbook_display_name(filename: str) -> str:
    return filename.replace("\r", " ").replace("\n", " ")


def _workbook_rows(text: str, filename: str | None) -> str:
    # Only the first line can contain a flattened title. Older titles used
    # raw paths spanning multiple lines. A cell can also contain a path.
    if filename:
        display_name = _workbook_display_name(filename)
        first_break = text.find("\n")
        for prefix in re.finditer(rf"(?:\A{_WORKBOOK_TITLE}|/)\s*", text):
            start = prefix.end()
            if text.startswith(filename, start):
                end = start + len(filename)
            elif start < first_break and text.startswith(display_name, start):
                end = start + len(display_name)
            else:
                continue
            boundary = _WORKBOOK_TITLE_END.match(text, end)
            if boundary:
                return text[boundary.end() :]

    # Without a matching name an unescaped title can mimic a row.
    row = re.search(rf"\n\n{_WORKBOOK_ROW_PREFIX}(?: |$)", text)
    return text[row.start() + 2 :] if row else ""


def document_body(
    text: str, mimetype: str | None, *, filename: str | None = None
) -> str:
    """Exclude the workbook's leading filename paragraph, including on stored uploads."""
    if is_workbook_mimetype(mimetype) and text.startswith(_WORKBOOK_TITLE):
        body = _workbook_rows(text, filename)
        return body if _workbook_has_text(body) else ""
    return text


TextExtractionWarning = Literal["pdf_text_likely_reversed"]
PDF_TEXT_LIKELY_REVERSED_WARNING: Final[TextExtractionWarning] = (
    "pdf_text_likely_reversed"
)
TEXT_EXTRACTION_WARNINGS: Final[frozenset[TextExtractionWarning]] = frozenset(
    {PDF_TEXT_LIKELY_REVERSED_WARNING}
)
_PDF_TEXT_MIN_TOKENS_FOR_REVERSAL_WARNING: Final = 40
_PDF_TEXT_MIN_REVERSED_COMMON_TOKENS: Final = 5
_PDF_TEXT_MIN_VERTICAL_LETTER_RUN: Final = 8
_PDF_TEXT_COMMON_WORDS: Final = frozenset(
    (
        "och",
        "att",
        "det",
        "den",
        "som",
        "med",
        "till",
        "eller",
        "ska",
        "har",
        "kan",
        "inte",
    )
)
_PDF_TEXT_REVERSED_COMMON_WORDS: Final = frozenset(
    word[::-1] for word in _PDF_TEXT_COMMON_WORDS
)


def parse_text_extraction_warning(value: object) -> TextExtractionWarning | None:
    if isinstance(value, str) and value in TEXT_EXTRACTION_WARNINGS:
        return value
    return None


class TextSanitizer:
    @staticmethod
    def sanitize(text: str) -> str:
        text = text.replace("\x00", "")
        return text


def _log_read_error(error: OSError) -> None:
    # The error's message holds the path, so only its type and errno.
    logger.warning(
        "Reading a file for extraction failed (%s, errno %s)",
        type(error).__name__,
        error.errno,
    )


class TextExtractor:
    @staticmethod
    def _looks_binary(filepath: Path) -> bool:
        # A NUL byte in the leading chunk reliably marks binary content
        # (images, video, archives); UTF-8/cp1252 text never contains it.
        try:
            with open(filepath, "rb") as f:
                return b"\x00" in f.read(8192)
        except (PermissionError, OSError):
            return False

    @staticmethod
    def extract_from_plain_text(filepath: Path) -> str:
        # Try UTF-8 first, then cp1252 (Windows), then UTF-8 with replacement
        # Avoid latin-1 as it accepts any byte sequence including binary garbage
        try:
            return filepath.read_text("utf-8")
        except UnicodeDecodeError:
            pass
        except PermissionError as e:
            _log_read_error(e)
            raise ExtractionError("Permission denied reading the file") from None
        except OSError as e:
            _log_read_error(e)
            raise ExtractionError("Error reading the file") from None

        try:
            return filepath.read_text("cp1252")
        except UnicodeDecodeError:
            pass
        except OSError as e:
            _log_read_error(e)
            raise ExtractionError("Error reading the file") from None

        # Final fallback: UTF-8 with replacement characters for undecodable bytes
        try:
            return filepath.read_text("utf-8", errors="replace")
        except OSError as e:
            _log_read_error(e)
            raise ExtractionError("Error reading the file") from None

    @staticmethod
    def _table_to_markdown(table: list[list[str | None]]) -> str:
        rows = [
            [(cell or "").replace("\n", " ").strip() for cell in row]
            for row in table
            if any(cell for cell in row)
        ]
        if not rows:
            return ""

        lines = ["| " + " | ".join(rows[0]) + " |"]
        lines.append("| " + " | ".join("---" for _ in rows[0]) + " |")
        for row in rows[1:]:
            # Pad short rows so the markdown stays rectangular
            padded = row + [""] * (len(rows[0]) - len(row))
            lines.append("| " + " | ".join(padded[: len(rows[0])]) + " |")
        return "\n".join(lines)

    @classmethod
    def pdf_text_quality_warnings(cls, text: str) -> tuple[TextExtractionWarning, ...]:
        if cls._looks_likely_reversed_pdf_text(text):
            return (PDF_TEXT_LIKELY_REVERSED_WARNING,)
        return ()

    @classmethod
    def _looks_likely_reversed_pdf_text(cls, text: str) -> bool:
        if cls._has_vertical_letter_run(text):
            return True
        tokens = cls._text_quality_tokens(text)
        if len(tokens) < _PDF_TEXT_MIN_TOKENS_FOR_REVERSAL_WARNING:
            return False
        reversed_hits = sum(
            1 for token in tokens if token in _PDF_TEXT_REVERSED_COMMON_WORDS
        )
        if reversed_hits < _PDF_TEXT_MIN_REVERSED_COMMON_TOKENS:
            return False
        common_hits = sum(1 for token in tokens if token in _PDF_TEXT_COMMON_WORDS)
        return reversed_hits > common_hits

    @staticmethod
    def _text_quality_tokens(text: str) -> list[str]:
        tokens: list[str] = []
        token: list[str] = []
        for char in text.casefold():
            if char.isalpha():
                token.append(char)
                continue
            if token:
                tokens.append("".join(token))
                token = []
        if token:
            tokens.append("".join(token))
        return tokens

    @staticmethod
    def _has_vertical_letter_run(text: str) -> bool:
        run = 0
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if len(line) == 1 and line.isalpha():
                run += 1
                if run >= _PDF_TEXT_MIN_VERTICAL_LETTER_RUN:
                    return True
            elif line:
                run = 0
        return False

    @classmethod
    def _extract_pdf_page(cls, page: Any) -> str:
        # pdfplumber ships no type stubs — treat the page as Any and pin the
        # types we rely on at the boundaries.
        tables: list[Any] = list(page.find_tables())
        if not tables:
            return str(page.extract_text() or "")

        # Extract running text outside the table regions, then append the
        # tables as markdown — otherwise table cells appear twice.
        table_bboxes: list[tuple[float, float, float, float]] = [
            tuple(table.bbox) for table in tables
        ]

        def outside_tables(obj: dict[str, Any]) -> bool:
            center_x = (float(obj["x0"]) + float(obj["x1"])) / 2
            center_y = (float(obj["top"]) + float(obj["bottom"])) / 2
            return not any(
                x0 <= center_x <= x1 and top <= center_y <= bottom
                for (x0, top, x1, bottom) in table_bboxes
            )

        parts: list[str] = []
        text = str(page.filter(outside_tables).extract_text() or "")
        if text.strip():
            parts.append(text)
        for table in tables:
            markdown = cls._table_to_markdown(table.extract())
            if markdown:
                parts.append(markdown)
        return "\n\n".join(parts)

    @classmethod
    def _layout_page_texts(
        cls, pdf: Any, filepath: Path, max_page_objects: int
    ) -> Iterator[str]:
        import pypdfium2  # pyright: ignore[reportMissingTypeStubs]  # no stubs published

        text_layer: Any = None
        try:
            text_layer = pypdfium2.PdfDocument(filepath)
        except Exception as e:
            # The two parsers do not accept exactly the same files. One that
            # only the layout parser reads keeps its layout parsing.
            logger.warning(
                "PDF pages cannot be measured before layout parsing (%s)",
                type(e).__name__,
            )
        dense_pages = 0
        try:
            for index, page in enumerate(pdf.pages):
                page_text = cls._dense_page_text(text_layer, index, max_page_objects)
                if page_text is not None:
                    dense_pages += 1
                    yield page_text
                    continue
                try:
                    try:
                        page_text = cls._extract_pdf_page(page)
                    except PdfExtractionLimitExceeded:
                        raise
                    except Exception as e:
                        logger.warning(
                            "Table-aware extraction failed on page %s (%s), "
                            "falling back to plain text",
                            page.page_number,
                            type(e).__name__,
                        )
                        page_text = str(page.extract_text() or "")
                finally:
                    # pdfplumber keeps every parsed page's objects alive until
                    # the document closes; releasing them per page keeps memory
                    # flat instead of growing by megabytes per page.
                    page.close()
                yield page_text
        finally:
            if text_layer is not None:
                text_layer.close()
            if dense_pages:
                logger.info(
                    "PDF has %s pages with over %s objects; read their text "
                    "layer without table detection",
                    dense_pages,
                    max_page_objects,
                )

    @classmethod
    def _dense_page_text(
        cls, text_layer: Any, index: int, max_page_objects: int
    ) -> str | None:
        """The text layer of a page too dense for layout parsing, else None."""
        if text_layer is None:
            return None
        try:
            page = text_layer[index]
            try:
                if cls._page_object_count(page, max_page_objects) <= max_page_objects:
                    return None
                return cls._text_layer_page_text(page)
            finally:
                page.close()
        except Exception as e:
            logger.warning(
                "PDF page %s cannot be measured before layout parsing (%s)",
                index + 1,
                type(e).__name__,
            )
            return None

    @staticmethod
    def _page_object_count(page: Any, stop_after: int) -> int:
        """Count a page's objects, those inside forms included.

        Counting stops once it passes ``stop_after``, so a dense page costs no
        more to measure than a page just over that number.
        """
        import pypdfium2.raw as raw  # pyright: ignore[reportMissingTypeStubs]  # no stubs published

        pdfium: Any = raw
        total = 0
        # A form is one object to its parent and holds further objects itself.
        containers: list[tuple[Any, Any, Any]] = [
            (page.raw, pdfium.FPDFPage_CountObjects, pdfium.FPDFPage_GetObject)
        ]
        while containers:
            container, count_objects, get_object = containers.pop()
            count = max(int(count_objects(container)), 0)
            total += count
            if total > stop_after:
                break
            for position in range(count):
                item = get_object(container, position)
                if pdfium.FPDFPageObj_GetType(item) == pdfium.FPDF_PAGEOBJ_FORM:
                    containers.append(
                        (
                            item,
                            pdfium.FPDFFormObj_CountObjects,
                            pdfium.FPDFFormObj_GetObject,
                        )
                    )
        return total

    @staticmethod
    def _text_layer_page_text(page: Any) -> str:
        text_page = page.get_textpage()
        try:
            text = str(text_page.get_text_bounded())
        finally:
            text_page.close()
        # PDFium ends lines with CRLF and marks a hyphen that breaks a word
        # across lines as U+0002; write both the way the layout path does.
        return text.replace("\r\n", "\n").replace("\x02", "-\n")

    @classmethod
    def _text_layer_page_texts(cls, filepath: Path) -> Iterator[str]:
        import pypdfium2  # pyright: ignore[reportMissingTypeStubs]  # no stubs published

        document: Any = pypdfium2.PdfDocument(filepath)
        try:
            for index in range(len(document)):
                page = document[index]
                try:
                    text = cls._text_layer_page_text(page)
                finally:
                    page.close()
                yield text
        finally:
            document.close()

    @classmethod
    def extract_from_pdf(
        cls,
        filepath: Path,
        *,
        limits: FileExtractionLimits | None = None,
    ) -> str:
        pdf_limits = (
            None
            if limits is None
            else PdfExtractionLimits(
                max_pages=limits.max_pdf_pages,
                max_extracted_bytes=limits.max_output_bytes,
                timeout_seconds=math.ceil(limits.timeout_seconds),
            )
        )
        layout_limits = limits or get_file_extraction_limits()
        with cls._pdf_errors():
            try:
                return cls._extract_pdf_text(
                    filepath,
                    pdf_limits,
                    layout_max_pages=layout_limits.pdf_layout_max_pages,
                    layout_max_page_objects=layout_limits.pdf_layout_max_page_objects,
                )
            except PdfExtractionLimitExceeded as exc:
                # Background extraction reports every ceiling as one limit error;
                # the deadline itself is owned by the extraction subprocess.
                if exc.limit == "pages":
                    raise PdfPageLimitError(exc.ceiling) from exc
                raise ExtractionLimitError("text output limit") from exc

    @classmethod
    async def extract_from_pdf_async(
        cls,
        filepath: Path,
        *,
        limits: PdfExtractionLimits,
    ) -> str:
        started = time.monotonic()
        semaphore = _PDF_EXTRACTION_SEMAPHORE
        try:
            async with asyncio.timeout(limits.timeout_seconds):
                await semaphore.acquire()
        except TimeoutError as exc:
            raise PdfExtractionLimitExceeded(
                "seconds",
                time.monotonic() - started,
                limits.timeout_seconds,
                reason="extraction_capacity",
            ) from exc
        try:
            elapsed = time.monotonic() - started
            if elapsed >= limits.timeout_seconds:
                raise PdfExtractionLimitExceeded(
                    "seconds",
                    elapsed,
                    limits.timeout_seconds,
                    reason="extraction_capacity",
                )
            with cls._pdf_errors():
                with cls._pdf_process(filepath, limits, started) as (
                    process,
                    result_path,
                ):
                    while process.is_alive():
                        remaining = limits.timeout_seconds - (
                            time.monotonic() - started
                        )
                        if remaining <= 0:
                            break
                        await asyncio.sleep(min(0.05, remaining))
                    return cls._pdf_process_result(
                        process, result_path, started, limits
                    )
        finally:
            semaphore.release()

    @classmethod
    @contextmanager
    def _pdf_process(
        cls,
        filepath: Path,
        limits: PdfExtractionLimits,
        started: float,
    ) -> Generator[tuple[BaseProcess, Path]]:
        # A file avoids a full result pipe blocking child exit before join().
        with TemporaryDirectory(
            prefix="eneo-pdf-", dir=process_scratch.directory()
        ) as directory:
            result_path = Path(directory) / "result.json"
            process = multiprocessing.get_context("spawn").Process(
                target=cls._extract_pdf_in_child,
                args=(
                    filepath,
                    limits,
                    get_file_extraction_limits().pdf_layout_max_pages,
                    get_file_extraction_limits().pdf_layout_max_page_objects,
                    started + limits.timeout_seconds,
                    result_path,
                ),
            )
            try:
                process.start()
                yield process, result_path
            finally:
                if process.is_alive():
                    process.kill()
                if process.pid is not None:
                    process.join()
                process.close()

    @staticmethod
    def _pdf_process_result(
        process: BaseProcess,
        result_path: Path,
        started: float,
        limits: PdfExtractionLimits,
    ) -> str:
        elapsed = time.monotonic() - started
        if (
            process.is_alive()
            or elapsed >= limits.timeout_seconds
            or process.exitcode == -signal.SIGALRM
        ):
            raise PdfExtractionLimitExceeded(
                "seconds", max(elapsed, limits.timeout_seconds), limits.timeout_seconds
            )
        if process.exitcode != 0:
            raise ExtractionError(
                f"PDF extraction process exited with code {process.exitcode}"
            )
        result = _PDF_RESULT.validate_json(result_path.read_bytes())
        if isinstance(result, str):
            return result
        if isinstance(result, _PdfLimitResult):
            raise PdfExtractionLimitExceeded(
                result.limit, result.measured, result.ceiling
            )
        if result.kind == "encrypted":
            raise PDFPasswordIncorrect()
        if result.kind == "corrupt":
            raise PDFSyntaxError()
        logger.error("Unexpected PDF extraction error (%s)", result.error_type)
        raise ExtractionError("PDF extraction failed")

    @staticmethod
    @contextmanager
    def _pdf_errors() -> Generator[None]:
        try:
            yield
        except ExtractionError:
            raise
        except PDFPasswordIncorrect as e:
            logger.warning("Password-protected PDF rejected")
            raise EncryptedFileError() from e
        except PDFSyntaxError:
            logger.warning("PDF read error")
            raise CorruptFileError() from None
        except Exception as e:
            logger.error("Unexpected PDF extraction error (%s)", type(e).__name__)
            raise ExtractionError("PDF extraction failed") from None

    @classmethod
    def _extract_pdf_in_child(
        cls,
        filepath: Path,
        limits: PdfExtractionLimits,
        layout_max_pages: int,
        layout_max_page_objects: int,
        deadline: float,
        result_path: Path,
    ) -> None:
        # The OS deadline survives supervisor death and does not require the
        # parser to release the GIL or execute a Python signal handler.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            signal.raise_signal(signal.SIGALRM)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        result: str | _PdfLimitResult | _PdfErrorResult
        try:
            result = cls._extract_pdf_text(
                filepath,
                limits,
                layout_max_pages=layout_max_pages,
                layout_max_page_objects=layout_max_page_objects,
            )
        except PdfExtractionLimitExceeded as exc:
            result = _PdfLimitResult(
                limit=exc.limit, measured=exc.measured, ceiling=exc.ceiling
            )
        except PDFPasswordIncorrect as exc:
            result = _PdfErrorResult(kind="encrypted", error_type=type(exc).__name__)
        except PDFSyntaxError as exc:
            result = _PdfErrorResult(kind="corrupt", error_type=type(exc).__name__)
        except Exception as exc:
            result = _PdfErrorResult(kind="error", error_type=type(exc).__name__)
        result_path.write_bytes(_PDF_RESULT.dump_json(result))

    @classmethod
    def _extract_pdf_text(
        cls,
        filepath: Path,
        limits: PdfExtractionLimits | None,
        *,
        layout_max_pages: int,
        layout_max_page_objects: int,
    ) -> str:
        with pdfplumber.open(filepath) as pdf:
            page_count = len(pdf.pages)
            if limits is not None and page_count > limits.max_pages:
                raise PdfExtractionLimitExceeded("pages", page_count, limits.max_pages)
            if page_count > layout_max_pages:
                logger.info(
                    f"PDF has {page_count} pages (over "
                    f"{layout_max_pages}); reading its text layer without "
                    "table detection"
                )
                texts = cls._text_layer_page_texts(filepath)
            else:
                texts = cls._layout_page_texts(pdf, filepath, layout_max_page_objects)
            page_texts: list[str] = []
            extracted_bytes = 0
            has_content = False
            for page_number, page_text in enumerate(texts, start=1):
                framed_text = f"[PAGE {page_number}]\n{page_text}"
                if limits is not None:
                    extracted_bytes += len(framed_text.encode("utf-8"))
                    if page_texts:
                        extracted_bytes += 2
                    if extracted_bytes > limits.max_extracted_bytes:
                        raise PdfExtractionLimitExceeded(
                            "extracted_bytes",
                            extracted_bytes,
                            limits.max_extracted_bytes,
                        )
                has_content = has_content or bool(page_text.strip())
                page_texts.append(framed_text)

            extracted_text = "\n\n".join(page_texts)

        if not has_content:
            logger.warning(
                "No text extracted from PDF - file may be image-only or scanned"
            )
            # Bare page markers must not bypass downstream empty-content handling.
            return ""

        return TextSanitizer.sanitize(extracted_text)

    @staticmethod
    def extract_from_docx(filepath: Path) -> str:
        try:
            with docx2python(filepath) as docx_content:
                return docx_content.text
        except zipfile.BadZipFile:
            raise CorruptFileError(
                "Invalid ZIP structure - file may be corrupted or in legacy .doc format",
            ) from None
        except KeyError:
            raise CorruptFileError("Missing required document component") from None
        except Exception as e:
            logger.error("Unexpected DOCX extraction error (%s)", type(e).__name__)
            raise ExtractionError("DOCX extraction failed") from None

    @staticmethod
    def extract_from_xlsx(filepath: Path, filename: str | None = None) -> str:
        import pandas as pd

        display_name = _workbook_display_name(filename or filepath.name)
        try:
            parts = [f"{_WORKBOOK_TITLE}{display_name}"]
            with closing(pd.ExcelFile(filepath, engine="calamine")) as xls:
                for sheet_name in xls.sheet_names:
                    # Read the header as cells. Inferred labels such as "Unnamed: 0"
                    # or the suffix on a repeated blank must not count as text.
                    sheet = pd.read_excel(
                        xls,
                        sheet_name=sheet_name,
                        engine="calamine",
                        header=None,
                        dtype=str,
                        keep_default_na=False,
                        na_values=[""],
                    )
                    first = next(sheet.itertuples(index=False, name=None), ())
                    headers = [
                        str(cell).replace("\n", " ").strip() if pd.notna(cell) else ""
                        for cell in first
                    ]
                    labels = headers
                    # Number ambiguous labels, including data columns that
                    # would look like a header-only record in stored text.
                    if (
                        "" in headers
                        or len(set(headers)) != len(headers)
                        or any(
                            f"{name}:".startswith(_WORKBOOK_HEADERS) for name in headers
                        )
                    ):
                        labels = [
                            f"[{i}] {name}".rstrip()
                            for i, name in enumerate(headers, 1)
                        ]

                    # Keep merged cells readable in each chunk without filling
                    # missing data from the header itself.
                    lines: list[str] = []
                    data = sheet.tail(-1).ffill()
                    for row in data.itertuples(index=False, name=None):
                        pairs = [
                            f"{label}: {value}"
                            for label, value in zip(labels, row, strict=True)
                            if pd.notna(value) and str(value).strip()
                        ]
                        if pairs:
                            lines.append(f"Sheet: {sheet_name} | " + " | ".join(pairs))
                    if lines:
                        parts.append("\n".join(lines))
                    elif any(headers):
                        parts.append(
                            f"Sheet: {sheet_name} | {_WORKBOOK_HEADERS} "
                            + " | ".join(filter(None, headers))
                        )
            return "\n\n".join(parts)
        except ValueError:
            raise CorruptFileError("Cannot parse Excel format") from None
        except Exception as e:
            logger.error("Unexpected Excel extraction error (%s)", type(e).__name__)
            raise ExtractionError("Excel extraction failed") from None

    @staticmethod
    def extract_from_pptx(filepath: Path) -> str:
        try:
            # Extract text from pptx using python-pptx
            # Use list join instead of string concatenation for O(n) vs O(n^2) complexity
            # pptx.Presentation accepts str, not Path — convert explicitly
            presentation = pptx.Presentation(str(filepath))
            parts: list[str] = []
            for slide in presentation.slides:
                slide_parts: list[str] = []
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        # Collect all text from runs in this shape
                        # python-pptx stubs are incomplete; member types are partially unknown
                        shape_text = " ".join(
                            run.text  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]  # pptx stubs are incomplete
                            for para in shape.text_frame.paragraphs  # type: ignore[attr-defined]
                            for run in para.runs  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]  # pptx stubs are incomplete
                            if run.text  # pyright: ignore[reportUnknownMemberType]  # pptx stubs are incomplete
                        )
                        if shape_text.strip():
                            slide_parts.append(shape_text)
                if slide.has_notes_slide:
                    notes_frame = slide.notes_slide.notes_text_frame  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType, reportOptionalMemberAccess]  # pptx stubs are incomplete
                    notes_text = (
                        (notes_frame.text or "").strip()
                        if notes_frame is not None
                        else ""
                    )  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]  # pptx stubs are incomplete
                    if notes_text:
                        slide_parts.append(f"Speaker notes: {notes_text}")
                if slide_parts:
                    parts.append(" ".join(slide_parts))
            return "\n".join(parts)
        except (zipfile.BadZipFile, PackageNotFoundError):
            raise CorruptFileError(
                "Invalid ZIP structure - file may be corrupted or in legacy .ppt format",
            ) from None
        except KeyError:
            raise CorruptFileError("Missing required presentation component") from None
        except Exception as e:
            logger.error("Unexpected PPTX extraction error (%s)", type(e).__name__)
            raise ExtractionError("PPTX extraction failed") from None

    @staticmethod
    def _reject_legacy_format(mimetype: str | None) -> None:
        if mimetype == TextMimeTypes.DOC.value:
            raise UnsupportedFormatError(".doc (Legacy Word) - please save as .docx")
        if mimetype == TextMimeTypes.PPT.value:
            raise UnsupportedFormatError(
                ".ppt (Legacy PowerPoint) - please save as .pptx"
            )

    def extract(
        self,
        filepath: Path,
        mimetype: str | None = None,
        filename: str | None = None,
        *,
        limits: FileExtractionLimits | None = None,
    ) -> str:
        mimetype = mimetype or magic.from_file(filepath, mime=True)  # pyright: ignore[reportUnknownMemberType]  # python-magic stubs are incomplete
        self._reject_legacy_format(mimetype)

        match mimetype:
            case (
                TextMimeTypes.TXT
                | TextMimeTypes.MD
                | TextMimeTypes.TEXT_CSV
                | TextMimeTypes.APP_CSV
                | TextMimeTypes.JSON
                | TextMimeTypes.XML
                | TextMimeTypes.XML_APP
            ):
                extracted_text = self.extract_from_plain_text(filepath)
            case TextMimeTypes.PDF:
                extracted_text = self.extract_from_pdf(filepath, limits=limits)
            case TextMimeTypes.DOCX:
                extracted_text = self.extract_from_docx(filepath)
            case TextMimeTypes.PPTX:
                extracted_text = self.extract_from_pptx(filepath)
            case _ if mimetype in _WORKBOOK_TYPES:
                # The workbook's name heads its text, as context for its chunks.
                extracted_text = self.extract_from_xlsx(
                    filepath, filename or filepath.name
                )
            case _:
                # Unknown mimetype: only treat as text if it is not binary.
                # Guards against binary uploads (e.g. unsupported image formats)
                # being decoded into garbage and written to the TEXT column.
                if self._looks_binary(filepath):
                    raise UnsupportedFormatError(mimetype or "binary")
                extracted_text = self.extract_from_plain_text(filepath)

        return extracted_text.strip()

    async def extract_bounded(
        self,
        filepath: Path,
        mimetype: str | None = None,
        filename: str | None = None,
        *,
        limits: FileExtractionLimits | None = None,
    ) -> str:
        from eneo.files.bounded_extraction import extract_in_process

        # The child reports failures as an exit status, so the conversion
        # hint for legacy formats is raised here, before it is spawned.
        self._reject_legacy_format(mimetype)
        return await extract_in_process(
            filepath, mimetype, filename or filepath.name, limits=limits
        )


def extract_docx_body_text(document_bytes: bytes) -> str:
    """Read body paragraphs, controls and tables using the shared Word reader.

    Page furniture is deliberately excluded for consumers of a document's body.
    Callers enforce archive limits before passing untrusted bytes here.
    """
    from io import BytesIO

    with docx2python(BytesIO(document_bytes)) as content:
        return "\n\n".join(
            paragraph.strip()
            for table in content.body
            for row in table
            for cell in row
            for paragraph in cell
            if paragraph.strip()
        )
