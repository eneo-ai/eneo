"""Refuse document-dependent definitions before allocating runs or versions."""

from collections.abc import Iterable
from typing import Protocol

from eneo.document_templates.runtime_client import (
    RuntimeUnavailable,
    configured,
    ensure_document_runtime,
)
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.main.exceptions import BadRequestException


class DocumentStep(Protocol):
    @property
    def output_type(self) -> str: ...
    @property
    def output_mode(self) -> str: ...


def _needs_document_runtime(steps: Iterable[DocumentStep]) -> bool:
    return any(
        step.output_type in {"docx", "pdf"} or step.output_mode == "template_fill"
        for step in steps
    )


def _unavailable() -> BadRequestException:
    return BadRequestException(
        "Configure an available shared document runtime before publishing or running document steps.",
        code=FlowApiErrorCode.DOCUMENT_RUNTIME_REQUIRED.value,
    )


def document_runtime_blocker(
    steps: Iterable[DocumentStep],
) -> BadRequestException | None:
    """Draft feedback is local. Only publishing and running probe the service."""
    if _needs_document_runtime(steps) and not configured():
        return _unavailable()
    return None


async def require_document_runtime(steps: Iterable[DocumentStep]) -> None:
    if not _needs_document_runtime(steps):
        return
    try:
        await ensure_document_runtime()
    except RuntimeUnavailable as exc:
        raise _unavailable() from exc
