"""Model-facing views of the evidence already collected in a consultation."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from eneo.ai_models.completion_models.completion_model import (
    AssistantConsultation,
    McpToolReference,
)
from eneo.assistants.reference_tags import (
    INLINE_REFERENCE_PATTERN,
    is_display_only_mime,
    mint_reference_id,
    validate_inline_references,
)

# Bounds on a single transfer, independent of how many specialists participate.
# The shared model token budget can ask for a smaller page.
ANSWER_PAGE = 8_000
SOURCE_PAGE = 2_400
MAX_SOURCE_DESCRIPTORS = 16


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    consultation_id: UUID
    source_id: str = Field(pattern=r"^(?:[0-9a-f]{8}|answer)$")
    query: str = Field(default="", max_length=160)
    offset: int = Field(default=0, ge=0, strict=True)


@dataclass(frozen=True)
class EvidencePage:
    fields: dict[str, object]
    text: str
    field: Literal["answer", "content"]
    offset: int = 0
    match: int | None = None

    def render(self, characters: int) -> str:
        size = min(characters, ANSWER_PAGE if self.field == "answer" else SOURCE_PAGE)
        start = self.offset
        if self.match is not None:
            start = max(start, self.match - min(320, size // 4))
        end = start + size
        data = self.fields.copy()
        if self.field == "content":
            data["offset"] = start
        if end < len(self.text):
            # Avoid splitting a citation between the answer and its continuation.
            tag = self.text.rfind("<", start, end)
            if (
                tag >= 0
                and (match := INLINE_REFERENCE_PATTERN.match(self.text, tag))
                and match.end() > end
            ):
                end = tag
            data["next_offset"] = end
        data[self.field] = self.text[start:end]
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def publish_sources(
    consultation: AssistantConsultation,
    previous: set[str],
    reserved: set[str],
) -> list[McpToolReference]:
    """Bind the child's local tags to unique source rows in the parent turn.

    An injected blob keeps its own prefix in every specialist's prompt. Two
    specialists can retrieve different excerpts of the same blob. Re-key the
    later row and its shareability evidence together so each link opens the
    right excerpt. An ambiguous tag inside one reply cannot safely be guessed.
    """
    refs = consultation.references
    counts = Counter(ref.id.hex[:8] for ref in refs)
    reserved.update(counts)
    aliases: dict[str, str] = {}
    replacements: dict[UUID, UUID] = {}
    published: list[McpToolReference] = []
    for ref in refs:
        prefix = ref.id.hex[:8]
        if is_display_only_mime(ref.mime_type):
            published.append(ref)
            continue
        if counts[prefix] != 1 or not ref.content:
            continue
        if prefix in previous:
            new_id = mint_reference_id(reserved)
            replacements[ref.id] = new_id
            ref.id = new_id
        aliases[prefix] = ref.id.hex[:8]
        published.append(ref)

    if replacements:
        for step in consultation.tool_calls:
            ids = step.upload_free_reference_ids
            if ids:
                step.upload_free_reference_ids = tuple(
                    replacements.get(i, i) for i in ids
                )
    consultation.answer = validate_inline_references(consultation.answer, aliases)
    return published


def handoff(
    consultation: AssistantConsultation, published: list[McpToolReference]
) -> EvidencePage:
    # Put cited IDs first. The model never needs raw URIs or private MCP metadata.
    cited = set(INLINE_REFERENCE_PATTERN.findall(consultation.answer))
    sources = [
        {"source_id": ref.id.hex[:8], "characters": len(ref.content)}
        for ref in published
        if ref.content and not is_display_only_mime(ref.mime_type)
    ]
    sources.sort(key=lambda item: item["source_id"] not in cited)
    fields: dict[str, object] = {
        "consultation_id": str(consultation.id),
        "outcome": consultation.status,
        "sources": sources[:MAX_SOURCE_DESCRIPTORS],
    }
    if len(sources) > MAX_SOURCE_DESCRIPTORS:
        fields["omitted_sources"] = len(sources) - MAX_SOURCE_DESCRIPTORS
    return EvidencePage(fields, consultation.answer, "answer")


def read_evidence(
    consultation: AssistantConsultation, request: EvidenceRequest
) -> EvidencePage | str:
    if request.source_id == "answer":
        text = consultation.answer
    else:
        matches = [
            ref
            for ref in consultation.references
            if ref.id.hex[:8] == request.source_id
        ]
        if len(matches) != 1 or is_display_only_mime(matches[0].mime_type):
            return json.dumps({"outcome": "unavailable"})
        text = matches[0].content
    if not text or request.offset >= len(text):
        return json.dumps({"outcome": "unavailable"})
    match_offset = None
    if request.query:
        match = re.compile(re.escape(request.query), re.IGNORECASE).search(
            text, request.offset
        )
        if not match:
            return json.dumps({"outcome": "no_match"})
        match_offset = match.start()
    return EvidencePage(
        {
            "consultation_id": str(consultation.id),
            "source_id": request.source_id,
            "outcome": consultation.status,
        },
        text,
        "content",
        request.offset,
        match_offset,
    )
