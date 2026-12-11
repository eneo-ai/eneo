from uuid import UUID

from eneo.assistants.inline_citations import source_alias
from eneo.questions.answer_content import (
    AnswerCitation,
    AnswerSources,
    AnswerText,
    AnswerWriter,
    allocate_reference_id,
)


def test_a_collision_cannot_rebind_an_existing_link():
    a = UUID("aabbccdd-0000-4000-8000-000000000001")
    b = UUID("aabbccdd-0000-4000-8000-000000000002")
    reserved: set[str] = set()
    assert allocate_reference_id(reserved, a) == a
    alias_b = source_alias(allocate_reference_id(reserved, b))
    writer = AnswerWriter()
    writer.sources.knowledge(a, "A")
    writer.sources.knowledge(b, "B", alias=alias_b)
    for char in f'<inref id="{alias_b}">B</inref><inref id="aabbccdd"/>':
        writer.feed(char)
    writer.finish()
    expected = [
        AnswerText(text="B"),
        AnswerCitation(source_id=b),
        AnswerCitation(source_id=a),
    ]
    assert writer.snapshot() == expected
    assert writer.sources.legacy(expected) == "B"
    assert [s.id for s in writer.sources.content(expected).sources] == [b, a]
    # The unversioned row cannot distinguish these two. A structured row can.
    assert writer.sources.read('<inref id="aabbccdd"/>').parts == [
        AnswerCitation(source_id=a)
    ]
    legacy = AnswerSources()
    legacy.knowledge(a, "A")
    legacy.knowledge(b, "B")
    assert legacy.read('<inref id="aabbccdd"/>').parts == []
    restricted = AnswerSources()
    restricted.knowledge(a, "A")
    assert restricted.content(expected).parts == [
        AnswerText(text="B"),
        AnswerCitation(source_id=a),
    ]
