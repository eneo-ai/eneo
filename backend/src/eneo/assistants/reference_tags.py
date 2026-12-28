from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Generic, TypeVar
from uuid import UUID, uuid4

# A citation that names a source, in every form the chat clients read. The
# sources it finds are the ones stored with the answer, so a form it missed
# would show its source once and lose it when the answer is opened again.
INLINE_REFERENCE_PATTERN = re.compile(r'<inref\s+id="([0-9a-fA-F]{8})"\s*/?>')

# A citation in every form the chat clients read, also of no source.
_CITATION = re.compile(r'<inref\s+id="[^"<>]*"\s*/?>|</inref>')

# A citation that has not got to its ">". No length limit: a tag may hold any
# spacing and id, and a cap would let a long one out whole.
_UNFINISHED_CITATION = re.compile(
    r'<inref(?:\s+(?:id?|id=|id="(?P<id>[^"<>]*)(?:"\s*/?)?)?)?'
)

TBlob = TypeVar("TBlob")


def mint_reference_id(existing_prefixes: set[str]) -> UUID:
    """Reserve a turn-unique inline identifier across all reference pools."""
    for _ in range(9):
        ref_id = uuid4()
        if ref_id.hex[:8] not in existing_prefixes:
            existing_prefixes.add(ref_id.hex[:8])
            return ref_id
    raise RuntimeError("Could not mint a unique source identifier")


def is_display_only_mime(mime_type: str | None) -> bool:
    """Image thumbnails have no source_id and cannot support inline citations."""
    return (mime_type or "").startswith("image/")


def cited_source_ids(text: str) -> list[str]:
    """The sources a text cites, each once, in the order first cited."""
    return list(
        dict.fromkeys(tag.lower() for tag in INLINE_REFERENCE_PATTERN.findall(text))
    )


def validate_inline_references(text: str, aliases: dict[str, str]) -> str:
    """Keep only tags grounded in this specialist's own unambiguous sources,
    written in the one form the model is asked for."""

    def resolve(match: re.Match[str]) -> str:
        tag = INLINE_REFERENCE_PATTERN.fullmatch(match[0])
        if tag and (source_id := aliases.get(tag[1].lower())):
            return f'<inref id="{source_id}"/>'
        return "[source unavailable]"

    # The closing tags go first, so a tag that their removal completes is
    # checked too.
    return _CITATION.sub(resolve, text.replace("</inref>", ""))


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


def _may_become_citation(fragment: str) -> bool:
    return (
        "<inref".startswith(fragment)
        or "</inref".startswith(fragment)
        or _UNFINISHED_CITATION.fullmatch(fragment) is not None
    )


def _settled_length(text: str) -> int:
    """How much of a text that goes on no later chunk can make a citation of."""
    tag = text.rfind("<")
    return tag if tag != -1 and _may_become_citation(text[tag:]) else len(text)


def strip_inline_references(text: str) -> str:
    """The answer without its citations, also one it was cut off inside, which
    still names the source it was citing."""
    # Looked for first. One that the next citation breaks off would seem to end
    # the answer once that is out.
    tag = text.rfind("<")
    cut_off = _UNFINISHED_CITATION.fullmatch(text[tag:]) if tag != -1 else None
    # An id is one word. More than that is text after a quote never closed.
    if cut_off and not re.search(r"\s", cut_off["id"] or ""):
        text = text[:tag].rstrip(" \t")
    return _without_citations(text)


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

    def hold_partial(self, text: str) -> str:
        """Release whole tags so visibility can be checked once per citation."""
        return self._release(self._held + text, strip_spaces=False)

    def strip(self, text: str) -> str:
        return _without_citations(self._release(self._held + text))

    def _release(self, window: str, *, strip_spaces: bool = True) -> str:
        end = _settled_length(window)
        if strip_spaces or end < len(window):
            end = len(window[:end].rstrip(" \t"))
        self._held = window[end:]
        return window[:end]

    def flush(self) -> str:
        """What was held back, once no more text follows it."""
        held, self._held = self._held, ""
        return strip_inline_references(held)


class InlineReferenceReader:
    """``cited_source_ids`` for an answer that arrives in chunks."""

    # One reader lives for each streaming answer: keep its state small.
    __slots__ = ("_unfinished",)

    def __init__(self) -> None:
        self._unfinished = ""

    def read(self, text: str) -> list[str]:
        """The sources cited by the tags that this chunk ends."""
        window = self._unfinished + text
        self._unfinished = window[_settled_length(window) :]
        return cited_source_ids(window)


class InlineReferenceScanner(Generic[TBlob]):
    """The blobs a streaming answer cites, scanning only what each chunk adds.

    Gives what ``get_references`` gives for the whole answer so far: blobs in
    the order first cited, each once, a cited id resolving to the first blob
    whose id starts with it. Each cited id is resolved once, the first time it
    is seen.
    """

    # One scanner lives for each streaming answer: keep its state small.
    __slots__ = ("_blobs", "_cited", "_reader", "_references", "_scanned")

    def __init__(self, info_blobs: Sequence[TBlob]) -> None:
        self._blobs = info_blobs
        self._cited: set[str] = set()
        self._reader = InlineReferenceReader()
        self._references: list[TBlob] = []
        self._scanned = 0

    def references(self, answer: str) -> list[TBlob]:
        for blob_id in self._reader.read(answer[self._scanned :]):
            if blob_id in self._cited:
                continue
            self._cited.add(blob_id)
            blob = next(
                (b for b in self._blobs if str(_blob_id(b))[:8] == blob_id), None
            )
            if blob is not None:
                self._references.append(blob)
        self._scanned = len(answer)
        return list(self._references)
