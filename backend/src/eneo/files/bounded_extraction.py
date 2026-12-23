import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

import magic

from eneo.files.extraction_limits import (
    FileExtractionLimits,
    get_file_extraction_limits,
)
from eneo.files.extraction_worker import ExtractionExit
from eneo.files.text import (
    CorruptFileError,
    EncryptedFileError,
    ExtractionError,
    ExtractionLimitError,
    PdfPageLimitError,
    TextMimeTypes,
    UnsupportedFormatError,
)

logger = logging.getLogger(__name__)

_process_slots: asyncio.Semaphore | None = None

_RESOURCE_LIMIT_EXITS = (ExtractionExit.LIMIT, -signal.SIGKILL, -signal.SIGXCPU)


async def _kill_and_reap(spawn: asyncio.Task[asyncio.subprocess.Process]) -> None:
    process = await spawn
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    # Drain the bounded pipe backlog after killing. Waiting without draining a
    # full stdout pipe can leave asyncio's process transport waiting forever.
    await process.communicate()


async def _run_extractor(
    filepath: Path,
    mimetype: str | None,
    filename: str,
    limits: FileExtractionLimits,
    deadline: float,
    *,
    index_tabular: bool = False,
) -> tuple[int, bytes]:
    """Run one extraction child to its end and return its exit status and text."""
    # Keep numerical libraries from reserving one thread stack per CPU in
    # each child. The process boundary, rather than thread cancellation,
    # owns the lifetime of parser work and its open input descriptors.
    child_env = os.environ | {
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
    }
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "eneo.files.extraction_worker",
            str(os.getpid()),
            str(limits.cpu_seconds),
            str(limits.memory_bytes),
            limits.model_dump_json(),
            str(filepath.resolve()),
            mimetype or "",
            filename,
            "1" if index_tabular else "0",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=child_env,
        )
    )
    try:
        async with asyncio.timeout_at(deadline):
            # Cancellation during launch must still recover the child
            # handle so cleanup can kill and reap it before releasing its slot.
            process = await asyncio.shield(spawn)
            assert process.stdout is not None
            output = bytearray()
            while block := await process.stdout.read(64 * 1024):
                if len(output) + len(block) > limits.max_output_bytes:
                    raise ExtractionLimitError("text output limit")
                output.extend(block)
            return await process.wait(), bytes(output)
    except TimeoutError as error:
        raise ExtractionLimitError("extraction deadline") from error
    finally:
        # Shield the launch and reap even when the owning crawl or upload
        # is cancelled. No acknowledgement or input-file cleanup precedes this.
        reaped = asyncio.create_task(_kill_and_reap(spawn))
        cancelled = False
        while not reaped.done():
            try:
                await asyncio.shield(reaped)
            except asyncio.CancelledError:
                # A repeated cancellation must not release the concurrency
                # slot while the operating system still owns the child.
                cancelled = True
        reaped.result()
        if cancelled:
            raise asyncio.CancelledError


def _type_from_content(filepath: Path) -> str:
    return magic.from_file(filepath, mime=True)  # pyright: ignore[reportUnknownMemberType]  # python-magic stubs are incomplete


async def _is_pdf(filepath: Path, mimetype: str | None) -> bool:
    if not mimetype:
        # The child names an undeclared type from the file's content; ask the
        # same way. A file that cannot be named keeps its limit error.
        try:
            mimetype = await asyncio.to_thread(_type_from_content, filepath)
        except Exception:
            return False
    return mimetype == TextMimeTypes.PDF.value


async def extract_in_process(
    filepath: Path,
    mimetype: str | None,
    filename: str,
    *,
    limits: FileExtractionLimits | None = None,
    index_tabular: bool = False,
) -> str:
    global _process_slots
    configured = get_file_extraction_limits()
    limits = limits or configured
    if _process_slots is None:
        _process_slots = asyncio.Semaphore(configured.concurrency)

    async with _process_slots:
        # One deadline covers the document, a second reading included.
        deadline = asyncio.get_running_loop().time() + limits.timeout_seconds
        status, output = await _run_extractor(
            filepath, mimetype, filename, limits, deadline, index_tabular=index_tabular
        )
        if (
            status in _RESOURCE_LIMIT_EXITS
            and limits.pdf_layout_max_pages > 0
            and await _is_pdf(filepath, mimetype)
        ):
            # Table detection is what a PDF spends its CPU and memory on. Its
            # text layer costs a fraction of that, so text without tables
            # replaces a rejected document. A second reading that fails too
            # leaves the limit as the answer.
            logger.info(
                "PDF exceeded the document resource limit with table detection; "
                "reading its text layer instead"
            )
            text_layer_status, text_layer_output = await _run_extractor(
                filepath,
                mimetype,
                filename,
                limits.model_copy(update={"pdf_layout_max_pages": 0}),
                deadline,
            )
            if text_layer_status == ExtractionExit.SUCCESS:
                status, output = text_layer_status, text_layer_output

    if status == ExtractionExit.PDF_PAGE_LIMIT:
        raise PdfPageLimitError(limits.max_pdf_pages)
    if status in _RESOURCE_LIMIT_EXITS:
        raise ExtractionLimitError("document resource limit")
    if status == ExtractionExit.ENCRYPTED:
        raise EncryptedFileError()
    if status == ExtractionExit.CORRUPT:
        raise CorruptFileError()
    if status == ExtractionExit.UNSUPPORTED:
        raise UnsupportedFormatError(mimetype or "unknown")
    if status != ExtractionExit.SUCCESS:
        raise ExtractionError("Extraction failed")
    return output.decode("utf-8")
