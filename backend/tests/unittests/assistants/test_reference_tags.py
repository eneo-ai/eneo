import random
from types import SimpleNamespace
from uuid import UUID

import pytest

from eneo.assistants.inline_citations import InlineCitations, normalize_citations
from eneo.assistants.reference_tags import InlineReferenceScanner, get_references


def _blob(hex_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=UUID(hex_id))


def _tag(blob: SimpleNamespace) -> str:
    return f'<inref id="{str(blob.id)[:8]}"/>'


def test_each_chunk_gets_what_a_full_rescan_of_the_answer_gives() -> None:
    rng = random.Random(7)
    blobs = [_blob(f"{i:08x}-0000-4000-8000-{i:012x}") for i in range(12)]
    # Two blobs share an eight-character prefix: the first one listed wins.
    blobs.append(_blob("00000003-ffff-4000-8000-000000000099"))
    for _ in range(300):
        parts = []
        for _ in range(rng.randint(0, 40)):
            choice = rng.random()
            if choice < 0.3:
                parts.append(_tag(rng.choice(blobs)))
            elif choice < 0.35:
                parts.append('<inref id="deadbeef"/>')  # cites nothing retrieved
            elif choice < 0.4:
                parts.append('<inref id="0000000')  # an unfinished tag
            else:
                parts.append("ord " * rng.randint(0, 5))
        text = "".join(parts)
        cuts = (
            sorted(rng.sample(range(1, len(text)), min(len(text) - 1, 30)))
            if text
            else []
        )
        scanner = InlineReferenceScanner(blobs)
        answer = ""
        for start, end in zip([0, *cuts], [*cuts, len(text)]):
            answer += text[start:end]
            expected = get_references(answer, blobs, version=2)
            got = scanner.references(answer)
            assert [id(blob) for blob in got] == [id(blob) for blob in expected]


def test_each_call_returns_a_new_list() -> None:
    blob = _blob("abcdef01-0000-4000-8000-000000000001")
    scanner = InlineReferenceScanner([blob])
    first = scanner.references(_tag(blob))
    second = scanner.references(_tag(blob) + " more")
    assert first == second == [blob]
    assert first is not second


_MARKER = '<inref id="abcde123"/>'
_OPEN = '<inref id="abcde123">'
_SOURCE = UUID("abcde123-0000-4000-8000-000000000001")


@pytest.mark.parametrize(
    ("raw", "expected", "cited"),
    [
        (_OPEN + "**First.**</inref> Next.", "**First.**" + _MARKER + " Next.", True),
        (_OPEN + "</inref>" + _MARKER, _MARKER * 2, True),
        ('<inref id="ABCDE123" />', _MARKER, True),
        (_OPEN + "unfinished claim.", "unfinished claim.", False),
        ("Lost closer.</inref>", "Lost closer.", False),
        ('<inref id="deadbeef">unknown.</inref>', "unknown.", False),
        (
            _OPEN + 'outer <inref id="deadbeef">inner</inref>.</inref>',
            "outer inner." + _MARKER,
            True,
        ),
        ("<inference and 5 < 6", "<inference and 5 < 6", False),
        ("`" + _OPEN + "x</inref>`", "`" + _OPEN + "x</inref>`", False),
        ("~~~xml\n" + _MARKER + "\n~~~\n", "~~~xml\n" + _MARKER + "\n~~~\n", False),
        (
            "````xml\n```\n" + _OPEN + "x</inref>\n````\n" + _MARKER,
            "````xml\n```\n" + _OPEN + "x</inref>\n````\n" + _MARKER,
            True,
        ),
        (
            "~~~xml\n~~~still code\n" + _OPEN + "x</inref>\n~~~  \n" + _MARKER,
            "~~~xml\n~~~still code\n" + _OPEN + "x</inref>\n~~~  \n" + _MARKER,
            True,
        ),
        (
            "An unmatched ` in another paragraph.\n\n" + _OPEN + "x</inref>",
            "An unmatched ` in another paragraph.\n\nx" + _MARKER,
            True,
        ),
        (
            "- Parent\n    - " + _OPEN + "Child.</inref>",
            "- Parent\n    - Child." + _MARKER,
            True,
        ),
        ('plain <inref id="xyz', 'plain <inref id="xyz', False),
        ("    " + _OPEN + "x</inref>", "    " + _OPEN + "x</inref>", False),
        ('one <inref id="abc', "one ", False),
    ],
)
def test_answer_text_and_sources_at_every_chunk_boundary(raw, expected, cited):
    blob = _blob(str(_SOURCE))
    assert normalize_citations(raw, [_SOURCE]) == expected
    assert get_references(raw, [blob], version=2) == ([blob] if cited else [])
    for split in range(len(raw) + 1):
        parser = InlineCitations({"abcde123"})
        first = parser.feed(raw[:split])
        second = parser.feed(raw[split:])
        assert first + second + parser.finish() == expected
    parser = InlineCitations({"abcde123"})
    assert "".join(parser.feed(char) for char in raw) + parser.finish() == expected


def test_wrapped_claim_streams_before_the_citation_is_complete():
    parser = InlineCitations({"abcde123"})
    assert parser.feed(_OPEN + "A long claim") == "A long claim"
    assert parser.cited == []
    assert parser.feed(".</in") == "."
    assert parser.cited == []
    assert parser.feed("ref>") == _MARKER
    assert parser.cited == ["abcde123"]
