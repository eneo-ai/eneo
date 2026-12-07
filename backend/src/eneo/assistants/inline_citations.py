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
_LIST_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)]) ")
_PARTIAL_LIST_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)]?)")
_TAG = re.compile(r'<inref id="([0-9A-Fa-f]{8})" ?(/?)>|</inref>')
_MAX_TAG = len(citation_marker("00000000")) + 1  # optional space before '/'
# Read ordinary text in runs. Markdown delimiters and citation starts have
# meaning even when they fall on opposite sides of a provider chunk boundary.
_TOKEN = re.compile(r"`+|~+|\\+|\n|[<>]|[^`~\\\n<>]+")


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
    """Read tags in Markdown prose. Publish a wrapped occurrence at its close."""

    def __init__(self, aliases: Container[str] | None = None) -> None:
        self._aliases = aliases
        self._open: list[str] = []
        self._tail: str = ""
        self._fence = ""
        self._fence_quotes = 0
        self._fence_indent = 0
        self._list_indents: list[int] = []
        self._list_quotes = 0
        self._line_list_indent = 0
        self._list_prefix: str = ""
        self._closing_fence = False
        self._quotes = 0
        self._after_quote = False
        self._indent: int | None = 0
        self._indented_code = False
        self._can_indent = True
        self._escaped = False
        self._delimiter = ""
        self._width = 0
        self._at_line_start = False
        self._span_width = 0
        self._span: list[str] = []

    def _end_delimiter(self, *, can_open_span: bool = True) -> str:
        char, width = self._delimiter, self._width
        self._delimiter = ""
        if self._fence:
            self._closing_fence = (
                self._at_line_start
                and char == self._fence[0]
                and width >= len(self._fence)
            )
        elif self._span_width:
            if char == "`" and width == self._span_width:
                self._span_width = 0
                literal = "".join(self._span)
                self._span.clear()
                return literal
        elif self._at_line_start and width >= 3:
            self._fence = char * width
            self._fence_quotes = self._quotes
            self._fence_indent = self._line_list_indent
        elif char == "`" and width and can_open_span:
            self._span_width = width
        return ""

    def _continue_list(self) -> None:
        # A blank line can belong to a list item. Resolve the container only
        # at the first content on this line, once its indentation is known.
        if self._indent is None or self._line_list_indent or self._fence:
            return
        if self._list_quotes != self._quotes:
            self._list_indents.clear()
            self._list_quotes = self._quotes
        while self._list_indents and self._list_indents[-1] > self._indent:
            self._list_indents.pop()
        if self._list_indents:
            self._line_list_indent = self._list_indents[-1]
            self._indent -= self._line_list_indent
        self._indented_code = self._can_indent and self._indent >= 4

    def _plain(self, text: str) -> None:
        if self._indent is None:
            return
        if (
            text == ">"
            and self._indent <= 3
            and (not self._fence or self._quotes < self._fence_quotes)
        ):
            self._quotes += 1
            self._indent = 0
            self._after_quote = True
            return
        if self._after_quote:
            # One optional space belongs to the quote marker.
            text = text.removeprefix(" ")
            self._after_quote = False
        text = self._list_prefix + text
        self._list_prefix = ""
        while text:
            content = text.lstrip(" ")
            self._indent += len(text) - len(content)
            if content:
                self._continue_list()
                assert self._indent is not None
            if not self._fence and self._indent <= 3:
                # The marker sets the content column for this item, including
                # a same-line fence and any subsequent paragraphs or blocks.
                if marker := _LIST_MARKER.match(content):
                    self._line_list_indent += self._indent + marker.end()
                    self._list_indents.append(self._line_list_indent)
                    self._indent = 0
                    text = content[marker.end() :]
                    continue
                if _PARTIAL_LIST_MARKER.fullmatch(content):
                    self._list_prefix = content
                    return
            container_indent = self._fence_indent if self._fence else 0
            self._indented_code = self._can_indent and (
                self._indent >= container_indent + 4 or content.startswith("\t")
            )
            if content:
                self._indent = None
            return

    def _unmatched_span(self) -> Iterator[str | CitationAlias]:
        # A backtick without a matching closer is literal punctuation. The
        # prefix preceding the first possible tag has already streamed. Re-read
        # its undecided suffix, where runs of other widths can form code spans.
        suffix = "".join(self._span)
        self._span.clear()
        self._span_width = 0
        if suffix:
            reader = InlineCitations(self._aliases)
            reader._open = self._open
            reader._indent = None
            yield from reader.tokens(suffix, final=True)

    def tokens(
        self, text: str, *, final: bool = False
    ) -> Iterator[str | CitationAlias]:
        text = self._tail + text
        self._tail = ""
        # For a closed input we know immediately which candidate openers
        # have a later matching run. This also keeps EOF replay linear.
        last_run = (
            {len(m[0]): m.start() for m in re.finditer(r"`+", text)}
            if final and "`" in text
            else {}
        )
        output: list[str] = []
        pos = 0
        while pos < len(text):
            token = _TOKEN.match(text, pos)
            assert token is not None
            value = token[0]
            char = value[0]
            if self._delimiter and char != self._delimiter:
                output.append(
                    self._end_delimiter(
                        can_open_span=not final or last_run.get(self._width, -1) >= pos
                    )
                )
            if self._fence and char != ">":
                missing_quote = self._quotes < self._fence_quotes and (
                    char == "\n" or value.strip(" \t\r")
                )
                content = value.removeprefix(" ") if self._after_quote else value
                missing_indent = (
                    self._fence_indent
                    and self._indent is not None
                    and content.strip()
                    and self._indent + len(content) - len(content.lstrip(" "))
                    < self._fence_indent
                )
                if missing_quote or missing_indent:
                    # Fenced code ends with its Markdown container even when
                    # the author omits the closing fence.
                    self._fence = ""
                    self._closing_fence = False
            if self._closing_fence:
                if char == "\n":
                    self._fence = ""
                    self._closing_fence = False
                elif value.strip(" \t\r"):
                    self._closing_fence = False
            if self._span_width and char == "\n" and self._indent is not None:
                if output:
                    yield "".join(output)
                    output.clear()
                yield from self._unmatched_span()
            if char in ("`", "~", "<"):
                self._continue_list()
            if char in ("`", "~") and not self._indented_code:
                if char == self._delimiter:
                    self._width += len(value)
                else:
                    self._delimiter = char
                    self._width = len(value) - int(
                        self._escaped and not (self._span_width or self._fence)
                    )
                    self._at_line_start = (
                        self._indent is not None
                        and not self._list_prefix
                        and self._indent
                        <= 3 + (self._fence_indent if self._fence else 0)
                    )
            elif char == "<" and not (
                self._fence or self._span_width or self._indented_code or self._escaped
            ):
                tag = _TAG.match(text, pos)
                if tag:
                    alias = tag[1]
                    if alias is None:
                        alias = self._open.pop() if self._open else None
                    elif not tag[2]:
                        self._open.append(alias.lower())
                        alias = None
                    if alias and (
                        self._aliases is None or alias.lower() in self._aliases
                    ):
                        if output:
                            yield "".join(output)
                            output.clear()
                        yield CitationAlias(alias.lower())
                    self._indent = None
                    pos = tag.end()
                    continue
                if len(text) - pos < _MAX_TAG and _partial_tag(text[pos:]):
                    self._tail = text[pos:]
                    break
            if self._span_width and (self._span or char in "<`\\\n"):
                self._span.append(value)
            else:
                output.append(value)
            if char == "\n":
                self._can_indent = self._indent is not None or self._indented_code
                self._indent = 0
                self._quotes = 0
                self._line_list_indent = 0
                self._list_prefix = ""
                self._after_quote = False
                self._indented_code = False
            else:
                self._plain(value)
            self._escaped = (
                (self._escaped ^ (len(value) % 2 == 1)) if char == "\\" else False
            )
            pos = token.end()
        if final and self._delimiter:
            output.append(self._end_delimiter(can_open_span=False))
        if output:
            yield "".join(output)
        if final:
            yield from self._unmatched_span()
            tail, self._tail = self._tail, ""
            if tail and not (tail.startswith(_OPEN) or tail.startswith("</inref")):
                yield tail


def normalize_citations(
    text: str, source_ids: Iterable[UUID], *, cited_ids: set[UUID] | None = None
) -> str:
    if "<inref" not in text and "</inref" not in text:
        return text
    aliases = CitationAliases[UUID]()
    visible = set(source_ids)
    for source_id in visible.union(cited_ids or ()):
        aliases.add(source_id)
    eligible = visible if cited_ids is None else visible.intersection(cited_ids)
    citations = InlineCitations(
        {
            source_alias(source_id)
            for source_id in eligible
            if aliases.get(source_alias(source_id)) == source_id
        }
    )
    return "".join(
        citation_marker(token.value) if isinstance(token, CitationAlias) else token
        for token in citations.tokens(text, final=True)
    )
