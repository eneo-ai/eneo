"""The inline citation syntax in assistant answer prose, including streamed prose."""

from __future__ import annotations

import re
from collections.abc import Container, Iterable, Iterator
from dataclasses import dataclass
from typing import Generic, TypeVar
from uuid import UUID


def source_alias(source_id: UUID | str) -> str:
    return str(source_id)[:8]


Identity = TypeVar("Identity", str, UUID)


class CitationAliases(Generic[Identity]):
    """An alias always denotes one identity or stays unresolved."""

    def __init__(self) -> None:
        self._owners: dict[str, Identity | None] = {}

    def add(self, source_id: Identity, alias: str | None = None) -> None:
        key = alias or source_alias(source_id)
        if self._owners.setdefault(key, source_id) != source_id:
            self._owners[key] = None

    def get(self, alias: str) -> Identity | None:
        return self._owners.get(alias)

    def __contains__(self, alias: object) -> bool:
        return isinstance(alias, str) and self.get(alias) is not None


def citation_marker(alias: str) -> str:
    return f'<inref id="{alias}"/>'


_OPEN = '<inref id="'
_CLOSE = "</inref>"
_TAG = re.compile(r'<inref id="([0-9A-Fa-f]{8})" ?(/?)>|</inref>')
_MAX_TAG = len(citation_marker("00000000")) + 1  # optional space before '/'
# Read ordinary text in runs. Markdown delimiters and citation starts have
# meaning even when they fall on opposite sides of a provider chunk boundary.
_TOKEN = re.compile(r"`+|~+|\\+|\n|<|[^`~\\\n<]+")


def _partial_tag(text: str) -> bool:
    if _OPEN.startswith(text) or _CLOSE.startswith(text):
        return True
    if not text.startswith(_OPEN):
        return False
    digits, quote, suffix = text[len(_OPEN) :].partition('"')
    if len(digits) > 8 or any(char not in "0123456789abcdefABCDEF" for char in digits):
        return False
    return not quote or (len(digits) == 8 and suffix in ("", " ", "/", " /"))


@dataclass(frozen=True, slots=True)
class CitationAlias:
    value: str


class InlineCitations:
    """Publish a citation at its closing position. Hold only tag fragments and
    open aliases, so a wrapped paragraph can stream without buffering its prose.
    The caller resolves the alias against the sources visible in its own context.
    """

    def __init__(self, aliases: Container[str] | None = None) -> None:
        self._aliases = aliases
        self.cited: list[str] = []  # completed in the most recent chunk
        self._open: list[str] = []
        self._tail: str = ""
        self._code = ""  # backtick span, backtick fence or tilde fence
        self._fenced = False
        self._closing_fence = False
        self._indent: int | None = 0
        self._indented_code = False
        self._can_indent = True
        self._escaped = False
        self._delimiter = ""
        self._width = 0
        self._at_line_start = False

    def _marker(self, alias: str) -> CitationAlias | str:
        if self._aliases is not None and alias not in self._aliases:
            return ""
        self.cited.append(alias)
        return CitationAlias(alias)

    def _end_delimiter(self) -> None:
        char, width = self._delimiter, self._width
        self._delimiter = ""
        if self._code:
            if char != self._code[0]:
                return
            if self._fenced:
                # A fence closes only on its own line. Check the rest as it
                # arrives, including whitespace in later chunks.
                self._closing_fence = self._at_line_start and width >= len(self._code)
            elif width == len(self._code):
                self._code = ""
        elif self._at_line_start and width >= 3:
            self._code = char * width
            self._fenced = True
        elif char == "`" and width:
            self._code = char * width

    def _plain(self, text: str) -> None:
        if self._indent is None:
            return
        spaces = len(text) - len(text.lstrip(" "))
        self._indent += spaces
        self._indented_code = self._can_indent and (
            self._indent >= 4 or text[spaces:].startswith("\t")
        )
        if spaces < len(text):
            self._indent = None

    def feed(self, text: str) -> str:
        return "".join(
            citation_marker(token.value) if isinstance(token, CitationAlias) else token
            for token in self.tokens(text)
        )

    def tokens(self, text: str) -> Iterator[str | CitationAlias]:
        self.cited.clear()
        text = self._tail + text
        self._tail = ""
        output: list[str] = []
        pos = 0
        while pos < len(text):
            token = _TOKEN.match(text, pos)
            assert token is not None
            value = token[0]
            char = value[0]
            if self._delimiter and char != self._delimiter:
                self._end_delimiter()
            if self._closing_fence:
                if char == "\n":
                    self._code = ""
                    self._fenced = False
                    self._closing_fence = False
                elif value.strip(" \t\r"):
                    self._closing_fence = False
            if char in ("`", "~") and not self._indented_code:
                if char == self._delimiter:
                    self._width += len(value)
                else:
                    self._delimiter = char
                    self._width = len(value) - int(self._escaped and not self._code)
                    self._at_line_start = self._indent is not None
            elif char == "<" and not (
                self._code or self._indented_code or self._escaped
            ):
                tag = _TAG.match(text, pos)
                if tag:
                    alias = tag[1]
                    if alias is None:
                        marker = self._marker(self._open.pop()) if self._open else ""
                    elif tag[2]:
                        marker = self._marker(alias.lower())
                    else:
                        self._open.append(alias.lower())
                        marker = ""
                    self._indent = None
                    if isinstance(marker, CitationAlias):
                        if output:
                            yield "".join(output)
                            output.clear()
                        yield marker
                    pos = tag.end()
                    continue
                if len(text) - pos < _MAX_TAG:
                    tail = text[pos:]
                    if _partial_tag(tail):
                        self._tail = tail
                        break
            if char == "\n":
                if self._indent is not None and not self._fenced:
                    # An inline span cannot cross a blank paragraph.
                    self._code = ""
                # Indented code cannot interrupt a paragraph or a list item.
                self._can_indent = self._indent is not None or self._indented_code
                self._indent = 0
                self._indented_code = False
            else:
                self._plain(value)
            self._escaped = (
                (self._escaped ^ (len(value) % 2 == 1)) if char == "\\" else False
            )
            output.append(value)
            pos = token.end()
        if output:
            yield "".join(output)

    def finish(self) -> str:
        tail, self._tail = self._tail, ""
        self._open.clear()
        # A plain '<' can end an answer. A truncated citation cannot cite.
        return "" if tail.startswith(_OPEN) or tail.startswith("</inref") else tail


def normalize_citations(text: str, source_ids: Iterable[UUID]) -> str:
    if "<inref" not in text and "</inref" not in text:
        return text
    aliases = CitationAliases[UUID]()
    for source_id in source_ids:
        aliases.add(source_id)
    citations = InlineCitations(aliases)
    return citations.feed(text) + citations.finish()
