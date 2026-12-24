"""History replay in ContextBuilder._build_messages.

Generated images (tool output) are replayed as vision input only from the
latest turn: that is where "change this image" follow-ups need them, while
older turns are already described to the model by the placeholder text in
their replayed tool results. Every replayed tool result additionally names a
fresh reference URL per generated image, so the model can pass any earlier
image back to an image tool. Uploaded images follow the vision gate as before.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from eneo.completion_models.domain.ambient_context import AmbientContext
from eneo.completion_models.infrastructure import context_builder
from eneo.completion_models.infrastructure.context_builder import (
    ContextBuilder,
    Refusal,
    current_user_revisions,
)
from eneo.completion_models.infrastructure.message_payload import build_turn_messages
from eneo.completion_models.infrastructure.static_prompts import (
    LEFT_OUT_NOTE,
    UNANSWERED_NOTE,
)
from eneo.files.file_models import File, FileType
from eneo.files.model_file_references import file_handle
from eneo.questions.question import ToolCallInfo


def _image(name: str) -> File:
    now = datetime.now(timezone.utc)
    return File(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name=name,
        checksum="0",
        size=1,
        mimetype="image/png",
        file_type=FileType.IMAGE,
        blob=b"",
        user_id=uuid4(),
        tenant_id=uuid4(),
    )


def _turn(index: int) -> SimpleNamespace:
    return SimpleNamespace(
        question=f"q{index}",
        answer=f"a{index}",
        files=[_image(f"upload{index}")],
        generated_files=[_image(f"generated{index}")],
        tool_calls=[],
    )


@pytest.fixture(autouse=True)
def _cheap_image_tokens(monkeypatch):
    monkeypatch.setattr(context_builder, "_image_files_tokens", lambda images, _m: 0)


def _names(files: list[File]) -> list[str]:
    return [file.name for file in files]


def test_knowledge_prompt_places_citations_after_sourced_sentences():
    prompt = context_builder._Prompt(version=2)
    prompt.knowledge = '"""source_id: a5477f85\nBrasilianskt kaffe har låg syra."""'

    text = str(prompt)

    assert "after the punctuation ending its complete sourced sentence" in text
    assert "If a list item or table cell has no sentence" in text
    assert "Never put it after a heading, bold label" in text
    assert (
        'Example: **Smakprofil:** Brasilianskt kaffe är fylligt och milt. <inref id="<source_id>"/>'
        in text
    )


def test_generated_images_replay_only_from_latest_turn():
    session = SimpleNamespace(questions=[_turn(1), _turn(2), _turn(3)])

    messages, _ = ContextBuilder()._build_messages(session, max_tokens=10_000)

    assert [m.question for m in messages] == ["q1", "q2", "q3"]
    assert [_names(m.generated_images) for m in messages] == [[], [], ["generated3"]]
    # Uploaded images keep replaying from every turn.
    assert [_names(m.images) for m in messages] == [
        ["upload1"],
        ["upload2"],
        ["upload3"],
    ]


def test_no_images_replay_without_vision():
    session = SimpleNamespace(questions=[_turn(1), _turn(2)])

    messages, _ = ContextBuilder()._build_messages(
        session, max_tokens=10_000, vision=False
    )

    assert all(m.images == [] and m.generated_images == [] for m in messages)


def _image_tool_call(result: str, generated_file_ids) -> ToolCallInfo:
    return ToolCallInfo(
        server_name="image_generation",
        tool_name="generate_image",
        tool_call_id="call-1",
        result=result,
        mcp_tool_name="image_generation__generate_image",
        generated_file_ids=generated_file_ids,
    )


def test_replayed_legacy_arguments_carry_handles_without_credentials():
    file_id = uuid4()
    call = ToolCallInfo(
        server_name="tabular",
        tool_name="query_table",
        tool_call_id="call-1",
        arguments={
            "file": {
                "url": f"http://b/api/v1/files/{file_id}/original/download/?token=old.sig",
                "filename": "a.xlsx",
            }
        },
        result="{}",
        mcp_tool_name="tabular__query_table",
    )
    # Persisted arguments never keep the token.
    assert "token=old.sig" not in str(call.arguments)
    session = SimpleNamespace(
        questions=[
            SimpleNamespace(
                question="q",
                answer="a",
                files=[],
                generated_files=[],
                tool_calls=[call],
            )
        ]
    )
    fresh = f"http://b/api/v1/files/{file_id}/original/download/?token=fresh.sig"

    messages, _ = ContextBuilder()._build_messages(
        session, max_tokens=10_000, file_reference_urls={file_id: fresh}
    )

    assert messages[0].tool_calls[0].arguments == {
        "file": {"url": file_handle(file_id), "filename": "a.xlsx"}
    }


def test_replayed_references_follow_image_and_file_placeholders():
    image, document = uuid4(), uuid4()
    result = (
        "[Image 1 (image/png) was generated and is shown to the user.]\n"
        "[File 1 (report.docx) was created and is offered to the user as a download.]"
    )
    session = SimpleNamespace(
        questions=[
            SimpleNamespace(
                question="q",
                answer="a",
                files=[],
                generated_files=[],
                tool_calls=[_image_tool_call(result, [image, document])],
            )
        ]
    )

    messages, _ = ContextBuilder()._build_messages(
        session,
        max_tokens=10_000,
        file_reference_urls={image: "https://x/i", document: "https://x/d"},
    )

    assert messages[0].tool_calls[0].result == (
        f"{result}\n"
        f"File reference for Image 1: {file_handle(image)}\n"
        f"File reference for File 1: {file_handle(document)}"
    )


def test_replayed_tool_result_carries_a_reference_url_per_generated_image():
    first, second = uuid4(), uuid4()
    result = (
        "[Image 1 (image/png) was generated and is shown to the user.]\n"
        "[Image 2 (image/png) was generated and is shown to the user.]"
    )
    call = _image_tool_call(result, [first, second])
    session = SimpleNamespace(
        questions=[
            SimpleNamespace(
                question="q",
                answer="a",
                files=[],
                generated_files=[],
                tool_calls=[call],
            )
        ]
    )

    messages, _ = ContextBuilder()._build_messages(
        session,
        max_tokens=10_000,
        file_reference_urls={first: "https://x/1", second: "https://x/2"},
    )

    assert messages[0].tool_calls[0].result == (
        f"{result}\n"
        f"File reference for Image 1: {file_handle(first)}\n"
        f"File reference for Image 2: {file_handle(second)}"
    )
    # The persisted row is untouched: URLs are short-lived and replay-time only.
    assert call.result == result


def test_replayed_tool_result_is_unchanged_without_a_minted_url():
    result = "[Image 1 (image/png) was generated and is shown to the user.]"
    session = SimpleNamespace(
        questions=[
            SimpleNamespace(
                question="q",
                answer="a",
                files=[],
                generated_files=[],
                tool_calls=[_image_tool_call(result, [uuid4()])],
            )
        ]
    )

    messages, _ = ContextBuilder()._build_messages(session, max_tokens=10_000)

    assert messages[0].tool_calls[0].result == result


def test_date_line_follows_the_instructions_and_precedes_the_data():
    from eneo.completion_models.infrastructure.context_builder import _Prompt
    from eneo.completion_models.infrastructure.static_prompts import (
        TOOL_DELIVERABLE_INSTRUCTION,
    )

    prompt = _Prompt(has_tools=True, date_line="Current date: Friday 2026-11-27.")
    prompt.prompt = "Du svarar på frågor om bygglov."
    prompt.knowledge = '"""source_id: a5477f85\nBygglov krävs för altan."""'

    text = str(prompt)

    assert (
        text.index("Du svarar på frågor om bygglov.")
        < text.index(TOOL_DELIVERABLE_INSTRUCTION)
        < text.index("Current date: Friday 2026-11-27.")
        < text.index("source_id: a5477f85")
    )


def test_build_context_states_the_date_and_counts_it():
    ambient = AmbientContext.at(
        timezone="Europe/Stockholm",
        instant=datetime(2026, 11, 27, 13, 32, tzinfo=timezone.utc),
    )

    def build(**kwargs):
        return ContextBuilder().build_context(
            input_str="Vilken dag är det?",
            max_tokens=100_000,
            model_name="gpt-4o",
            prompt="Du är en assistent.",
            **kwargs,
        )

    without, stated = build(), build(ambient=ambient)

    assert without.prompt == "Du är en assistent."
    assert stated.prompt == f"Du är en assistent.\n\n{ambient.date_line()}"
    assert stated.input == "Vilken dag är det?"
    assert stated.token_count > without.token_count


def test_date_is_stated_even_when_the_assistant_has_no_prompt():
    ambient = AmbientContext.at(
        timezone="Europe/Stockholm",
        instant=datetime(2026, 11, 27, 13, 32, tzinfo=timezone.utc),
    )

    context = ContextBuilder().build_context(
        input_str="hej", max_tokens=100_000, model_name="gpt-4o", ambient=ambient
    )

    assert context.prompt == ambient.date_line()


_NOW = datetime(2026, 11, 27, 13, 32, tzinfo=timezone.utc)  # 14:32 in Stockholm


def _sent(text: str, at: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        question=text,
        answer=f"svar på {text}",
        files=[],
        generated_files=[],
        tool_calls=[],
        created_at=at,
    )


def _chat(*turns: SimpleNamespace, turn_times: bool = True, **kwargs):
    return ContextBuilder().build_context(
        input_str="och nu?",
        max_tokens=100_000,
        model_name="gpt-4o",
        session=SimpleNamespace(questions=list(turns)),
        ambient=AmbientContext.at(timezone="Europe/Stockholm", instant=_NOW),
        turn_times=turn_times,
        **kwargs,
    )


def _questions(context) -> list[str]:
    return [message.question for message in context.messages]


def test_a_conversation_held_today_states_only_the_time_of_the_new_message():
    from eneo.completion_models.infrastructure.static_prompts import (
        TURN_TIME_INSTRUCTION,
    )

    context = _chat(
        _sent("första", _NOW - timedelta(hours=3)),
        _sent("andra", _NOW - timedelta(minutes=5)),
    )

    assert _questions(context) == ["första", "andra"]
    assert context.input == "och nu?\n\n[Local time: 14:32]"
    assert context.prompt.index(TURN_TIME_INSTRUCTION) < context.prompt.index(
        "Current date: Friday 2026-11-27"
    )


def test_a_resumed_conversation_dates_the_first_turn_of_each_day():
    context = _chat(
        _sent("mötet är i morgon", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        _sent("var då?", datetime(2026, 11, 3, 9, 5, tzinfo=timezone.utc)),
        _sent("något nytt?", datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)),
    )

    assert _questions(context) == [
        "mötet är i morgon\n\n[Sent Tuesday 2026-11-03]",
        "var då?",
        "något nytt?\n\n[Sent Tuesday 2026-11-10]",
    ]
    assert context.input == "och nu?\n\n[Sent Friday 2026-11-27, local time 14:32]"


def test_a_turn_sent_earlier_today_is_dated_when_it_follows_an_older_day():
    context = _chat(
        _sent("gammal", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        _sent("ny", _NOW - timedelta(hours=1)),
    )

    assert _questions(context) == [
        "gammal\n\n[Sent Tuesday 2026-11-03]",
        "ny\n\n[Sent Friday 2026-11-27]",
    ]
    assert context.input == "och nu?\n\n[Local time: 14:32]"


def test_a_turn_is_dated_by_the_local_day_not_the_utc_day():
    # 23:30 UTC on the 2nd is half past midnight on the 3rd in Stockholm.
    context = _chat(_sent("sent", datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)))

    assert _questions(context) == ["sent\n\n[Sent Tuesday 2026-11-03]"]


def test_a_turn_stored_without_a_time_takes_the_day_of_the_turn_before():
    context = _chat(
        _sent("daterad", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        _sent("odaterad", None),
    )

    assert _questions(context) == [
        "daterad\n\n[Sent Tuesday 2026-11-03]",
        "odaterad",
    ]
    assert context.input == "och nu?\n\n[Sent Friday 2026-11-27, local time 14:32]"


def _replayed_under_pressure(turns: list[SimpleNamespace]):
    ambient = AmbientContext.at(timezone="Europe/Stockholm", instant=_NOW)
    session = SimpleNamespace(questions=turns)
    return ContextBuilder()._build_messages(
        session,
        max_tokens=0,
        model_name="gpt-4o",
        ambient=ambient,
        turn_days=context_builder._turn_days(session, ambient),
    )


def test_the_oldest_turn_left_is_dated_when_older_turns_were_dropped_for_space():
    old = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)

    messages, tokens = _replayed_under_pressure(
        [_sent(f"fråga {index}", old) for index in range(6)]
    )

    assert [message.question for message in messages] == [
        "fråga 2\n\n[Sent Tuesday 2026-11-03]",
        "fråga 3",
        "fråga 4",
        "fråga 5",
    ]
    assert tokens == sum(
        context_builder._turn_tokens(
            question=message.question,
            answer=message.answer,
            images=[],
            tool_calls=[],
            model_name="gpt-4o",
        )
        for message in messages
    )


def test_todays_turns_stay_undated_when_an_older_day_was_dropped_for_space():
    old = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)

    messages, _ = _replayed_under_pressure(
        [_sent("gammal 1", old), _sent("gammal 2", old)]
        + [_sent(f"idag {index}", _NOW - timedelta(hours=1)) for index in range(4)]
    )

    assert [message.question for message in messages] == [
        "idag 0",
        "idag 1",
        "idag 2",
        "idag 3",
    ]


def test_the_lines_that_state_when_a_message_was_sent_are_counted():
    turns = [_sent("gammal", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc))]

    assert _chat(*turns).token_count > _chat(*turns, turn_times=False).token_count


def test_material_to_process_carries_no_time_of_its_own():
    from eneo.completion_models.infrastructure.static_prompts import (
        TURN_TIME_INSTRUCTION,
    )

    context = _chat(
        _sent("gammal", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        turn_times=False,
    )

    assert _questions(context) == ["gammal"]
    assert context.input == "och nu?"
    assert TURN_TIME_INSTRUCTION not in context.prompt
    assert "Current date: Friday 2026-11-27" in context.prompt


def _unanswered(question: str, *, sent: datetime = _NOW, **turn) -> SimpleNamespace:
    """A stored question without an answer: the provider refused it or failed,
    or the reader stopped before the first word."""
    fields = {"answer": "", "files": [], "generated_files": [], "tool_calls": []}
    return SimpleNamespace(
        question=question, created_at=sent - timedelta(minutes=1), **{**fields, **turn}
    )


def _ask_after(*turns: SimpleNamespace, max_tokens: int = 10_000, **kwargs):
    """The next, short question in the conversation."""
    return ContextBuilder().build_context(
        input_str="Ta bara första sidan.",
        max_tokens=max_tokens,
        model_name="gpt-4o",
        session=SimpleNamespace(questions=list(turns)),
        **kwargs,
    )


def _sent_to_the_model(context) -> list[dict[str, Any]]:
    """The replayed messages as the provider gets them."""
    return [
        message
        for turn in context.messages
        for message in build_turn_messages(
            question=turn.question,
            answer=turn.answer,
            images=turn.images,
            tool_calls=turn.tool_calls,
        )
    ]


def _text(tokens: int) -> str:
    return " ".join(["ord"] * tokens)


def _text_file(name: str, text: str) -> File:
    return _document(name).model_copy(update={"text": text})


def _tool_call(result: str, **fields) -> ToolCallInfo:
    names = {"server_name": "files", "tool_name": "read_file", "tool_call_id": "call-1"}
    return ToolCallInfo(
        result=result, mcp_tool_name="files__read_file", **{**names, **fields}
    )


def test_a_question_without_an_answer_is_sent_whole_while_the_conversation_fits():
    # Stopped before the first word, or lost to an outage: "answer that, but
    # shorter" has to work.
    pasted = _unanswered(_text(8_000))

    context = _ask_after(_sent("Vad är ett bygglov?", _NOW), pasted)

    assert _questions(context) == ["Vad är ett bygglov?", pasted.question]


def test_a_question_without_an_answer_gives_way_when_the_conversation_does_not_fit():
    # Neither is too long on its own. Together they were, so the second one was
    # refused, and every later question would be.
    document = _sent(_text(4_000), _NOW)

    context = _ask_after(document, _unanswered(_text(3_000)))

    assert context.token_count < 10_000
    answered, refused = context.messages
    assert (answered.question, answered.answer) == (document.question, document.answer)
    assert refused.question == LEFT_OUT_NOTE
    assert refused.answer == UNANSWERED_NOTE


def test_only_the_long_texts_of_a_question_are_left_out():
    context = _ask_after(
        _unanswered(
            "Jämför protokollen.",
            files=[
                _text_file("nämnden.pdf", _text(12_000)),
                _text_file("dagordning.pdf", "1. Mötets öppnande"),
            ],
        )
    )

    question = context.messages[0].question
    assert "Jämför protokollen." in question
    # The model knows which file it has not read.
    assert f"FILE: nämnden.pdf (text/markdown)\n{LEFT_OUT_NOTE}" in question
    assert "1. Mötets öppnande" in question
    assert context.token_count < 1_000


def test_a_file_whose_text_is_left_out_can_still_be_opened_with_a_tool():
    attached = _text_file("nämnden.pdf", _text(12_000))

    context = _ask_after(
        _unanswered("Sammanfatta protokollet.", files=[attached]),
        file_reference_urls={attached.id: "https://eneo.test/nämnden.pdf"},
    )

    assert file_handle(attached.id) in context.messages[0].question
    assert context.token_count < 1_000


def test_the_model_still_knows_what_its_tools_did_for_a_question_it_did_not_answer():
    # Without this it could do the same thing twice, or ask again for what the
    # reader has said no to.
    looked_up = _tool_call(_text(12_000), arguments={"name": "beslut.pdf"})
    written = _tool_call(
        "Ärende 17 är skapat.",
        tool_call_id="call-2",
        arguments={"text": _text(1_000)},
    )
    denied = _tool_call('{"error": "denied"}', tool_call_id="call-3", approved=False)

    context = _ask_after(
        _unanswered("Skapa ärendet.", tool_calls=[looked_up, written, denied])
    )

    assert context.messages[0].question == "Skapa ärendet."
    assert [
        (call.arguments, call.result) for call in context.messages[0].tool_calls
    ] == [
        ({"name": "beslut.pdf"}, LEFT_OUT_NOTE),
        (None, "Ärende 17 är skapat."),
        (None, '{"error": "denied"}'),
    ]
    assert context.token_count < 1_000


def test_a_question_of_nothing_but_pictures_still_says_something(monkeypatch):
    # A message without content is refused, with every question after it.
    monkeypatch.setattr(
        context_builder, "_image_files_tokens", lambda images, _m: 12_000 * len(images)
    )

    context = _ask_after(_unanswered("", files=[_image("karta")]), vision=True)

    assert [message["content"] for message in _sent_to_the_model(context)] == [
        LEFT_OUT_NOTE,
        UNANSWERED_NOTE,
    ]


def test_a_question_of_nothing_but_files_claims_no_words_that_were_left_out():
    context = _ask_after(
        _unanswered("", files=[_text_file("nämnden.pdf", _text(12_000))])
    )

    assert context.messages[0].question.count(LEFT_OUT_NOTE) == 1


def test_a_short_question_without_an_answer_stays_in_the_conversation():
    context = _ask_after(_unanswered("Hur många semesterdagar har jag?"))

    # The model is told the truth: it neither answered nor made an image.
    assert _sent_to_the_model(context) == [
        {"role": "user", "content": "Hur många semesterdagar har jag?"},
        {"role": "assistant", "content": UNANSWERED_NOTE},
    ]


def test_a_short_question_stays_when_the_instructions_leave_no_room_for_history():
    context = _ask_after(
        _unanswered("Hur många semesterdagar har jag?"), prompt=_text(12_000)
    )

    assert _questions(context) == ["Hur många semesterdagar har jag?"]


def test_an_answer_that_was_only_an_image_is_still_told_as_one():
    context = _ask_after(
        _unanswered("Rita en älg.", generated_files=[_image("älg")]), vision=False
    )

    assert _sent_to_the_model(context) == [
        {"role": "user", "content": "Rita en älg."},
        {"role": "assistant", "content": "[image generated]"},
    ]


def test_an_answered_question_is_replayed_whole_however_long_it_is():
    long_question = _sent(_text(12_000), _NOW)

    context = _ask_after(long_question)

    assert context.messages[0].question == long_question.question


def test_the_days_stay_right_when_the_latest_question_is_left_out():
    context = _chat(
        _sent("mötet är i morgon", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        _unanswered(_text(120_000)),
    )

    first, refused = _questions(context)
    assert first == "mötet är i morgon\n\n[Sent Tuesday 2026-11-03]"
    assert refused == f"{LEFT_OUT_NOTE}\n\n[Sent Friday 2026-11-27]"
    assert context.input == "och nu?\n\n[Local time: 14:32]"


def test_a_conversation_the_provider_found_too_long_is_cut_until_it_fits():
    # Seven documents of 1,500 tokens, each with an answer of 1,000.
    turns = [_sent(f"dokument {n} " + _text(1_500), _NOW) for n in range(7)]
    for n, turn in enumerate(turns):
        turn.answer = f"svar {n} " + _text(1_000)

    context = _ask_after(*turns, max_tokens=7_000, refused=Refusal.TOO_LONG)

    assert context.token_count <= 7_000
    # The newest are whole. Of the ones before them the answers are left, and
    # the oldest are gone.
    assert [
        (message.question.split(" ord")[0], message.answer.split(" ord")[0])
        for message in context.messages
    ] == [
        (LEFT_OUT_NOTE, "svar 4"),
        ("dokument 5", "svar 5"),
        ("dokument 6", "svar 6"),
    ]


def test_not_even_the_latest_question_is_kept_if_the_provider_has_no_room_for_it():
    # Its answer alone is more than there is room for.
    turn = _sent("Skriv en rapport.", _NOW)
    turn.answer = _text(3_000)

    context = _ask_after(turn, max_tokens=2_000, refused=Refusal.TOO_LONG)

    assert context.messages == []


def test_what_tools_returned_goes_before_the_answer_that_was_built_on_it():
    turn = _sent("Vad beslutade nämnden?", _NOW)
    turn.tool_calls = [_tool_call(_text(3_000), arguments={"name": "beslut.pdf"})]

    context = _ask_after(turn, max_tokens=2_000, refused=Refusal.TOO_LONG)

    (message,) = context.messages
    assert (message.question, message.answer) == (turn.question, turn.answer)
    assert message.tool_calls[0].arguments == {"name": "beslut.pdf"}
    assert message.tool_calls[0].result == LEFT_OUT_NOTE


def test_nothing_of_a_question_refused_for_what_it_says_is_sent_again():
    # Any part of it can be what the provider refused.
    refused = _unanswered(
        "Får jag förvara vapen i boden?",
        files=[_text_file("bod.pdf", "Vapen."), _image("bod.png")],
        tool_calls=[_tool_call("Vapen.", arguments={"query": "vapen"})],
    )
    answered = _sent("Vad är ett bygglov?", _NOW)

    context = _ask_after(answered, refused, vision=True, refused=Refusal.OTHER)

    first, second = context.messages
    assert (first.question, first.answer) == (answered.question, answered.answer)
    assert "vapen" not in second.model_dump_json().lower()
    # What can be told is that something was asked, about which file.
    assert "bod.pdf" in second.question
    assert second.answer == UNANSWERED_NOTE


@pytest.mark.parametrize("refused", list(Refusal))
def test_a_refused_conversation_is_the_same_when_nothing_can_be_left_out(refused):
    turns = [_sent("Vad är ett bygglov?", _NOW), _sent("Vad kostar det?", _NOW)]

    assert _ask_after(*turns, refused=refused) == _ask_after(*turns)


@pytest.mark.parametrize("has_files", [False, True])
def test_deliverable_defaults_apply_with_tools_even_without_new_attachments(has_files):
    from eneo.completion_models.infrastructure.context_builder import _Prompt
    from eneo.completion_models.infrastructure.static_prompts import (
        TOOL_DELIVERABLE_INSTRUCTION,
    )

    prompt = _Prompt(has_tools=True, has_file_references=has_files)
    assert TOOL_DELIVERABLE_INSTRUCTION in str(prompt)
    assert TOOL_DELIVERABLE_INSTRUCTION not in str(_Prompt(has_tools=False))


def _document(name: str, *, revises: UUID | None = None, seconds: int = 0) -> File:
    at = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return File(
        id=uuid4(),
        created_at=at,
        updated_at=at,
        name=name,
        checksum="0",
        size=1,
        mimetype="text/markdown",
        file_type=FileType.TEXT,
        text="# Plan",
        user_id=uuid4(),
        tenant_id=uuid4(),
        revises_file_id=revises,
    )


def _document_turn(result: str, tool_made: list[UUID], generated_files: list[File]):
    return SimpleNamespace(
        questions=[
            SimpleNamespace(
                question="q",
                answer="a",
                files=[],
                generated_files=generated_files,
                tool_calls=[_image_tool_call(result, tool_made)],
            )
        ]
    )


DOCUMENT_RESULT = (
    "[File 1 (Plan.md) was created and is shown to the user with your answer.]"
)


def test_replayed_result_names_the_readers_current_version_of_a_document():
    original = _document("Plan.md")
    edited = _document("Plan.md", revises=original.id, seconds=1)
    session = _document_turn(DOCUMENT_RESULT, [original.id], [original, edited])

    messages, _ = ContextBuilder()._build_messages(
        session,
        max_tokens=10_000,
        file_reference_urls={original.id: "https://x/o", edited.id: "https://x/e"},
    )

    assert messages[0].tool_calls[0].result == (
        f"{DOCUMENT_RESULT}\n"
        f"File reference for File 1: {file_handle(original.id)}\n"
        "User-edited revision of File 1 (current version): "
        f"{file_handle(edited.id)}"
    )


def test_chained_reader_versions_name_only_the_head():
    original = _document("Plan.md")
    first = _document("Plan.md", revises=original.id, seconds=1)
    second = _document("Plan.md", revises=first.id, seconds=2)

    assert current_user_revisions([original.id], [original, first, second]) == {
        original.id: second.id
    }


def test_a_forked_version_resolves_to_the_later_save():
    original = _document("Plan.md")
    older = _document("Plan.md", revises=original.id, seconds=1)
    newer = _document("Plan.md", revises=original.id, seconds=2)

    assert current_user_revisions([original.id], [original, newer, older]) == {
        original.id: newer.id
    }


def test_a_tool_made_revision_is_not_a_reader_version():
    # The model's own edit_document output is a generated file of its own
    # turn with its own File reference line; it never counts as the reader's.
    original = _document("Plan.md")
    tool_edit = _document("Plan.md", revises=original.id, seconds=1)

    assert (
        current_user_revisions([original.id, tool_edit.id], [original, tool_edit]) == {}
    )


def test_a_reader_version_without_a_minted_url_adds_no_line():
    original = _document("Plan.md")
    edited = _document("Plan.md", revises=original.id, seconds=1)
    session = _document_turn(DOCUMENT_RESULT, [original.id], [original, edited])

    messages, _ = ContextBuilder()._build_messages(
        session,
        max_tokens=10_000,
        file_reference_urls={original.id: "https://x/o"},
    )

    assert messages[0].tool_calls[0].result == (
        f"{DOCUMENT_RESULT}\nFile reference for File 1: {file_handle(original.id)}"
    )


def test_a_revision_cycle_ends_at_the_last_unseen_version():
    a = _document("Plan.md")
    b = _document("Plan.md", revises=a.id, seconds=1)
    # Impossible through the API; the walk must still terminate.
    a.revises_file_id = b.id

    assert current_user_revisions([a.id], [a, b]) == {a.id: b.id}
