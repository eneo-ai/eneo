import json
import random
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import TypeAdapter

from eneo.assistants.inline_citations import InlineCitations, normalize_citations
from eneo.assistants.reference_tags import InlineReferenceScanner, get_references
from eneo.questions.answer_content import AnswerPart, AnswerSources, AnswerWriter


def _blob(hex_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=UUID(hex_id))


def _tag(blob: SimpleNamespace) -> str:
    return f'<inref id="{str(blob.id)[:8]}"/>'


def test_each_chunk_gets_what_a_full_rescan_of_the_answer_gives() -> None:
    rng = random.Random(7)
    blobs = [_blob(f"{i:08x}-0000-4000-8000-{i:012x}") for i in range(12)]
    # A prefix shared by different source IDs is ambiguous in both readers.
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


_CASES = json.loads(
    (Path(__file__).parents[2] / "fixtures/inline_citations/cases.json").read_text()
)


@pytest.mark.parametrize("case", _CASES["cases"], ids=lambda case: case["name"])
def test_answer_text_and_sources_at_every_chunk_boundary(case):
    source_id = UUID(_CASES["id"])
    blob = _blob(str(source_id))
    raw = case["provider"]
    parts = TypeAdapter(list[AnswerPart]).validate_python(case["parts"])
    registry = AnswerSources()
    registry.knowledge(source_id, _CASES["title"])
    expected = registry.legacy(parts)
    assert normalize_citations(raw, [source_id]) == expected
    assert get_references(raw, [blob], version=2) == (
        [blob] if registry.content(parts).sources else []
    )
    for split in range(len(raw) + 1):
        writer = AnswerWriter()
        writer.sources.knowledge(source_id, _CASES["title"])
        writer.feed(raw[:split])
        writer.feed(raw[split:])
        writer.finish()
        assert writer.snapshot() == parts


def test_wrapped_claim_streams_before_the_citation_is_complete():
    parser = InlineCitations({"abcde123"})
    assert parser.feed(_OPEN + "A long claim") == "A long claim"
    assert parser.cited == []
    assert parser.feed(".</in") == "."
    assert parser.cited == []
    assert parser.feed("ref>") == _MARKER
    assert parser.cited == ["abcde123"]
