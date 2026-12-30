"""History replay in ContextBuilder._build_messages.

Generated images (tool output) are replayed as vision input only from the
latest turn: that is where "change this image" follow-ups need them, while
older turns are already described to the model by the placeholder text in
their replayed tool results. Every replayed tool result additionally names a
fresh reference URL per generated image, so the model can pass any earlier
image back to an image tool. Uploaded images follow the vision gate as before.
"""

import json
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
    LEFT_OUT_FILES_NOTE,
    LEFT_OUT_NOTE,
    LEFT_OUT_PICTURES_NOTE,
    UNANSWERED_NOTE,
)
from eneo.files.file_models import File, FileType
from eneo.files.model_file_references import file_handle
from eneo.questions.question import ToolCallInfo
from eneo.tokens.token_utils import count_message_tokens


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


def test_nothing_is_left_out_until_the_provider_has_refused():
    # Eneo's count is an estimate, and the answer can have been stopped before
    # its first word or lost to an outage: "answer that, but shorter" has to
    # work.
    answered = _sent(_text(6_000), _NOW)
    pasted = _unanswered(_text(12_000), files=[_text_file("a.pdf", _text(2_000))])

    context = _ask_after(answered, pasted)

    assert context.token_count > 10_000
    assert context.messages[0].question == answered.question
    assert pasted.question in context.messages[1].question
    assert LEFT_OUT_NOTE not in context.messages[1].question


def test_a_question_without_an_answer_gives_way_to_the_rest_of_the_conversation():
    # Neither is too long on its own. Together they were, so the second one was
    # refused, and every later question would be.
    document = _sent(_text(4_000), _NOW)

    context = _ask_after(document, _unanswered(_text(3_000)), refused=Refusal.TOO_LONG)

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
        ),
        refused=Refusal.TOO_LONG,
    )

    question = context.messages[0].question
    assert "Jämför protokollen." in question
    # The model knows which file it has not read.
    assert f"FILE: nämnden.pdf (text/markdown)\n{LEFT_OUT_NOTE}" in question
    assert "1. Mötets öppnande" in question
    assert context.token_count < 1_000


@pytest.mark.parametrize("tokens", [400, 80])
@pytest.mark.parametrize("answer", ["De är lika.", ""], ids=["answered", "not"])
def test_many_short_files_give_way_when_they_do_not_fit_together(answer, tokens):
    files = [_text_file(f"bilaga-{n}.pdf", _text(tokens)) for n in range(20)]

    context = _ask_after(
        _unanswered("Jämför bilagorna.", files=files, answer=answer),
        max_tokens=1_500,
        refused=Refusal.TOO_LONG,
    )

    question = context.messages[0].question
    assert context.token_count <= 1_500
    # The model still knows what was asked, and about which files.
    assert question.endswith("Jämför bilagorna.")
    assert all(f"FILE: {file.name}" in question for file in files)
    assert question.count(LEFT_OUT_NOTE) > 15


def test_what_tools_returned_gives_way_when_it_does_not_fit_together():
    turn = _sent("Vad beslutade nämnden?", _NOW)
    names = [f"beslut-{n}.pdf" for n in range(10)]
    turn.tool_calls = [
        _tool_call(_text(300), arguments={"name": name}, tool_call_id=name)
        for name in names
    ]

    context = _ask_after(turn, max_tokens=1_500, refused=Refusal.TOO_LONG)

    (message,) = context.messages
    assert context.token_count <= 1_500
    assert (message.question, message.answer) == (turn.question, turn.answer)
    assert [call.arguments["name"] for call in message.tool_calls] == names


def test_what_is_no_longer_than_the_note_for_it_is_not_left_out():
    # The note would only make the request longer, and tell the model less.
    files = [_text_file(f"bilaga-{n}.pdf", _text(400)) for n in range(5)]
    calls = [
        _tool_call(_text(490), arguments={"text": _text(400)}),
        _tool_call("Ärende 17 är skapat.", tool_call_id="call-2", arguments={"id": 17}),
    ]

    context = _ask_after(
        _unanswered("Jämför. " + _text(480), files=files, tool_calls=calls),
        refused=Refusal.TOO_LONG,
    )

    (message,) = context.messages
    assert all(f"FILE: {file.name}" in message.question for file in files)
    assert message.question.count(LEFT_OUT_NOTE) == 5
    first, second = message.tool_calls
    assert (first.arguments, first.result) == (None, calls[0].result)
    assert (second.arguments, second.result) == ({"id": 17}, calls[1].result)


@pytest.mark.parametrize("answer", ["De är skapade.", ""], ids=["answered", "not"])
def test_a_turn_never_gets_longer_when_something_is_left_out_of_it(answer):
    # The provider would refuse it once more, for being longer than before.
    results = ["OK", "Ärende 17 är skapat hos byggnadsnämnden och väntar på svar."]
    turn = _unanswered(
        "Skapa ärendena.",
        answer=answer,
        files=[_text_file("a.txt", "Två altaner.")],
        tool_calls=[
            _tool_call(result, tool_call_id=f"call-{n}", result_status="succeeded")
            for n, result in enumerate(results * 30)
        ],
    )

    sizes = [_ask_after(turn).token_count] + [
        _ask_after(turn, max_tokens=room, refused=Refusal.TOO_LONG).token_count
        for room in (10_000, 3_000, 1_500, 0)
    ]

    assert sizes == sorted(sizes, reverse=True)


def test_the_names_of_pictures_that_are_not_shown_take_no_room():
    # As those of the pages of a document, for a model that takes no pictures.
    document = _text_file("protokoll.pdf", _text(400))
    pages = [_image(f"protokoll-sida-{n}") for n in range(50)]

    with_pages, without = (
        _ask_after(
            _unanswered("Sammanfatta protokollet.", files=files),
            vision=False,
            refused=Refusal.TOO_LONG,
        )
        for files in ([document, *pages], [document])
    )

    assert with_pages == without
    assert document.text in with_pages.messages[0].question


@pytest.mark.parametrize(
    ("answer", "replayed"),
    [("De är lika.", "De är lika."), ("", UNANSWERED_NOTE)],
    ids=["answered", "not"],
)
def test_files_are_only_mentioned_when_there_is_no_room_to_name_them(answer, replayed):
    # The names would take several thousand tokens.
    before = _sent("Vad är ett bygglov?", _NOW)
    files = [_text_file(f"bilaga-{n}.pdf", "Bilaga.") for n in range(200)]
    turn = _unanswered(
        "Jämför bilagorna.\n", files=[*files, _image("karta")], answer=answer
    )

    context = _ask_after(
        before, turn, vision=True, max_tokens=1_000, refused=Refusal.TOO_LONG
    )

    assert _sent_to_the_model(context) == [
        {"role": "user", "content": before.question},
        {"role": "assistant", "content": before.answer},
        {
            "role": "user",
            "content": f"Jämför bilagorna.\n\n{LEFT_OUT_FILES_NOTE}"
            f"\n\n{LEFT_OUT_PICTURES_NOTE}",
        },
        {"role": "assistant", "content": replayed},
    ]


def test_a_workbook_is_not_shown_instead_of_the_rows_that_were_selected_in_it():
    # A table tool looks the rows up. Where they are goes with the long words.
    workbook = _text_file("budget.xlsx", f"Förskola {_text(400)}")
    other = _text_file("direktiv.pdf", _text(480))
    selected = f'> (budget.xlsx, file {workbook.id}; sheet "Blad1", source rows [4])'

    context = _ask_after(
        _unanswered(f"{selected}\n\n{_text(1_000)}", files=[workbook, other]),
        file_reference_urls={workbook.id: "https://eneo.test/budget.xlsx"},
        refused=Refusal.TOO_LONG,
    )

    question = context.messages[0].question
    assert question.endswith(LEFT_OUT_NOTE)
    assert "Förskola" not in question
    assert file_handle(workbook.id) in question
    # Nor does it take room from what is shown.
    assert other.text in question


def test_a_file_whose_text_is_left_out_can_still_be_opened_with_a_tool():
    attached = _text_file("nämnden.pdf", _text(12_000))

    context = _ask_after(
        _unanswered("Sammanfatta protokollet.", files=[attached]),
        file_reference_urls={attached.id: "https://eneo.test/nämnden.pdf"},
        refused=Refusal.TOO_LONG,
    )

    assert file_handle(attached.id) in context.messages[0].question
    assert context.token_count < 1_000


def test_the_model_still_knows_what_its_tools_did_for_a_question_it_did_not_answer():
    looked_up = _tool_call(
        _text(12_000),
        arguments={"name": "beslut.pdf"},
        result_status="succeeded",
    )
    written = _tool_call(
        "Ärende 17 är skapat.",
        tool_call_id="call-2",
        arguments={"text": _text(1_000)},
    )

    context = _ask_after(
        _unanswered("Skapa ärendet.", tool_calls=[looked_up, written]),
        refused=Refusal.TOO_LONG,
    )

    assert context.messages[0].question == "Skapa ärendet."
    first, second = context.messages[0].tool_calls
    assert first.arguments == {"name": "beslut.pdf"}
    assert json.loads(first.result) == {"status": "succeeded", "result": LEFT_OUT_NOTE}
    assert (second.arguments, second.result) == (None, "Ärende 17 är skapat.")
    assert context.token_count < 1_000


@pytest.mark.parametrize(
    ("call", "told"),
    [
        ({"result_status": "failed"}, "failed"),
        ({"result_status": "denied", "approved": False}, "denied"),
        # Stored before the status was.
        ({"approved": False}, "denied"),
    ],
)
@pytest.mark.parametrize("refused", list(Refusal))
def test_how_a_call_went_is_told_when_what_it_returned_is_left_out(refused, call, told):
    # Without this the model could take the call for done, do the same thing
    # twice, or ask again for what the reader has said no to.
    returned = json.dumps({"denied": True, "user_reason": _text(1_000)})
    turn = _unanswered("Skapa ärendet.", tool_calls=[_tool_call(returned, **call)])

    context = _ask_after(turn, refused=refused)

    (replayed,) = context.messages[0].tool_calls
    assert json.loads(replayed.result) == {"status": told, "result": LEFT_OUT_NOTE}


def test_a_call_that_never_got_a_result_is_still_not_replayed():
    waiting = _tool_call("").model_copy(update={"result": None})

    context = _ask_after(
        _unanswered("Skapa ärendet.", tool_calls=[waiting]), refused=Refusal.OTHER
    )

    assert context.messages[0].tool_calls == []


def test_a_document_a_tool_made_keeps_its_label_when_the_rest_is_left_out():
    made = _document("beslut.docx")
    call = _tool_call(
        "[File 1 (beslut.docx) saved]\n" + _text(1_000),
        generated_file_ids=[made.id],
        result_status="succeeded",
    )

    context = _ask_after(
        _unanswered("Skriv beslutet.", generated_files=[made], tool_calls=[call]),
        file_reference_urls={made.id: "https://eneo.test/beslut.docx"},
        refused=Refusal.OTHER,
    )

    outcome, reference = context.messages[0].tool_calls[0].result.split("\n")
    assert json.loads(outcome) == {"status": "succeeded", "result": LEFT_OUT_NOTE}
    assert reference == f"File reference for File 1: {file_handle(made.id)}"


@pytest.mark.parametrize(
    ("vision", "note"), [(True, LEFT_OUT_PICTURES_NOTE), (False, LEFT_OUT_NOTE)]
)
def test_a_question_of_nothing_but_pictures_still_says_something(
    monkeypatch, vision: bool, note: str
):
    # A message without content is refused, with every question after it.
    monkeypatch.setattr(
        context_builder, "_image_files_tokens", lambda images, _m: 12_000 * len(images)
    )

    context = _ask_after(
        _unanswered("", files=[_image("karta")]),
        vision=vision,
        refused=Refusal.TOO_LONG,
    )

    assert [message["content"] for message in _sent_to_the_model(context)] == [
        note,
        UNANSWERED_NOTE,
    ]


@pytest.mark.parametrize("answer", ["Det är en lönn.", ""], ids=["answered", "not"])
def test_the_model_is_told_when_the_pictures_of_a_question_are_left_out(
    monkeypatch, answer: str
):
    # Without this it could take the next question for one about nothing, or
    # describe a picture it has not seen.
    monkeypatch.setattr(
        context_builder, "_image_files_tokens", lambda images, _m: 12_000 * len(images)
    )
    turn = _unanswered(
        "Vad är det här för träd?", files=[_image("träd")], answer=answer
    )

    context = _ask_after(turn, vision=True, refused=Refusal.TOO_LONG)

    (message,) = context.messages
    assert message.images == []
    assert message.question == f"Vad är det här för träd?\n\n{LEFT_OUT_PICTURES_NOTE}"


def test_nothing_is_said_of_pictures_that_the_model_was_not_shown_before_either():
    # It would only make the request longer, and get it sent again for nothing.
    turn = _unanswered("Vad är det här för träd?", files=[_image("träd")])

    after_refusal = _ask_after(turn, vision=False, refused=Refusal.TOO_LONG)

    assert after_refusal == _ask_after(turn, vision=False)


def test_a_question_of_nothing_but_files_claims_no_words_that_were_left_out():
    context = _ask_after(
        _unanswered("", files=[_text_file("nämnden.pdf", _text(12_000))]),
        refused=Refusal.TOO_LONG,
    )

    assert context.messages[0].question.count(LEFT_OUT_NOTE) == 1


@pytest.mark.parametrize("refused", [Refusal.NONE, Refusal.TOO_LONG])
def test_a_short_question_without_an_answer_stays_in_the_conversation(refused):
    context = _ask_after(
        _unanswered("Hur många semesterdagar har jag?"), refused=refused
    )

    # The model is told the truth: it neither answered nor made an image.
    assert _sent_to_the_model(context) == [
        {"role": "user", "content": "Hur många semesterdagar har jag?"},
        {"role": "assistant", "content": UNANSWERED_NOTE},
    ]


def test_an_answer_that_was_only_an_image_is_still_told_as_one():
    context = _ask_after(
        _unanswered("Rita en älg.", generated_files=[_image("älg")]), vision=False
    )

    assert _sent_to_the_model(context) == [
        {"role": "user", "content": "Rita en älg."},
        {"role": "assistant", "content": "[image generated]"},
    ]


def test_the_days_stay_right_when_the_latest_question_is_left_out():
    context = _chat(
        _sent("mötet är i morgon", datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)),
        _unanswered(_text(120_000)),
        refused=Refusal.TOO_LONG,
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


def test_the_latest_question_and_its_answer_are_there_whatever_there_is_room_for():
    # The new question can be about them: "shorter, please" means nothing alone.
    older = _sent("Vad är ett bygglov?", _NOW)
    latest = _sent("Skriv en rapport om det här. " + _text(1_000), _NOW)
    latest.answer = _text(3_000)

    context = _ask_after(older, latest, max_tokens=2_000, refused=Refusal.TOO_LONG)

    (message,) = context.messages
    assert (message.question, message.answer) == (LEFT_OUT_NOTE, latest.answer)


def test_what_tools_returned_goes_before_the_answer_that_was_built_on_it():
    turn = _sent("Vad beslutade nämnden?", _NOW)
    turn.tool_calls = [_tool_call(_text(3_000), arguments={"name": "beslut.pdf"})]

    context = _ask_after(turn, max_tokens=2_000, refused=Refusal.TOO_LONG)

    (message,) = context.messages
    assert (message.question, message.answer) == (turn.question, turn.answer)
    assert message.tool_calls[0].arguments == {"name": "beslut.pdf"}
    # Stored before the status was, so nothing is said of how it went.
    assert message.tool_calls[0].result == LEFT_OUT_NOTE


def test_nothing_of_a_question_refused_for_what_it_says_is_sent_again():
    # Any part of it can be what the provider refused.
    files = [_text_file("vapen.pdf", "Vapen."), _image("vapen.png")]
    refused = _unanswered(
        "Får jag förvara vapen i boden?",
        files=files,
        tool_calls=[_tool_call("Vapen.", arguments={"query": "vapen"})],
    )
    answered = _sent("Vad är ett bygglov?", _NOW)

    context = _ask_after(
        answered,
        refused,
        vision=True,
        file_reference_urls={file.id: "https://eneo.test/fil" for file in files},
        refused=Refusal.OTHER,
    )

    first, second = context.messages
    assert (first.question, first.answer) == (answered.question, answered.answer)
    assert "vapen" not in second.model_dump_json().lower()
    # What can be told is that something was asked, with files that a tool can
    # still open.
    assert second.question.endswith(f"{LEFT_OUT_NOTE}\n\n{LEFT_OUT_PICTURES_NOTE}")
    assert second.answer == UNANSWERED_NOTE
    assert all(file_handle(file.id) in second.question for file in files)


@pytest.mark.parametrize("refused", [Refusal.OTHER, Refusal.OTHER | Refusal.TOO_LONG])
def test_nothing_of_it_is_sent_again_when_its_tokens_cannot_be_counted(
    monkeypatch, refused
):
    # Three letters are then taken for no tokens at all.
    monkeypatch.setattr(
        context_builder, "count_tokens", lambda text, _model: len(text) // 4
    )
    turn = _unanswered(
        "kpt",
        files=[_text_file("kpt", "kpt")],
        tool_calls=[_tool_call("kpt", arguments={"q": "kpt"})],
    )

    assert "kpt" not in _ask_after(turn, refused=refused).model_dump_json()


def test_what_tools_returned_is_left_out_after_a_refusal_for_what_was_said():
    # The model had begun its answer when the provider refused what a tool
    # returned. Nothing tells that turn from one that was answered to its end.
    picture = _image("karta")
    turn = _sent("Vad beslutade nämnden?", _NOW)
    turn.files = [_text_file("kallelse.pdf", "Kallelse till möte.")]
    turn.generated_files = [picture]
    turn.tool_calls = [
        _tool_call(
            "Vapen.", arguments={"name": "beslut.pdf"}, result_status="succeeded"
        )
    ]

    context = _ask_after(turn, vision=True, refused=Refusal.OTHER)

    (message,) = context.messages
    assert "Kallelse till möte." in message.question
    assert message.question.endswith(turn.question)
    assert message.answer == turn.answer
    (call,) = message.tool_calls
    assert call.arguments == {"name": "beslut.pdf"}
    assert json.loads(call.result) == {"status": "succeeded", "result": LEFT_OUT_NOTE}
    assert message.generated_images == []


def test_what_was_refused_for_what_it_says_stays_out_when_the_rest_is_cut():
    # First refused for that, and then for its length as well.
    refused = _unanswered("Får jag förvara vapen i boden?")
    answered = _sent(_text(1_500), _NOW)
    answered.answer = "Ett tillstånd."
    answered.tool_calls = [_tool_call("Vapen.", result_status="succeeded")]

    context = _ask_after(
        answered,
        refused,
        max_tokens=1_000,
        refused=Refusal.TOO_LONG | Refusal.OTHER,
    )

    first, second = context.messages
    assert (first.question, first.answer) == (LEFT_OUT_NOTE, answered.answer)
    assert second.question == LEFT_OUT_NOTE
    assert "vapen" not in context.model_dump_json().lower()


def _found(chunks: int) -> list[SimpleNamespace]:
    """What was found for the question, the best match first."""
    return [
        SimpleNamespace(
            text=f"stycke {n} " + _text(200),
            chunk_no=n,
            info_blob_id=uuid4(),
            info_blob_title="Dokument",
            info_blob_source_metadata=[],
        )
        for n in range(chunks)
    ]


def test_what_is_left_after_the_question_is_shared_with_what_was_found_for_it():
    # The question and the instructions take most of the smaller budget. Neither
    # the conversation nor the knowledge has to give way for the other.
    turns = [_sent(f"fråga {n} " + _text(200), _NOW) for n in range(10)]
    sources = _found(10)
    prompt = _text(5_000)
    # Leave room for three exchanges and several more sources independently
    # of the length of the citation instructions.
    required = _ask_after(
        prompt=prompt, info_blob_chunks=sources[:1], version=2
    ).token_count
    budget = required + 2_600

    context = _ask_after(
        *turns,
        prompt=prompt,
        info_blob_chunks=sources,
        version=2,
        max_tokens=budget,
        refused=Refusal.TOO_LONG,
    )

    assert context.token_count <= budget
    assert len(context.messages) >= 3
    assert context.prompt.count("stycke ") >= 5
    assert "stycke 0 " in context.prompt
    assert context.messages[-1].question == turns[-1].question


@pytest.mark.parametrize(
    "refused", [Refusal.NONE, *Refusal, Refusal.OTHER | Refusal.TOO_LONG]
)
def test_the_best_source_is_sent_even_if_there_is_no_room_for_it(refused):
    # Without any, the model would answer from what it happens to know.
    context = _ask_after(
        prompt=_text(5_000),
        info_blob_chunks=_found(3),
        version=2,
        max_tokens=5_000,
        refused=refused,
    )

    assert "stycke 0 " in context.prompt
    assert "stycke 1 " not in context.prompt
    assert context.token_count == context.required_token_count


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("refused", [Refusal.NONE, Refusal.TOO_LONG])
def test_required_tokens_include_the_instructions_sent_with_the_best_source(
    version, refused
):
    sources = _found(3)
    best = _ask_after(info_blob_chunks=sources[:1], version=version, refused=refused)
    more = _ask_after(info_blob_chunks=sources, version=version, refused=refused)
    question = count_message_tokens([{"role": "user", "content": best.input}], "gpt-4o")
    for context in (best, more):
        instructions = count_message_tokens(
            [{"role": "system", "content": context.prompt}], "gpt-4o"
        )
        assert context.token_count == question + instructions
    assert more.required_token_count == best.required_token_count == best.token_count


def test_a_note_does_not_take_the_place_of_the_only_source():
    # The note is longer than the word that was refused for what it says.
    turn = _unanswered("Vapen?")
    request = {"info_blob_chunks": _found(1), "version": 2}
    room = _ask_after(turn, **request).token_count

    first = _ask_after(turn, **request, max_tokens=room)
    again = _ask_after(turn, **request, max_tokens=room, refused=Refusal.OTHER)

    assert "stycke 0 " in first.prompt
    assert "stycke 0 " in again.prompt
    assert again.token_count > room
    assert "vapen" not in again.model_dump_json().lower()


@pytest.mark.parametrize("refused", [Refusal.NONE, *Refusal])
@pytest.mark.parametrize("version", [1, 2, 3])
def test_a_question_without_sources_is_sent_whatever_the_version(version, refused):
    # The version tells how sources are written, and there are none here. The
    # chat API passes on its version 3, which names a framing of the stream.
    turn = _sent("Vad är ett bygglov?", _NOW)

    context = _ask_after(turn, version=version, refused=refused)

    assert context == _ask_after(turn, refused=refused)
    assert 0 < context.required_token_count < context.token_count


@pytest.mark.parametrize("refused", list(Refusal))
def test_a_refused_conversation_is_the_same_when_nothing_can_be_left_out(refused):
    turns = [_sent("Vad är ett bygglov?", _NOW), _sent("Vad kostar det?", _NOW)]

    assert _ask_after(*turns, refused=refused) == _ask_after(*turns)


def test_older_questions_do_not_take_the_place_of_what_was_refused():
    # Next to the knowledge there is no room for the whole conversation. With
    # more of it than before, the same request would only be refused again.
    turns = [_sent(f"fråga {n} " + _text(200), _NOW) for n in range(10)]
    request = {
        "prompt": _text(5_000),
        "info_blob_chunks": _found(10),
        "version": 2,
        "max_tokens": 13_000,
    }

    refused = _ask_after(*turns, **request, refused=Refusal.OTHER)

    assert refused == _ask_after(*turns, **request)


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
