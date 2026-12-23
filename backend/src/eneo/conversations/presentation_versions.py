"""An Eneo presentation travels with its own immutable masters and content model.

The model is read only from a generated file of the authorised conversation.
A browser may edit text but cannot replace the original, template, layout or media.
"""

from __future__ import annotations

import asyncio
import base64
import io
import zipfile
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from eneo.document_templates.runtime_client import runtime_connection
from eneo.files.generated_documents import (
    GeneratedDocumentRejected,
    parse_package_xml,
)
from eneo.main.config import get_settings


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Field(_Strict):
    slot: int
    text: str | None = None
    bullets: list[str] | None = None
    table: list[list[str]] | None = None
    image: str | None = None
    # What the image shows, for readers who cannot see it.
    alt: str | None = None

    def structure(self) -> tuple[object, ...]:
        return (
            self.slot,
            self.text is not None,
            self.bullets is not None,
            [len(row) for row in self.table] if self.table is not None else None,
            self.image,
            self.alt,
        )


class _Slide(_Strict):
    id: str
    layout: str
    fields: Annotated[list[_Field], Field(min_length=1, max_length=50)]
    notes: str = ""


class Presentation(_Strict):
    schema_version: Literal[1] = Field(alias="schema")
    template_version: str
    layout_names: dict[str, str] | None = None
    slides: Annotated[list[_Slide], Field(min_length=1, max_length=100)]

    def structure(self) -> tuple[object, ...]:
        return (
            self.template_version,
            self.layout_names,
            [(s.id, s.layout, [f.structure() for f in s.fields]) for s in self.slides],
        )


class _Problem(BaseModel):
    """One slot whose content is too long, as the runtime names it."""

    model_config = ConfigDict(extra="ignore", strict=True)

    slide: Annotated[int, Field(ge=1, le=100)]
    # The number of a placeholder, or the slide's speaker notes.
    slot: Annotated[int, Field(ge=0, le=65535)] | Literal["notes"]
    kind: Literal["text_too_long", "table_too_large"]


class _Failure(BaseModel):
    """The runtime's answer when it does not take the changes."""

    message: str = "Invalid changes"
    details: object = None


_PROBLEMS: TypeAdapter[list[_Problem]] = TypeAdapter(
    Annotated[list[_Problem], Field(max_length=50)]
)


def _unavailable() -> GeneratedDocumentRejected:
    return GeneratedDocumentRejected(
        "PowerPoint rendering is unavailable.",
        reason="presentation_rendering_unavailable",
    )


def _refused(body: bytes) -> GeneratedDocumentRejected:
    """The runtime's refusal of the changes, with the slots that do not fit."""
    try:
        failure = _Failure.model_validate_json(body)
    except ValidationError:
        failure = _Failure()
    message = failure.message[:1000]
    try:
        problems = _PROBLEMS.validate_python(failure.details)
    except ValidationError:
        problems = []
    if not problems:
        return GeneratedDocumentRejected(message)
    return GeneratedDocumentRejected(
        message,
        reason="presentation_content_too_long",
        context={"problems": [problem.model_dump() for problem in problems]},
    )


def validate_edit(original: bytes, content: str) -> Presentation | None:
    try:
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            part = archive.getinfo("customXml/eneo.xml")
            if part.file_size > 250000:
                raise ValueError
            root = parse_package_xml(archive.read(part))
            if root.tag != "{urn:eneo:presentation:1}presentation" or not root.text:
                raise ValueError
            before = Presentation.model_validate_json(root.text)
        after = Presentation.model_validate_json(content)
        if before.structure() != after.structure():
            raise ValueError
    except (ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise GeneratedDocumentRejected(
            "Only text, bullets, table cells and notes can be edited."
        ) from exc
    return None if before == after else after


async def render_edit(original: bytes, content: str) -> bytes | None:
    changes = validate_edit(original, content)
    if changes is None:
        return None
    runtime = runtime_connection()
    if not runtime:
        raise _unavailable()
    base, token = runtime
    try:
        async with (
            asyncio.timeout(30),
            httpx.AsyncClient(trust_env=False, timeout=30) as client,
        ):
            async with client.stream(
                "POST",
                f"{base}/presentations/edit",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "source": base64.b64encode(original).decode("ascii"),
                    "changes": changes.model_dump(
                        exclude_none=True, exclude={"schema_version", "layout_names"}
                    ),
                },
            ) as response:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > get_settings().mcp_tool_file_max_bytes:
                        raise GeneratedDocumentRejected("Presentation too large.")
                    data.extend(chunk)
                if response.status_code == 422:
                    raise _refused(bytes(data))
                response.raise_for_status()
                return bytes(data)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise _unavailable() from exc
