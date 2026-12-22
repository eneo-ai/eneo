"""The chat's view of what each step reads and who reads it."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.completion_models.domain.model_capacity import ModelCapacity
from eneo.completion_models.domain.model_kwargs_capabilities import SupportedModelKwargs
from eneo.flows.application.flow_authoring_reads import (
    output_fields,
    read_reference,
    run_form_fields,
    run_summary,
    saved_change_fields,
    step_changes,
    step_connections,
    step_model_choice,
    step_reads_summary,
    transcription_offer,
)
from eneo.flows.infrastructure.flow_repo import StoredAssistantPrompt
from eneo.flows.step_lineage import StepRead


def _step(order: int, name: str, **config):
    return SimpleNamespace(
        id=uuid4(),
        assistant_id=uuid4(),
        step_order=order,
        user_description=name,
        input_source=config.pop("input_source", "previous_step"),
        input_type="text",
        input_bindings=config.pop("input_bindings", None),
        input_config=config.pop("input_config", None),
        output_mode=config.pop("output_mode", "pass_through"),
        output_type=config.pop("output_type", "text"),
        output_contract=config.pop("output_contract", None),
        output_config=None,
        review_policy=None,
        output_classification_override=None,
    )


def _flow(*steps, metadata_json=None):
    return SimpleNamespace(steps=list(steps), metadata_json=metadata_json)


def test_read_reference_names_text_structured_and_a_path():
    assert read_reference(StepRead("prompt", 2, (), "x")) == "{{step_2.output.text}}"
    assert (
        read_reference(StepRead("prompt", 2, ("structured",), "x"))
        == "{{step_2.output.structured}}"
    )
    assert (
        read_reference(StepRead("prompt", 5, ("structured", "summary"), "x"))
        == "{{step_5.output.structured.summary}}"
    )


def test_each_step_lists_what_it_reads_and_who_reads_it():
    extract = _step(
        1,
        "Extract",
        input_source="flow_input",
        output_type="json",
        output_contract={"type": "object", "properties": {"summary": {}}},
    )
    reply = _step(2, "Reply")
    check = _step(3, "Check", input_source="all_previous_steps")
    prompts = {
        extract.assistant_id: StoredAssistantPrompt(
            "Extract from {{ flow_input.letter }}.", None
        ),
        reply.assistant_id: StoredAssistantPrompt(
            "Answer using {{ step_1.output.structured.summary }}.", None
        ),
        check.assistant_id: StoredAssistantPrompt("Check everything.", None),
    }
    form = {"form_schema": {"fields": [{"name": "letter", "type": "text"}]}}

    summary = step_reads_summary(
        _flow(extract, reply, check, metadata_json=form), prompts
    )

    # Step 1 reads nothing of an earlier step, only the form field: whole as
    # its input and again in its prompt.
    assert summary[1]["reads"] == []
    assert summary[1]["form_fields"] == [
        {"field": "letter", "where": "as its input (flow_input)"},
        {"field": "letter", "where": "in its prompt ({{ flow_input.letter }})"},
    ]
    # Step 2 reads step 1 as its input and a field of it in its prompt.
    assert summary[2]["reads"] == [
        {
            "step_order": 1,
            "name": "Extract",
            "value": "{{step_1.output.text}}",
            "where": "as its input (previous_step)",
        },
        {
            "step_order": 1,
            "name": "Extract",
            "value": "{{step_1.output.structured.summary}}",
            "where": "in its prompt ({{ step_1.output.structured.summary }})",
        },
    ]
    # Step 1's readers are step 2 (twice) and step 3 (through all steps).
    assert [(item["step_order"], item["value"]) for item in summary[1]["readers"]] == [
        (2, "{{step_1.output.text}}"),
        (2, "{{step_1.output.structured.summary}}"),
        (3, "{{step_1.output.text}}"),
    ]
    assert summary[3]["readers"] == []
    assert "unreadable" not in summary[2]


def test_overview_keeps_explicit_json_paths_separate_from_form_answers():
    step = _step(
        1,
        "Compose",
        input_source="flow_input",
        output_mode="compose_text",
        input_bindings={
            "question": "Heading {{ flow_input.site }} {{ flow_input.json.report.count }} "
            "{{ indata_json.details }} {{ indata_json.details }}"
        },
    )
    form = {"form_schema": {"fields": [{"name": "site", "type": "text"}]}}
    row = step_reads_summary(_flow(step, metadata_json=form), {})[1]
    assert [read["field"] for read in row["form_fields"]] == ["site"]
    assert row["json_reads"] == ["flow_input.json.report.count", "indata_json.details"]
    assert (
        "json_reads"
        not in step_reads_summary(
            _flow(_step(1, "Default", input_source="flow_input")), {}
        )[1]
    )


def test_a_step_whose_configuration_cannot_be_read_is_marked():
    first = _step(1, "First", input_source="flow_input")
    broken = _step(2, "Broken", input_source="not_a_source")

    summary = step_reads_summary(_flow(first, broken), {})

    assert summary[2]["unreadable"] is True
    assert summary[2]["reads"] == []


def test_run_form_fields_in_short_and_empty_when_unreadable():
    fields = run_form_fields(
        {
            "form_schema": {
                "fields": [
                    {
                        "name": "letter",
                        "type": "text",
                        "label": "Brev",
                        "required": True,
                    },
                    {"name": "kind", "type": "select", "options": ["a", "b"]},
                ]
            }
        }
    )
    assert fields == [
        {"name": "letter", "type": "text", "required": True, "label": "Brev"},
        {"name": "kind", "type": "select", "required": False, "options": ["a", "b"]},
    ]
    assert run_form_fields(None) == []
    assert run_form_fields({"form_schema": {"fields": "nonsense"}}) == []


def test_run_form_fields_name_the_role_a_field_has():
    fields = run_form_fields(
        {
            "form_schema": {
                "fields": [
                    {"name": "title", "type": "text", "role": "run_label"},
                    {"name": "day", "type": "date", "role": "run_date"},
                    {"name": "note", "type": "text"},
                ]
            }
        }
    )
    assert [field.get("role") for field in fields] == ["run_label", "run_date", None]


def test_step_model_choice_only_marks_missing_limits_and_never_promises_a_fit():
    for capacity, missing in (
        (ModelCapacity(128_000, 8_192), []),
        (ModelCapacity(128, 16), []),
        (ModelCapacity(4_096, None), ["max_output_tokens"]),
        (ModelCapacity(None, 512), ["max_input_tokens"]),
        (ModelCapacity(None, None), ["max_input_tokens", "max_output_tokens"]),
    ):
        model = SimpleNamespace(
            id=uuid4(),
            name="Model",
            nickname=None,
            capacity=capacity,
            get_supported_model_kwargs=SupportedModelKwargs,
        )
        choice = step_model_choice(model, ModelKwargs())

        assert choice == {
            "id": model.id,
            "name": "Model",
            "settings": {},
            "omitted_saved_settings": [],
            **({"cannot_run_without": missing} if missing else {}),
        }


def _model(
    name: str,
    *,
    realtime: bool = False,
    can_access: bool = True,
    eligibility: str = "eligible",
):
    return SimpleNamespace(
        id=uuid4(),
        nickname=name,
        name=name.lower(),
        can_access=can_access,
        supports_realtime=realtime,
        realtime_eligibility=eligibility,
    )


def test_the_transcription_offer_names_what_the_space_has_and_marks_the_defaults():
    files, live, withheld, unusable = (
        _model("Filer"),
        _model("Direkt", realtime=True),
        _model("Spärrad", can_access=False),
        # Marked, but its provider cannot carry live text: not offered as live.
        _model("Utan adress", realtime=True, eligibility="endpoint_required"),
    )
    first, marked = (
        SimpleNamespace(id=uuid4(), name="Talare A"),
        SimpleNamespace(id=uuid4(), name="Talare B"),
    )
    space = SimpleNamespace(
        transcription_models=[files, live, withheld, unusable],
        get_marked_default_transcription_model=lambda: files,
        usable_transcription_services=[first, marked],
        default_transcription_service=marked,
    )

    offer = transcription_offer(space)

    assert offer == {
        "transcription_models": [
            {"name": "Filer", "streams_live": False, "default": True},
            {"name": "Direkt", "streams_live": True, "default": False},
            {"name": "Utan adress", "streams_live": False, "default": False},
        ],
        "speaker_services": [
            {"name": "Talare A", "default": False},
            {"name": "Talare B", "default": True},
        ],
    }
    # Names only: the chat never learns an id it could write.
    assert str(files.id) not in str(offer) and str(marked.id) not in str(offer)


def test_a_space_that_offers_nothing_for_transcription_says_so_with_empty_lists():
    space = SimpleNamespace(
        transcription_models=[],
        get_marked_default_transcription_model=lambda: None,
        usable_transcription_services=[],
        default_transcription_service=None,
    )

    assert transcription_offer(space) == {
        "transcription_models": [],
        "speaker_services": [],
    }


def test_output_fields_names_the_contracts_top_level_fields():
    assert output_fields(None) is None
    assert output_fields({"type": "object"}) == []
    assert output_fields({"properties": {"a": {}, "b": {}}}) == ["a", "b"]


def _at(minute: int, second: int = 0) -> datetime:
    return datetime(2026, 10, 30, 12, minute, second, tzinfo=timezone.utc)


def test_a_run_summary_names_each_step_with_what_it_cost_and_how_it_ended():
    run_id = uuid4()
    detail = SimpleNamespace(
        id=run_id,
        status="failed",
        flow_version=3,
        purpose="production",
        started_at=_at(0),
        finished_at=_at(1, 30),
        token_usage=SimpleNamespace(
            num_tokens_input=100,
            num_tokens_output=40,
            num_tokens_total=140,
            input_completeness="complete",
            output_completeness="incomplete",
        ),
        error=SimpleNamespace(
            code="flow_step_timeout",
            message="Step timed out.",
            step_order=2,
            retryable=True,
            user_action="Start the run again.",
        ),
        result=None,
    )
    steps = [
        SimpleNamespace(
            step_id=uuid4(),
            step_order=2,
            status="failed",
            current_attempt_no=2,
            started_at=_at(0, 20),
            finished_at=_at(1, 30),
            num_tokens_input=60,
            num_tokens_output=0,
            effective_prompt_truncated=True,
            long_material=SimpleNamespace(coverage="partial"),
            diagnostics=[SimpleNamespace(code="material_left_out", severity="warning")],
            error_code="flow_step_timeout",
            error_message="Step timed out.",
        ),
        SimpleNamespace(
            step_id=uuid4(),
            step_order=1,
            status="completed",
            current_attempt_no=1,
            started_at=_at(0),
            finished_at=_at(0, 20),
            num_tokens_input=40,
            num_tokens_output=40,
            effective_prompt_truncated=False,
            long_material=None,
            diagnostics=[],
            error_code=None,
            error_message=None,
        ),
    ]
    checkpoints = [
        SimpleNamespace(
            id=uuid4(), step_order=1, attempt_no=1, state="rejected", review_mode="edit"
        ),
        SimpleNamespace(
            id=uuid4(), step_order=1, attempt_no=2, state="approved", review_mode="edit"
        ),
    ]

    # The first step moved. A different step now occupies position one.
    summary = run_summary(
        detail,
        steps,
        {1: "Läs brevet", 2: "Skriv svaret"},
        checkpoints,
        draft_orders={steps[1].step_id: 2, uuid4(): 1},
    )

    assert summary["run_id"] == str(run_id)
    assert summary["status"] == "failed"
    assert summary["duration_seconds"] == 90.0
    assert summary["tokens"] == {
        "input": 100,
        "output": 40,
        "total": 140,
        "complete": False,
    }
    assert summary["error"] == {
        "code": "flow_step_timeout",
        "message": "Step timed out.",
        "step_order": 2,
        "retryable": True,
        "user_action": "Start the run again.",
    }
    assert summary["result"] is None
    # Steps in order, the latest review per step, and the facts that tell a
    # setting from a transient failure.
    assert [s["step_order"] for s in summary["steps"]] == [1, 2]
    assert summary["steps"][0] == {
        "step_order": 1,
        "draft_step_order": 2,
        "name": "Läs brevet",
        "status": "completed",
        "attempts": 1,
        "duration_seconds": 20.0,
        "tokens": {"input": 40, "output": 40},
        "prompt_truncated": False,
        "coverage": None,
        "diagnostics": [],
        "error": None,
        "review": {"state": "approved", "attempt": 2, "mode": "edit", "open": False},
    }
    # No review waits for a decision: the run's content is what it is.
    assert summary["open_review"] is None
    assert summary["steps"][1] == {
        "step_order": 2,
        "draft_step_order": None,
        "name": "Skriv svaret",
        "status": "failed",
        "attempts": 2,
        "duration_seconds": 70.0,
        "tokens": {"input": 60, "output": 0},
        "prompt_truncated": True,
        "coverage": "partial",
        "diagnostics": [{"code": "material_left_out", "severity": "warning"}],
        "error": {"code": "flow_step_timeout", "message": "Step timed out."},
        "review": None,
    }


def test_a_run_summary_names_the_review_that_still_waits_and_whether_its_result_can_be_edited():
    detail = SimpleNamespace(
        id=uuid4(),
        status="awaiting_review",
        flow_version=1,
        purpose="production",
        started_at=_at(0),
        finished_at=None,
        token_usage=None,
        error=None,
        result=None,
    )
    step = SimpleNamespace(
        step_id=uuid4(),
        step_order=1,
        status="completed",
        current_attempt_no=1,
        started_at=_at(0),
        finished_at=_at(0, 5),
        num_tokens_input=1,
        num_tokens_output=1,
        effective_prompt_truncated=False,
        long_material=None,
        diagnostics=[],
        error_code=None,
        error_message=None,
    )
    checkpoint_id = uuid4()
    waiting = SimpleNamespace(
        id=checkpoint_id,
        step_order=1,
        attempt_no=1,
        state="edited",
        review_mode="edit",
    )

    summary = run_summary(
        detail, [step], {1: "Skriv svaret"}, [waiting], draft_orders={step.step_id: 1}
    )

    # An edited review still waits for its decision, so the result can
    # still be corrected there.
    assert summary["open_review"] == {
        "step_order": 1,
        "checkpoint_id": str(checkpoint_id),
        "editable": True,
    }
    assert summary["steps"][0]["review"] == {
        "state": "edited",
        "attempt": 1,
        "mode": "edit",
        "open": True,
    }
    # A review that only approves leaves the result as it is.
    viewing = SimpleNamespace(
        id=checkpoint_id,
        step_order=1,
        attempt_no=1,
        state="awaiting_review",
        review_mode="view",
    )
    assert run_summary(detail, [step], {}, [viewing], draft_orders={step.step_id: 1})[
        "open_review"
    ] == {
        "step_order": 1,
        "checkpoint_id": str(checkpoint_id),
        "editable": False,
    }


def test_a_run_summary_shows_the_start_of_a_text_result_and_names_a_missing_step():
    detail = SimpleNamespace(
        id=uuid4(),
        status="completed",
        flow_version=1,
        purpose="test",
        started_at=None,
        finished_at=None,
        token_usage=None,
        error=None,
        result=SimpleNamespace(kind="inline_text", text="x" * 500),
    )
    step = SimpleNamespace(
        step_id=uuid4(),
        step_order=1,
        status="completed",
        current_attempt_no=1,
        started_at=None,
        finished_at=None,
        num_tokens_input=None,
        num_tokens_output=None,
        effective_prompt_truncated=False,
        long_material=None,
        diagnostics=[],
        error_code=None,
        error_message=None,
    )

    summary = run_summary(detail, [step], {}, [], draft_orders={})

    assert summary["result"] == {
        "kind": "inline_text",
        "preview": "x" * 400,
        "preview_truncated": True,
    }
    assert summary["duration_seconds"] is None
    assert summary["tokens"] is None
    assert summary["steps"][0]["name"] == "Steg 1"


STORED = {"$secret": "stored"}


def test_a_steps_connections_name_the_service_and_whether_its_secret_is_stored():
    step = {
        "input_source": "http_get",
        "input_config": {
            "url": "https://api.example.se/cases?key=hidden",
            "auth": {"mode": "api_key", "header_name": "X-Key", "key": STORED},
            "custom_headers": [
                {"name": "X-Trace", "value": "abc", "secret": False},
                {"name": "X-Signature", "value": STORED, "secret": True},
            ],
        },
        "output_mode": "http_post",
        "output_config": {
            "url": "https://hooks.example.se/in",
            "auth": {"mode": "bearer_token", "token": ""},
            # A row without a name is not sent: no credential to wait for.
            "custom_headers": [{"name": "", "value": "", "secret": True}],
        },
    }

    source, delivery = step_connections(step)

    assert source == {
        "kind": "http",
        "direction": "input",
        "field": "input_config.http",
        "url": "https://api.example.se/cases",
        "auth_mode": "api_key",
        "header_name": "X-Key",
        "credential": "stored",
        "secret_headers": 1,
        "configured": True,
    }
    assert delivery == {
        "kind": "http",
        "direction": "output",
        "field": "output_config.http",
        "url": "https://hooks.example.se/in",
        "auth_mode": "bearer_token",
        "credential": "missing",
        "secret_headers": 0,
        "configured": False,
    }
    # The secret itself never appears, only that it is stored.
    assert "hidden" not in str([source, delivery])


def test_a_tool_step_names_its_server_and_an_open_delivery_needs_no_credential():
    tool = {
        "input_source": "tool",
        "input_config": {"tool": {"mcp_server_id": "srv-1", "tool_id": "t-1"}},
        "output_mode": "pass_through",
    }
    assert step_connections(tool) == [
        {
            "kind": "mcp",
            "direction": "input",
            "field": "input_config.tool",
            "mcp_server_id": "srv-1",
            "tool_id": "t-1",
        }
    ]
    open_delivery = {
        "input_source": "previous_step",
        "output_mode": "http_post",
        "output_config": {
            "url": "https://hooks.example.se/in",
            "auth": {"mode": "none"},
        },
    }
    (item,) = step_connections(open_delivery)
    assert item["credential"] == "none" and item["configured"] is True
    assert (
        step_connections(
            {"input_source": "previous_step", "output_mode": "pass_through"}
        )
        == []
    )


def test_an_http_configuration_the_core_refuses_is_marked_unreadable():
    broken = {
        "input_source": "http_get",
        "input_config": {"url": "https://x", "auth": {"mode": "magic"}},
        "output_mode": "pass_through",
    }
    assert step_connections(broken) == [
        {
            "kind": "http",
            "direction": "input",
            "field": "input_config.http",
            "unreadable": True,
        }
    ]


def test_a_change_lists_each_field_it_sets_to_something_else_with_before_and_after():
    saved = {
        "user_description": "Skriv svaret",
        "output_type": "text",
        "input_config": {"url": "https://a.se", "auth": {"key": {"$secret": "stored"}}},
    }
    changes = {
        "user_description": "Skriv svaret",
        "output_type": "json",
        "input_config": {"url": "https://b.se", "auth": {"key": {"$secret": "stored"}}},
    }
    assistant_before = {
        "prompt": {"text": "Sammanfatta brevet."},
        "completion_model": {"id": "m1", "name": "Modell A"},
    }
    assistant_changes = {
        "prompt": {"text": "Sammanfatta brevet i tre punkter."},
        "completion_model": {"id": "m1"},
    }

    fields = step_changes(saved, changes, assistant_before, assistant_changes)

    # The unchanged name is left out; a structure shows as compact JSON with
    # the credential's sentinel, never a secret; the prompt shows its text;
    # the model keeps its name, so it is not a change.
    assert fields == [
        {"field": "output_type", "before": "text", "after": "json"},
        {
            "field": "input_config",
            "before": '{"url":"https://a.se","auth":{"key":{"$secret":"stored"}}}',
            "after": '{"url":"https://b.se","auth":{"key":{"$secret":"stored"}}}',
        },
        {
            "field": "assistant.prompt",
            "before": "Sammanfatta brevet.",
            "after": "Sammanfatta brevet i tre punkter.",
        },
        {"field": "assistant.completion_model", "before": "Modell A", "after": "m1"},
    ]


def test_model_change_is_visible_even_when_display_names_match():
    previous = {"completion_model": {"id": "m1", "name": "Standard"}}
    current = {"completion_model": {"id": "m2", "name": "Standard"}}
    assert step_changes({}, None, previous, current, card=True) == [
        {
            "field": "assistant.completion_model",
            "before": "Standard (m1)",
            "after": "Standard (m2)",
        }
    ]
    assert step_changes({}, None, current, current, card=True) == []


def test_secondary_changes_compare_json_types_and_names_never_echo_values():
    from copy import deepcopy

    first = _step(1, "First", output_contract={"enum": [True]})
    last = _step(2, "Last")
    initial = _flow(first, last)
    initial.name, initial.description = "Name", "Original"
    updated = deepcopy(initial)
    updated.description = "Private value"
    updated.steps.pop()
    updated.steps[0].output_contract = {"enum": [1]}
    fields = saved_change_fields(initial, updated, {}, {}, ["output_contract"], {})
    assert fields == [
        {"settings": ["description"]},
        {"step_order": 1, "fields": ["output_contract"]},
        {"removed_step_order": 2},
    ]
    assert step_changes(
        {"input_contract": {"enum": [True]}},
        {"input_contract": {"enum": [1]}},
        None,
        None,
    )


def test_a_changed_value_is_cut_short_and_a_new_field_has_no_before():
    long = "x" * 300
    fields = step_changes({}, {"user_description": long}, None, None)

    assert fields == [
        {"field": "user_description", "before": None, "after": "x" * 240 + "…"}
    ]
    assert step_changes({"a": 1}, {"a": 1}, None, None) == []


def test_the_change_card_keeps_a_structure_and_more_of_a_text():
    saved = {"output_config": {"url": "", "auth": {"mode": "none"}}}
    after = {"url": "https://arende.kommun.se/in", "auth": {"mode": "none"}}
    long = "x" * 300

    fields = step_changes(
        saved, {"output_config": after, "user_description": long}, None, None, card=True
    )

    # The card says a configuration in the editor's words, so it gets the
    # structure; the model's page keeps the short JSON preview.
    assert fields[0] == {
        "field": "output_config",
        "before": saved["output_config"],
        "after": after,
    }
    assert fields[1]["after"] == long
    page = step_changes(saved, {"output_config": after}, None, None)
    assert isinstance(page[0]["after"], str)


def test_a_word_steps_fields_say_what_each_reads_and_which_is_unbound():
    from eneo.flows.application.flow_authoring_reads import word_fields

    fields = word_fields(
        {
            "template_asset_id": str(uuid4()),
            "placeholders": ["namn", "datum", "bilaga"],
            "bindings": {
                "namn": "{{ flow_input.namn }}",
                "bilaga": "",
                "gammal": "{{ step_1.output.text }}",
            },
        }
    )

    assert fields == {
        "fields": [
            {"name": "namn", "reads": "{{ flow_input.namn }}"},
            # No binding at all: publish refuses it until one is chosen.
            {"name": "datum", "reads": None},
            # An empty binding leaves the field empty on purpose.
            {"name": "bilaga", "reads": ""},
        ],
        "bindings_without_field": ["gammal"],
    }
    # Before a template is uploaded the step has no fields.
    assert word_fields({"bindings": {}}) == {"fields": []}
    assert word_fields(None) == {"fields": []}
