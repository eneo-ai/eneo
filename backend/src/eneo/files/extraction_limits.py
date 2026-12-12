from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FileExtractionLimits(BaseSettings):
    """Per-process policy for background document extraction."""

    model_config = SettingsConfigDict(env_prefix="FILE_EXTRACTION_", frozen=True)

    concurrency: int = Field(default=2, gt=0, le=32)
    timeout_seconds: float = Field(default=60, gt=0)
    cpu_seconds: int = Field(default=30, gt=0)
    memory_bytes: int = Field(default=1_073_741_824, ge=67_108_864)
    max_output_bytes: int = Field(default=10_000_000, gt=0)
    max_archive_bytes: int = Field(default=134_217_728, gt=0)
    max_archive_entries: int = Field(default=10_000, gt=0)
    max_pdf_pages: int = Field(default=1_000, gt=0)
    # Table detection and visual-content scanning parse each page's layout in
    # pure Python (tens of milliseconds per page). Longer PDFs take their text
    # from the PDF text layer instead, without table reconstruction. 0 reads
    # every PDF from its text layer.
    pdf_layout_max_pages: int = Field(default=200, ge=0)
    # Layout parsing costs CPU and memory per object on a page, and a drawing
    # holds tens of thousands of them. A page with more objects than this takes
    # its text from the text layer, while the other pages keep their tables.
    pdf_layout_max_page_objects: int = Field(default=5_000, gt=0)


@lru_cache(maxsize=1)
def get_file_extraction_limits() -> FileExtractionLimits:
    return FileExtractionLimits()
