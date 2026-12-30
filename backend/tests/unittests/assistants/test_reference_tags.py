import json
import random
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from eneo.assistants.assistant_service import get_references
from eneo.assistants.reference_tags import (
    InlineReferenceScanner,
    validate_inline_references,
)

# The model is asked for the first and may write any of the others. Both apps'
# tests read the same list: a form that one side missed would show its source
# there and not in the other places.
_WAYS_TO_WRITE: list[str] = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "citation_forms.json").read_text()
)


def _blob(hex_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=UUID(hex_id))


def _tag(blob: SimpleNamespace, way: str = _WAYS_TO_WRITE[0]) -> str:
    return way.format(str(blob.id)[:8])


def test_an_id_in_capitals_is_the_same_source() -> None:
    blob = _blob("a5477f85-0000-4000-8000-000000000001")

    assert get_references('<inref id="A5477F85"/>', [blob], version=2) == [blob]


def test_removing_a_closing_tag_does_not_make_an_unchecked_citation() -> None:
    answer = 'Tio veckor <inref id="dead</inref>beef"/>.'

    assert (
        validate_inline_references(answer, {"a5477f85": "a5477f85"})
        == "Tio veckor [source unavailable]."
    )


@pytest.mark.parametrize("way", _WAYS_TO_WRITE)
def test_a_source_is_cited_however_the_model_writes_it(way: str) -> None:
    blob = _blob("a5477f85-0000-4000-8000-000000000001")
    answer = f"Tio veckor {_tag(blob, way)}."

    assert get_references(answer, [blob], version=2) == [blob]
    # A specialist's answer is handed on with every source written in one way.
    assert (
        validate_inline_references(answer, {"a5477f85": "b3291cc0"})
        == 'Tio veckor <inref id="b3291cc0"/>.'
    )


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
                parts.append(_tag(rng.choice(blobs), rng.choice(_WAYS_TO_WRITE)))
            elif choice < 0.35:
                parts.append('<inref id="deadbeef"/>')  # cites nothing retrieved
            elif choice < 0.4:
                # An unfinished tag.
                parts.append(rng.choice(['<inref id="0000000', "<inref ", "<"]))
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
