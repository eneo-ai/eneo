"""Model-facing views of the evidence already collected in a consultation."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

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


# A private, optional suffix keeps the visible reply and the stored conversation
# in natural language even for providers without JSON response mode.
NOTES_MARKER = "<source_notes>"
SPECIALIST_INSTRUCTION = (
    "\n\nYou are answering a focused question for another assistant. Give a concise "
    "answer in the user's language with original inline source tags. Preserve the "
    "scope, decision identifiers, effective dates, supersession and important caveats. "
    "When citing text, append one final line for the orchestrator starting with "
    f"{NOTES_MARKER} followed by a JSON array, one object per cited source. "
    'Use {"source_id":"xxxxxxxx","quote":"short distinctive exact phrase supporting '
    'the claim","decision_id":"...","scope":"...","validity":"...",'
    '"supersedes":"...","caveats":"..."}. Copy short exact substrings of that '
    "source only (up to 160 characters per field). Omit absent fields. "
    "Keep the readable answer complete without this line."
)
MAX_CHECKS_PER_REPLY = 3
CHECK_CHARACTERS = 480


class SourceNote(BaseModel):
    """Specialist-provided hints. Only fields found in the cited original survive."""

    model_config = ConfigDict(
        extra="forbid", str_max_length=160, str_strip_whitespace=True
    )

    source_id: str = Field(pattern=r"^[0-9a-f]{8}$")
    quote: str = ""
    decision_id: str = ""
    scope: str = ""
    validity: str = ""
    supersedes: str = ""
    caveats: str = ""


_NOTES = TypeAdapter(list[SourceNote])


def split_report(text: str) -> tuple[str, list[SourceNote]]:
    answer, marker, payload = text.partition(NOTES_MARKER)
    if not marker:
        return text, []
    try:
        notes = _NOTES.validate_json(
            payload.strip().removesuffix("</source_notes>").strip()
        )
    except ValidationError:
        # A truncated or invalid suffix must not corrupt a useful answer.
        notes = []
    return answer.rstrip(), notes


@dataclass(frozen=True)
class CitedPassage:
    source_id: str
    claim: str
    notes: dict[str, str]


def cited_passages(
    answer: str,
    refs: list[McpToolReference],
    notes: list[SourceNote],
    aliases: dict[str, str],
) -> list[CitedPassage]:
    """Bind notes to published IDs, including any re-keyed citations."""
    by_id = {
        aliases[note.source_id]: note for note in notes if note.source_id in aliases
    }
    claims: dict[str, str] = {}
    previous = 0
    claim = ""
    for tag in INLINE_REFERENCE_PATTERN.finditer(answer):
        clause = answer[previous : tag.start()].strip()
        if clause:
            claim = clause[-640:]
        claims.setdefault(tag[1], claim)
        previous = tag.end()
    passages: list[CitedPassage] = []
    for ref in refs:
        key = ref.id.hex[:8]
        if key not in claims or not ref.content or is_display_only_mime(ref.mime_type):
            continue
        fields: dict[str, str] = {}
        if note := by_id.get(key):
            fields = {
                name: value
                for name, value in note.model_dump(exclude={"source_id"}).items()
                if value and value in ref.content
            }
        passages.append(CitedPassage(key, claims[key], fields))
    return passages


def _unique_anchor(text: str, passage: CitedPassage) -> int | None:
    """Locate a source-specific quote, identifier or distinctive claim token.

    Short, repeated words in a large document are not evidence. Normalize digit
    grouping in the reply so a formatted quantity can locate the original.
    """
    for field in ("quote", "decision_id", "supersedes"):
        hint = passage.notes.get(field)
        if hint and len(hint) >= 3 and text.count(hint) == 1:
            return text.index(hint)
    claim = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}\b)", "", passage.claim)
    tokens = set(re.findall(r"\b[\w-]{4,80}\b", claim))
    for token in sorted(
        tokens, key=lambda t: (not any(c.isdigit() for c in t), -len(t), t)
    )[:8]:
        pattern = re.compile(r"(?<!\w)" + re.escape(token) + r"(?!\w)", re.IGNORECASE)
        match = pattern.search(text)
        if match and not pattern.search(text, match.end()):
            return match.start()
    return None


def comparison_excerpt(
    consultation: AssistantConsultation, passage: CitedPassage
) -> dict[str, object]:
    """Return original text and provenance, never a reconstructed model quote."""
    fields: dict[str, object] = {
        "consultation_id": str(consultation.id),
        "source_id": passage.source_id,
    }
    text = next(
        (
            ref.content
            for ref in consultation.references
            if ref.id.hex[:8] == passage.source_id
        ),
        None,
    )
    if not text:
        return {**fields, "outcome": "unavailable"}
    if len(text) <= CHECK_CHARACTERS:
        start = 0
    else:
        match = _unique_anchor(text, passage)
        if match is None:
            return {**fields, "outcome": "no_unique_match"}
        start = max(0, match - CHECK_CHARACTERS // 3)
    return {
        **fields,
        "outcome": "excerpt",
        "offset": start,
        "content": text[start : start + CHECK_CHARACTERS],
    }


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
        if characters < CHECK_CHARACTERS:
            if "verification" in data:
                data["verification"] = [{"outcome": "insufficient_budget"}]
            if data.pop("source_notes", None):
                data["notes_omitted"] = True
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
    notes: list[SourceNote],
) -> tuple[list[McpToolReference], list[CitedPassage]]:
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
    return published, cited_passages(consultation.answer, published, notes, aliases)


def handoff(
    consultation: AssistantConsultation,
    published: list[McpToolReference],
    passages: list[CitedPassage],
    verification: list[dict[str, object]],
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
    if verification:
        fields["verification"] = verification
    notes = [
        {"source_id": passage.source_id, **passage.notes}
        for passage in passages[:MAX_CHECKS_PER_REPLY]
        if passage.notes
    ]
    if notes:
        fields["source_notes"] = notes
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
