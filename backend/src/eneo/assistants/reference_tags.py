from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Generic, TypeVar

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    McpToolReference,
    ResponseType,
)
from eneo.assistants.inline_citations import CitationAliases, InlineCitations
from eneo.questions.answer_content import AnswerWriter
from eneo.questions.question import McpToolReferencePublic

# A citation in every form the chat clients read.
_CITATION = re.compile(r'<inref\s+id="[^"<>]*"\s*/?>|</inref>')

TBlob = TypeVar("TBlob")
TMcpReference = TypeVar("TMcpReference", McpToolReference, McpToolReferencePublic)


def _blob_id(blob: object) -> object:
    return getattr(blob, "id", getattr(blob, "info_blob_id", None))


def _without_citations(text: str) -> str:
    """Citations out, with the spaces before them, so "9–17 <inref/>." reads
    "9–17.". A line break before one stays."""
    kept: list[str] = []
    start = 0
    for citation in _CITATION.finditer(text):
        kept.append(text[start : citation.start()].rstrip(" \t"))
        start = citation.end()
    return "".join(kept) + text[start:]


def _opens_citation(fragment: str) -> bool:
    # No length limit: a tag may hold any spacing and id, and a cap would let
    # a long one out whole.
    return (
        fragment.startswith("<inref")
        and fragment[6:7].isspace()
        and ">" not in fragment
    )


def _may_become_citation(fragment: str) -> bool:
    return (
        "<inref".startswith(fragment)
        or "</inref".startswith(fragment)
        or _opens_citation(fragment)
    )


def strip_inline_references(text: str) -> str:
    """The answer without its citations, also one it was cut off inside, which
    still names the source it was citing."""
    text = _without_citations(text)
    tag = text.rfind("<")
    if tag != -1 and _opens_citation(text[tag:]):
        return text[:tag].rstrip(" \t")
    return text


class InlineReferenceStripper:
    """``strip_inline_references`` for an answer that arrives in chunks.

    An ending that a later chunk could turn into a citation is held back: an
    unfinished tag and the spaces before it. What is released, joined, equals
    ``strip_inline_references`` of the whole answer.
    """

    # One stripper lives for each streaming answer: keep its state small.
    __slots__ = ("_held",)

    def __init__(self) -> None:
        self._held = ""

    def strip(self, text: str) -> str:
        window = _without_citations(self._held + text)
        tag = window.rfind("<")
        end = tag if tag != -1 and _may_become_citation(window[tag:]) else len(window)
        end = len(window[:end].rstrip(" \t"))
        self._held = window[end:]
        return window[:end]

    def flush(self) -> str:
        """What was held back, once no more text follows it."""
        held, self._held = self._held, ""
        return strip_inline_references(held)


class InlineReferenceScanner(Generic[TBlob]):
    """The blobs a streaming answer cites, scanning only what each chunk adds.

    Accepts the cumulative answer from the streaming writer. Only newly
    arrived characters are fed to the same parser used for a complete answer.
    """

    def __init__(
        self, info_blobs: Sequence[TBlob], get_id: Callable[[TBlob], object] = _blob_id
    ) -> None:
        self._aliases = CitationAliases[str]()
        self._by_id: dict[str, TBlob] = {}
        for blob in info_blobs:
            source_id = str(get_id(blob))
            self._aliases.add(source_id)
            self._by_id.setdefault(source_id, blob)
        self._parser = InlineCitations()
        self._references: dict[str, TBlob] = {}
        self._scanned = 0

    def references(self, answer: str) -> list[TBlob]:
        self._parser.feed(answer[self._scanned :])
        self._scanned = len(answer)
        for alias in self._parser.cited:
            source_id = self._aliases.get(alias)
            if source_id is not None:
                self._references[alias] = self._by_id[source_id]
        return list(self._references.values())


def get_references(
    response_string: str,
    info_blobs: Sequence[TBlob],
    version: int = 1,
    get_id_func: Callable[[TBlob], object] | None = None,
) -> list[TBlob]:
    if version == 1:
        return list(info_blobs)
    return InlineReferenceScanner(info_blobs, get_id_func or _blob_id).references(
        response_string
    )


def is_display_only_mime(mime_type: str | None) -> bool:
    """Display-only references never carry a ``source_id`` line, so they can
    never be cited: image thumbnails."""
    return (mime_type or "").startswith("image/")


def filter_mcp_tool_references(
    response_string: str,
    references: Sequence[TMcpReference],
    version: int = 1,
) -> list[TMcpReference]:
    """Keep only the MCP references the answer cites inline, mirroring the
    legacy info-blob path.

    Display-only references (image thumbnails, MCP App views) never receive a
    ``source_id`` line (see ``_build_tool_result_with_references``) so they
    cannot be cited; they are always kept so their rendering survives
    filtering.
    """
    if version == 1:
        return list(references)

    display_only = [ref for ref in references if is_display_only_mime(ref.mime_type)]
    citeable = [ref for ref in references if not is_display_only_mime(ref.mime_type)]
    cited = get_references(
        response_string=response_string,
        info_blobs=citeable,
        version=version,
        get_id_func=lambda ref: ref.id,
    )
    return cited + display_only


async def normalize_answer_chunks(
    chunks: AsyncIterator[Completion],
    writer: AnswerWriter,
    *,
    record_output: Callable[[str], None] | None = None,
) -> AsyncIterator[Completion]:
    """The provider boundary. Later consumers receive both the legacy
    projection and the exact parts which produced it.
    """
    async for chunk in chunks:
        for ref in chunk.mcp_tool_references or ():
            writer.sources.tool(ref)
        if chunk.text and chunk.response_type in (None, ResponseType.TEXT):
            if record_output:
                record_output(chunk.text)
            chunk.answer_parts = writer.feed(chunk.text)
            chunk.text = writer.sources.legacy(chunk.answer_parts)
        if chunk.response_type == ResponseType.ERROR:
            if tail := writer.finish():
                yield Completion(
                    response_type=ResponseType.TEXT,
                    text=writer.sources.legacy(tail),
                    answer_parts=tail,
                )
        yield chunk
    if tail := writer.finish():
        yield Completion(
            response_type=ResponseType.TEXT,
            text=writer.sources.legacy(tail),
            answer_parts=tail,
        )
