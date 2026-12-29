from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Generic, TypeVar
from uuid import UUID, uuid4

# A citation that names a source, in every form the chat clients read. The
# sources it finds are the ones stored with the answer, so a form it missed
# would show its source once and lose it when the answer is opened again.
INLINE_REFERENCE_PATTERN = re.compile(r'<inref\s+id="([0-9a-fA-F]{8})"\s*/?>')

# A complete tag can also name an unknown source. Its id cannot cross a line
# break or contain another tag.
_TAG_WITH_ID = r'<inref\s+id="[^"<>\r\n]*'
_CITATION = re.compile(_TAG_WITH_ID + r'"\s*/?>|</inref>')

# A prefix of a reference. A closing quote requires all eight hex digits.
_UNFINISHED_CITATION = re.compile(
    r'<inref(?:\s+(?:id?|id=|id="(?:[0-9a-fA-F]{0,8}|[0-9a-fA-F]{8}"\s*/?))?)?'
)

# A widget cannot retract an unknown id once sent. Hold every id that the
# complete-tag rule would remove, but only until the tag breaks or the stream
# ends. The stricter reference rule above then decides what was cut off.
_PENDING_IDENTIFIER = re.compile(_TAG_WITH_ID + r'(?:"\s*/?)?')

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


def _settled_length(text: str, *, hide_unknown: bool = False) -> int:
    """How much of a text that goes on no later chunk can make a citation of."""
    tag = text.rfind("<")
    if tag == -1:
        return len(text)
    fragment = text[tag:]
    if _may_become_citation(fragment) or (
        hide_unknown and _PENDING_IDENTIFIER.fullmatch(fragment)
    ):
        return tag
    return len(text)


def strip_inline_references(text: str) -> str:
    """The answer without its citations, also one it was cut off inside, which
    still names the source it was citing."""
    # Looked for first. One that the next citation breaks off would seem to end
    # the answer once that is out.
    tag = text.rfind("<")
    if tag != -1 and _UNFINISHED_CITATION.fullmatch(text[tag:]):
        text = text[:tag].rstrip(" \t")
    return _without_citations(text)


class InlineReferenceStripper:
    """``strip_inline_references`` for an answer that arrives in chunks.

    Hold a possible tag and the spaces before it. An open id may still turn
    out to name an unknown source. A line break in it releases the paragraph,
    and flush keeps the text of any id that could not become a reference.
    Joined, the chunks equal ``strip_inline_references`` of the whole answer.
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
        end = _settled_length(window, hide_unknown=True)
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
