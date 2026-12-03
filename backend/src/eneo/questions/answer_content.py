"""An assistant answer and the source records its author was given."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Annotated, Final, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from eneo.assistants.inline_citations import (
    CitationAlias,
    CitationAliases,
    InlineCitations,
    citation_marker,
    source_alias,
)

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import McpToolReference
    from eneo.questions.question import McpToolReferencePublic

PartsFormat = Literal["parts-v1"]
PARTS_FORMAT: Final[PartsFormat] = "parts-v1"


class AnswerText(BaseModel):
    type: Literal["text"] = "text"
    text: str


class AnswerCitation(BaseModel):
    type: Literal["citation"] = "citation"
    source_id: UUID


AnswerPart = Annotated[AnswerText | AnswerCitation, Field(discriminator="type")]


class AnswerSource(BaseModel):
    id: UUID
    kind: Literal["knowledge", "mcp"]
    title: str | None = None
    consultation_id: UUID | None = None


class AnswerContent(BaseModel):
    parts: list[AnswerPart]
    sources: list[AnswerSource]


class CitationEvent(BaseModel):
    source_id: UUID
    source: AnswerSource | None = None


def allocate_reference_id(reserved: set[str], preferred: UUID | None = None) -> UUID:
    """Reserve a capture identity before showing its alias to a model."""
    ref_id = preferred or uuid4()
    while source_alias(ref_id) in reserved:
        ref_id = uuid4()
    reserved.add(source_alias(ref_id))
    return ref_id


class AnswerSources:
    """Resolve model aliases locally and project saved full IDs through the
    caller's current source visibility. A prefix shared by different records
    is ambiguous in the legacy representation.
    """

    def __init__(self) -> None:
        self._by_id: dict[UUID, AnswerSource] = {}
        self._by_alias = CitationAliases[UUID]()
        self._legacy_aliases = CitationAliases[UUID]()

    def add(self, source: AnswerSource, *, alias: str | None = None) -> None:
        self._by_id[source.id] = source
        self._legacy_aliases.add(source.id)
        self._by_alias.add(source.id, alias)

    def knowledge(
        self, source_id: UUID, title: str | None, *, alias: str | None = None
    ) -> None:
        self.add(AnswerSource(id=source_id, kind="knowledge", title=title), alias=alias)

    def tool(
        self,
        ref: McpToolReference | McpToolReferencePublic,
        consultation_id: UUID | None = None,
    ) -> None:
        if (ref.mime_type or "").startswith("image/"):
            return
        title = ref.meta.get("title")
        self.add(
            AnswerSource(
                id=ref.id,
                kind="mcp",
                title=title if isinstance(title, str) else None,
                consultation_id=consultation_id,
            )
        )

    def resolve(self, tokens: Iterable[str | CitationAlias]) -> Iterator[AnswerPart]:
        for token in tokens:
            if isinstance(token, CitationAlias):
                if source_id := self._by_alias.get(token.value):
                    yield AnswerCitation(source_id=source_id)
            elif token:
                yield AnswerText(text=token)

    def legacy(self, parts: Iterable[AnswerPart]) -> str:
        fragments: list[str] = []
        for part in parts:
            if isinstance(part, AnswerText):
                fragments.append(part.text)
            else:
                alias = source_alias(part.source_id)
                if self._legacy_aliases.get(alias) == part.source_id:
                    fragments.append(citation_marker(alias))
        return "".join(fragments)

    def content(self, parts: Iterable[AnswerPart]) -> AnswerContent:
        visible: list[AnswerPart] = []
        cited: dict[UUID, AnswerSource] = {}
        text: list[str] = []
        for part in parts:
            if isinstance(part, AnswerText):
                text.append(part.text)
            elif source := self._by_id.get(part.source_id):
                if text:
                    visible.append(AnswerText(text="".join(text)))
                    text.clear()
                cited[source.id] = source
                visible.append(part)
        if text:
            visible.append(AnswerText(text="".join(text)))
        return AnswerContent(parts=visible, sources=list(cited.values()))

    def read(self, answer: str) -> AnswerContent:
        parser = InlineCitations()
        parts = list(self.resolve(parser.tokens(answer)))
        if tail := parser.finish():
            parts.append(AnswerText(text=tail))
        return self.content(parts)

    def occurrence(
        self, citation: AnswerCitation, announced: set[UUID]
    ) -> CitationEvent | None:
        source = self._by_id.get(citation.source_id)
        if source is None:
            return None
        first = source.id not in announced
        announced.add(source.id)
        return CitationEvent(source_id=source.id, source=source if first else None)


class AnswerWriter:
    """Consume provider output once. Keep the emitted occurrences for both
    transport and persistence, including when a turn is cancelled.
    """

    def __init__(self) -> None:
        self.sources = AnswerSources()
        self._parser = InlineCitations()
        self._parts: list[AnswerPart] = []
        self._text: list[str] = []
        self.cited: dict[UUID, None] = {}

    def feed(self, text: str) -> list[AnswerPart]:
        return self._record(self.sources.resolve(self._parser.tokens(text)))

    def finish(self) -> list[AnswerPart]:
        tail = self._parser.finish()
        return self._record([AnswerText(text=tail)]) if tail else []

    def _record(self, parts: Iterable[AnswerPart]) -> list[AnswerPart]:
        delta = list(parts)
        for part in delta:
            if isinstance(part, AnswerText):
                self._text.append(part.text)
            else:
                if self._text:
                    self._parts.append(AnswerText(text="".join(self._text)))
                    self._text.clear()
                self._parts.append(part)
                self.cited[part.source_id] = None
        return delta

    def snapshot(self) -> list[AnswerPart]:
        if self._text:
            return [*self._parts, AnswerText(text="".join(self._text))]
        return list(self._parts)
