from __future__ import annotations

import json
import math
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from eneo.completion_models.domain.model_capacity import (
    ModelCapacity,
    ModelCapacityNoFit,
)
from eneo.flows.domain.flow import FlowRunStatus
from eneo.flows.domain.mapped_execution_policy import FlowMappedExecutionPolicy
from eneo.flows.domain.runtime import RunExecutionState
from eneo.flows.domain.text_processing import SectionManifest
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_run_error import FlowRunErrorDetails
from eneo.flows.runtime.step_deadline import current_step_deadline_scope
from eneo.flows.runtime.step_execution_runtime import build_output_payload
from eneo.flows.runtime.step_failure_evidence import failure_evidence
from eneo.flows.runtime.step_handlers.text_sections import (
    prepare_text_processing_call,
    prepare_text_sections,
)
from eneo.main.exceptions import (
    ProviderRejectedRequestException,
    TypedIOValidationException,
)
from eneo.tenants.tenant import TenantInDB
from eneo.users.user import UserInDB
from tests.unittests.flows import test_step_execution_runtime
from tests.unittests.flows.test_resolved_input_runtime import _file_backed_material
from tests.unittests.flows.test_typed_io_executor import (
    _build_executor,
    _completed_step_result,
    _context_preflight,
    _mock_assistant_for_execute_step,
    _run,
    _runtime_step,
)

preflight_dispatch = test_step_execution_runtime.preflight_dispatch


def _section_preflight(token_count, **kwargs):
    preview = _context_preflight(token_count)
    question = {"role": "user", "content": kwargs["question"]}
    package = replace(
        preview.preferred,
        messages=[{"role": "system", "content": kwargs["prompt_override"]}, question],
    )
    fallback_prompt = kwargs.get("capability_fallback_prompt")
    fallback = (
        replace(
            package,
            messages=[{"role": "system", "content": fallback_prompt}, dict(question)],
        )
        if fallback_prompt is not None
        else None
    )
    return replace(preview, preferred=package, fallback=fallback)


def _byte_budget_preflight(budget, **kwargs):
    overhead = len(kwargs["prompt_override"].encode()) + 37
    measured = overhead + len(kwargs["question"].encode())
    reserve = kwargs["useful_output_reserve_tokens"]
    capacity = overhead + reserve + budget
    preview = _section_preflight(measured, **kwargs)
    package = replace(preview.preferred, output_cap_tokens=capacity - measured)
    return replace(
        preview,
        capacity=ModelCapacity(capacity, capacity),
        preferred=package,
        fallback=(
            replace(preview.fallback, output_cap_tokens=capacity - measured)
            if preview.fallback is not None
            else None
        ),
        refusal=None if package.fits else "current_request_input_does_not_fit",
    )


def _oracle_section_ends(text, fits):
    """Longest fitting prefix by linear scan, then the section snap rule.

    Returns the section ends and why the split stopped early, if it did.
    """
    ends, start = [], 0
    while start < len(text):
        end = start
        while end < len(text) and fits(start, end + 1):
            end += 1
        if end == start:
            return ends, "refused"
        if end < len(text):
            midpoint = start + (end - start) // 2
            # Leave some text for the last section when the suffix would be blank.
            if not text[end:].strip():
                previous = len(text.rstrip()) - 1
                if previous > start and text[start:previous].strip():
                    end = previous
            newline = text.rfind("\n", midpoint, end)
            snapped = (
                newline + 1
                if newline >= 0
                else next(
                    (i + 1 for i in range(end - 1, start - 1, -1) if text[i].isspace()),
                    end,
                )
            )
            if snapped != end and text[start:snapped].strip():
                end = snapped
        if not text[start:end].strip():
            return ends, "blank"
        ends.append(end)
        start = end
    return ends, None


# Paragraphs, double spaces, multi-byte characters and a run with no whitespace,
# so the oracle covers newline snaps, space snaps and raw cuts.
_ORACLE_TEXT = "".join(
    "x" * 2600 + " "
    if index == 90
    else f"Å municipal record {index} 🙂 notes.\n"
    if index % 7 == 0
    else f"Word{index} kommunen  beslut "
    for index in range(320)
)


def _monotone_section_model(
    *,
    tokens_per_byte,
    overhead,
    fallback_extra,
    caller_cap,
    bound_output,
    slack="consistent",
):
    """A preflight whose fit depends only on the section text, and its predicate.

    Material costs grow with the section's bytes, so the predicate is monotone.
    Bound output needs every dispatched package to fit, so a fallback there
    costs at least as much as the primary and decides the fit; otherwise the
    cheapest package does. With a "constant" or "misleading" slack the packages
    lie about their size and only the refusal tells the truth.
    """
    capacity = ModelCapacity(2400, 600)

    def material(text):
        return math.ceil(len(text.encode()) * tokens_per_byte)

    def output_cap(tokens):
        cap = capacity.resolve_output_cap(
            input_tokens=tokens, safety_tokens=0, caller_cap=caller_cap
        )
        return None if isinstance(cap, ModelCapacityNoFit) else cap

    def fits_text(text):
        extras = (0,) if fallback_extra is None else (0, fallback_extra)
        tokens = overhead + (max if bound_output else min)(extras) + material(text)
        cap = output_cap(tokens)
        return (
            cap is not None
            and cap >= 256
            and (not bound_output or material(text) <= cap)
        )

    async def preflight(**kwargs):
        question = kwargs["question"]
        preview = _section_preflight(1, **kwargs)
        packages = []
        for base, extra in ((preview.preferred, 0), (preview.fallback, fallback_extra)):
            if base is None or extra is None:
                packages.append(None)
                continue
            tokens = overhead + extra
            if slack == "consistent":
                tokens += material(question)
            elif slack == "misleading":
                tokens += len(question) * 7919 % 97
            packages.append(
                replace(
                    base,
                    input_reserve=replace(base.input_reserve, tokens=tokens),
                    output_cap_tokens=output_cap(tokens),
                )
            )
        preferred, fallback = packages
        admitted = preferred.fits or (fallback is not None and fallback.fits)
        return replace(
            preview,
            capacity=capacity,
            preferred=preferred,
            fallback=fallback,
            refusal=(
                None
                if admitted and (slack == "consistent" or fits_text(question))
                else "current_request_input_does_not_fit"
            ),
        )

    return preflight, fits_text


async def _prepare_against_oracle(
    user,
    *,
    tokens_per_byte,
    overhead,
    fallback_extra,
    mode,
    caller_cap,
    slack="consistent",
):
    """Split the oracle corpus, check it against the oracle and count preflights."""
    from eneo.flows.runtime.step_handlers.mapped_outputs import (
        mapped_admission_payload,
    )

    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, text=_ORACLE_TEXT
    )
    step = replace(step, input_config={"text_processing": {"mode": mode}})
    bound_output = mode == "process_each_section"
    preflight, fits_text = _monotone_section_model(
        tokens_per_byte=tokens_per_byte,
        overhead=overhead,
        fallback_extra=fallback_extra,
        caller_cap=caller_cap,
        bound_output=bound_output,
        slack=slack,
    )
    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    before = assistant.preflight_response_context.await_count
    policy = FlowMappedExecutionPolicy()
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=policy
    )
    preflights = assistant.preflight_response_context.await_count - before

    expected, stopped = _oracle_section_ends(
        text, lambda start, end: fits_text(text[start:end])
    )
    assert stopped is None
    assert [section.core.end_char for section in prepared.manifest.sections] == (
        expected
    )
    sources = tuple(call.prepared.step_input.source_text for call in prepared.calls)
    assert prepared.manifest.resplit(text) == sources
    assert "".join(sources) == text
    estimates = []
    for call in prepared.calls:
        completion = call.prepared.completion_call
        assert completion.selected_package.fits
        assert fits_text(call.prepared.step_input.text)
        estimates.append(completion.preflight.admission_input_reserve_tokens)
    assert state.mapped_admission_by_step[step.step_id] == mapped_admission_payload(
        execution_mode="per_item",
        estimates=estimates,
        native_json_fallback_possible=(
            base.prepared.completion_call.capability_fallback_model_kwargs is not None
        ),
        policy=policy,
    )
    assistant.get_response.assert_not_awaited()
    return prepared, preflights


def _case(
    user,
    *,
    prompt="Extract a record.",
    output_size=0,
    fail_at=None,
    failure=None,
    text=None,
    inline=False,
):
    executor, _, run_repo, _ = _build_executor(
        user, max_inline_text_bytes=8 * 1024 * 1024 if inline else 2048
    )
    if text is None:
        text = "".join(f"Å municipal material {index}.\n\t" for index in range(150))
    material, file, reference = _file_backed_material(text)
    if inline:
        material = material.model_copy(update={"output_payload_json": {"text": text}})
    executor.file_service.get_owned_file_infos.side_effect = None
    executor.file_service.get_owned_file_infos.return_value = [file]
    executor.file_service.repo.get_content_references.return_value = [reference]
    executor.file_service.get_file_content.return_value = file
    assistant = _mock_assistant_for_execute_step()
    assistant.has_knowledge.return_value = False
    assistant.get_prompt_text.return_value = prompt
    executor._load_assistant = AsyncMock(return_value=assistant)
    questions = []
    progress = []

    async def preflight(**kwargs):
        measured = (
            len(kwargs["question"].encode())
            + len(kwargs["prompt_override"].encode())
            + 37
        )
        preview = _section_preflight(measured, **kwargs)
        package = replace(preview.preferred, output_cap_tokens=1300 - measured)
        return replace(
            preview,
            capacity=ModelCapacity(1300, 1300),
            preferred=package,
            fallback=(
                replace(preview.fallback, output_cap_tokens=1300 - measured)
                if preview.fallback is not None
                else None
            ),
            refusal=None if package.fits else "current_request_input_does_not_fit",
        )

    async def respond(**kwargs):
        scope = current_step_deadline_scope()
        progress.append((scope.completed_items, scope.total_items))
        questions.append(kwargs["question"])
        if len(questions) == fail_at:
            if failure is not None:
                raise failure
            raise TypedIOValidationException(
                "Section rejected",
                code=FlowApiErrorCode.TYPED_IO_CONTRACT_VIOLATION.value,
            )
        return SimpleNamespace(
            completion=json.dumps(
                {"records": [{"value": str(len(questions)) + "x" * output_size}]}
            ),
            total_token_count=3,
        )

    assistant.preflight_response_context = AsyncMock(side_effect=preflight)
    assistant.get_response = AsyncMock(side_effect=respond)
    run = _run(status=FlowRunStatus.RUNNING, user=user, input_payload={})
    state = RunExecutionState(
        completed_by_order={1: material},
        prior_results=[material],
        assistant_cache={},
        json_mode_supported={},
        file_cache={},
    )
    step = _runtime_step(
        step_order=2,
        input_source="previous_step",
        input_type="text",
        output_type="json",
        input_config={"text_processing": {"mode": "process_each_section"}},
        output_contract={
            "type": "object",
            "properties": {
                "records": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["records"],
            "additionalProperties": False,
        },
    )
    return (
        executor,
        run_repo,
        assistant,
        run,
        state,
        step,
        text,
        file,
        questions,
        progress,
    )


async def test_sections_use_measured_packages_and_persist_order_and_provenance(user):
    executor, run_repo, assistant, run, state, step, text, file, questions, progress = (
        _case(user)
    )
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert len(questions) > 1
    assert "".join(questions) == text
    assert result.output.structured_output == {
        "records": [{"value": str(i)} for i in range(1, len(questions) + 1)]
    }
    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    assert manifest.resplit(text) == tuple(questions)
    assert manifest.sources[0].file_id == file.id
    assert manifest.sources[0].checksum == file.checksum
    assert manifest.sources[0].source_step_id == state.prior_results[0].step_id
    assert (
        manifest.sources[0].source_attempt_no
        == state.prior_results[0].current_attempt_no
    )
    assert [s.output_index for s in manifest.sections] == list(range(len(questions)))
    assert progress == [(i, len(questions)) for i in range(len(questions))]
    assert build_output_payload(result.output)[
        "section_manifest"
    ] == manifest.model_dump(mode="json")
    assert executor.file_service.get_file_content.await_count == 1
    assert run_repo.activate_step_attempt.await_count == 1
    for call in assistant.get_response.await_args_list:
        package = call.kwargs["prepared_request"]
        assert package.fits


async def test_longer_prompt_reduces_section_size(user):
    sizes = []
    for prompt in ("Extract a record.", "Extract a record. " * 6):
        executor, _, _, run, state, step, _, _, questions, _ = _case(
            user, prompt=prompt
        )
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
        sizes.append(max(len(question.encode()) for question in questions))
    assert sizes[1] < sizes[0]


@pytest.mark.parametrize(
    "window,declared,fixed,caller_cap,fallback_fixed,mode,expected_calls",
    [
        (4096, 600, 100, None, None, "process_each_section", 3),
        (4096, 2048, 2400, None, None, "process_each_section", 3),
        (4096, 2048, 100, 300, None, "process_each_section", 6),
        (4096, 2048, 100, None, 3000, "process_each_section", 4),
        (4096, 2048, 100, None, 3800, "process_each_section", 45),
        (4096, 2048, 3000, None, 100, "process_each_section", None),
        (8192, 2048, 100, None, None, "process_each_section", 1),
        (4096, 600, 100, None, None, "summarize", 1),
    ],
)
async def test_sections_bound_material_by_resolved_output_cap(
    user, window, declared, fixed, caller_cap, fallback_fixed, mode, expected_calls
):
    executor, _, assistant, run, state, step, text, _, questions, _ = _case(
        user, text="x" * 1800
    )

    step = replace(step, input_config={"text_processing": {"mode": mode}})

    async def preflight(**kwargs):
        measured = fixed + len(kwargs["question"])
        preview = _section_preflight(measured, **kwargs)
        capacity = ModelCapacity(window, declared)
        cap = capacity.resolve_output_cap(
            input_tokens=measured, safety_tokens=0, caller_cap=caller_cap
        )
        package = replace(
            preview.preferred,
            output_cap_tokens=None if isinstance(cap, ModelCapacityNoFit) else cap,
        )
        fallback = None
        if fallback_fixed is not None:
            assert kwargs["capability_fallback_prompt"] is not None
            fallback_tokens = fallback_fixed + len(kwargs["question"])
            fallback_cap = capacity.resolve_output_cap(
                input_tokens=fallback_tokens, safety_tokens=0, caller_cap=caller_cap
            )
            fallback = replace(
                preview.fallback,
                input_reserve=replace(package.input_reserve, tokens=fallback_tokens),
                output_cap_tokens=(
                    None
                    if isinstance(fallback_cap, ModelCapacityNoFit)
                    else fallback_cap
                ),
            )
        return replace(
            preview,
            capacity=capacity,
            preferred=package,
            fallback=fallback,
            refusal=(
                None
                if package.fits or (fallback is not None and fallback.fits)
                else "current_request_input_does_not_fit"
            ),
        )

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )

    if expected_calls is not None:
        assert len(prepared.calls) == expected_calls
    questions = [call.prepared.step_input.text for call in prepared.calls]
    manifest = prepared.manifest
    assert manifest.resplit(text) == tuple(questions)
    assert "".join(questions) == text
    for call in prepared.calls:
        completion = call.prepared.completion_call
        packages = completion.preflight.packages
        for package, overhead in zip(packages, [fixed, fallback_fixed]):
            if (
                package is not completion.selected_package
                and package is not completion.preflight.fallback
            ):
                continue
            assert package.fits
            if mode == "process_each_section":
                assert (
                    package.input_reserve.tokens - overhead <= package.output_cap_tokens
                )
    assistant.get_response.assert_not_awaited()


async def test_section_sizing_pairs_package_baselines_instead_of_aggregate_maxima(user):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, text="x" * 600
    )
    previews = []

    async def preflight(**kwargs):
        material = len(kwargs["question"])
        preview = _section_preflight(1000 + material // 2, **kwargs)
        assert preview.fallback is not None
        preferred = replace(preview.preferred, output_cap_tokens=300)
        fallback = replace(
            preview.fallback,
            input_reserve=replace(
                preview.fallback.input_reserve, tokens=100 + material
            ),
            output_cap_tokens=300,
        )
        preview = replace(preview, preferred=preferred, fallback=fallback)
        previews.append((material, preview))
        return preview

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )
    empty = next(p for material, p in previews if material == 0)
    whole = next(p for material, p in previews if material == 600)
    assert (
        whole.admission_input_reserve_tokens - empty.admission_input_reserve_tokens
        == 300
    )
    assert (
        whole.fallback.input_reserve.tokens - empty.fallback.input_reserve.tokens == 600
    )
    assert len(prepared.calls) == 2
    assert "".join(prepared.manifest.resplit(text)) == text
    for call in prepared.calls:
        for package, baseline in zip(
            call.prepared.completion_call.preflight.packages,
            empty.packages,
            strict=True,
        ):
            assert (
                package.input_reserve.tokens - baseline.input_reserve.tokens
                <= package.output_cap_tokens
            )


@pytest.mark.parametrize(
    "declared,tokens_per_character,expected_code",
    [
        (None, 1, FlowApiErrorCode.MODEL_CAPACITY_UNDECLARED),
        (300, 301, FlowApiErrorCode.TYPED_IO_INPUT_EXCEEDS_MODEL_WINDOW),
    ],
)
async def test_section_capacity_refuses_before_provider_calls(
    user, declared, tokens_per_character, expected_code
):
    executor, _, assistant, run, state, step, _, _, _, _ = _case(user, text="x" * 8)

    async def preflight(**kwargs):
        measured = 100 + tokens_per_character * len(kwargs["question"])
        capacity = ModelCapacity(4096, declared)
        cap = capacity.resolve_output_cap(input_tokens=measured, safety_tokens=0)
        preview = _section_preflight(measured, **kwargs)
        package = replace(preview.preferred, output_cap_tokens=cap)
        return replace(preview, capacity=capacity, preferred=package, fallback=None)

    assistant.preflight_response_context.side_effect = preflight
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert caught.value.code == expected_code.value
    assistant.get_response.assert_not_awaited()


@pytest.mark.parametrize("section_count", [3, 10])
async def test_section_ordinals_are_rendered_before_each_measurement(
    user, section_count
):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, prompt="S{{ section_index }}-", text="x" * (300 * section_count)
    )
    measured = []

    async def preflight(**kwargs):
        prompt = kwargs["prompt_override"]
        preview = _section_preflight(len(prompt) + len(kwargs["question"]), **kwargs)
        package = replace(preview.preferred, output_cap_tokens=300)
        measured.append((prompt, kwargs["question"], package))
        return replace(
            preview,
            capacity=ModelCapacity(100_000, 300),
            preferred=package,
            fallback=None,
        )

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    assert base.prepared.effective_prompt.startswith("S1-")
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )

    assert len(prepared.calls) == section_count
    assert "".join(prepared.manifest.resplit(text)) == text
    for index, call in enumerate(prepared.calls, start=1):
        completion = call.prepared.completion_call
        assert completion.effective_prompt.startswith(f"S{index}-")
        assert any(
            prompt == completion.effective_prompt
            and question == call.prepared.step_input.text
            and package is completion.selected_package
            for prompt, question, package in measured
        )
        assert any(
            prompt == completion.effective_prompt and question == ""
            for prompt, question, _ in measured
        )
        assert len(call.prepared.step_input.text) == 300
        edges = [
            edge
            for edge in call.prepared.resolved_input_edges
            if edge.binding_ref == "assistant_prompt:section_index"
        ]
        assert len(edges) == 1
        assert edges[0].source.name == "section_index"
        assert edges[0].selection.sha256 == sha256(str(index).encode()).hexdigest()
    if section_count == 10:
        ninth = prepared.calls[8].prepared.completion_call.selected_package
        tenth = prepared.calls[9].prepared.completion_call.selected_package
        ninth_prompt = prepared.calls[8].prepared.completion_call.effective_prompt
        tenth_prompt = prepared.calls[9].prepared.completion_call.effective_prompt
        assert tenth.input_reserve.tokens - ninth.input_reserve.tokens == len(
            tenth_prompt
        ) - len(ninth_prompt)


@pytest.mark.parametrize("section_count", [1, 10])
async def test_each_section_tells_the_model_its_number_before_measurement(
    user, section_count
):
    # The author writes no section variable; the runtime names the section and
    # the id prefix in every dispatched request, and that request is the one
    # that was measured.
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, prompt="Register every fact with an id.", text="x" * (300 * section_count)
    )
    measured = []

    async def preflight(**kwargs):
        preview = _section_preflight(
            len(kwargs["prompt_override"]) + len(kwargs["question"]), **kwargs
        )
        package = replace(preview.preferred, output_cap_tokens=300)
        measured.append(kwargs["prompt_override"])
        return replace(
            preview,
            capacity=ModelCapacity(100_000, 300),
            preferred=package,
            fallback=None,
        )

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )

    assert len(prepared.calls) == section_count
    for index, call in enumerate(prepared.calls, start=1):
        prompt = call.prepared.completion_call.effective_prompt
        assert prompt.startswith("Register every fact with an id.")
        assert f"This is section {index} of the material" in prompt
        assert f'"S{index}-"' in prompt
        assert prompt.index('"S') < prompt.index("Return ONLY valid JSON.")
        assert prompt in measured


async def test_summarized_reading_gets_no_section_id_guidance(user):
    executor, _, _, run, state, step, _, _, _, _ = _case(user)
    step = replace(step, input_config={"text_processing": {"mode": "summarize"}})
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )

    assert len(prepared.calls) > 1
    assert not any(
        "This is section" in call.prepared.completion_call.effective_prompt
        for call in prepared.calls
    )


@pytest.mark.parametrize("mode", [None, "summarize"])
async def test_section_ordinal_is_unavailable_during_other_step_preparation(user, mode):
    executor, repo, assistant, run, state, step, _, _, _, _ = _case(
        user, text="A short material.", prompt="S{{ section_index }}-"
    )
    step = replace(
        step, input_config={"text_processing": {"mode": mode}} if mode else None
    )
    with pytest.raises(
        TypedIOValidationException, match="Unknown variable reference: 'section_index'"
    ) as caught:
        await executor._preview_assistant_step(
            step=step, run=run, state=state, version_metadata=None, attempt_no=1
        )
    assert (
        caught.value.code == FlowApiErrorCode.TYPED_IO_VARIABLE_RESOLUTION_FAILED.value
    )
    repo.activate_step_attempt.assert_not_awaited()
    assistant.preflight_response_context.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


@pytest.mark.parametrize(
    "text,expected_end",
    [
        ("a" * 180 + "\n" + "b" * 90 + " " + "c" * 400, 181),
        ("a" * 149 + "\n" + "b" * 120 + " " + "c" * 400, 271),
        ("a" * 150 + "\n" + "b" * 120 + " " + "c" * 400, 151),
        ("a" * 179 + "\r\n" + "b" * 90 + " " + "c" * 400, 181),
        ("a" * 270 + " " + "b" * 29_729, 271),
        ("猫e\u0301" * 60 + "\n" + "🙂" * 90 + " " + "Å" * 400, 181),
        ("a" * 600, 300),
    ],
    ids=[
        "late-newline",
        "early-newline",
        "half-window",
        "crlf",
        "long-line",
        "unicode",
        "raw-cut",
    ],
)
async def test_section_boundaries_prefer_late_newlines_and_remeasure(
    user, text, expected_end
):
    executor, _, assistant, run, state, step, _, _, _, _ = _case(user, text=text)

    async def preflight(**kwargs):
        preview = _section_preflight(100 + len(kwargs["question"]), **kwargs)
        package = replace(preview.preferred, output_cap_tokens=300)
        return replace(
            preview,
            capacity=ModelCapacity(100_000, 300),
            preferred=package,
            fallback=None,
        )

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )

    assert prepared.manifest.sections[0].core.end_char == expected_end
    sections = prepared.manifest.resplit(text)
    assert "".join(sections).encode() == text.encode()
    assert sections == tuple(
        call.prepared.step_input.source_text for call in prepared.calls
    )
    measured = [
        args.kwargs["question"]
        for args in assistant.preflight_response_context.await_args_list
    ]
    assert text[:expected_end] in measured
    if expected_end < 300:
        assert measured.index(text[:300]) < len(measured) - 1 - measured[::-1].index(
            text[:expected_end]
        )


async def test_section_boundary_keeps_measured_cut_when_shorter_prefix_costs_more(user):
    text = "a" * 180 + "\n" + "b" * 90 + " " + "c" * 400
    executor, _, assistant, run, state, step, _, _, _, _ = _case(user, text=text)
    measured = []

    async def preflight(**kwargs):
        question = kwargs["question"]
        material_tokens = 450 if question == text[:181] else len(question)
        preview = _section_preflight(100 + material_tokens, **kwargs)
        package = replace(preview.preferred, output_cap_tokens=300)
        measured.append(question)
        return replace(preview, preferred=package, fallback=None)

    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    prepared = await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )
    assert text[:181] in measured
    assert prepared.manifest.sections[0].core.end_char == 300
    assert "".join(prepared.manifest.resplit(text)) == text
    assert (
        prepared.calls[0].prepared.completion_call.selected_package.input_reserve.tokens
        == 400
    )


@pytest.mark.parametrize("caller_cap", [None, 400])
@pytest.mark.parametrize("mode", ["process_each_section", "summarize"])
@pytest.mark.parametrize("fallback_extra", [None, 120], ids=["primary", "fallback"])
@pytest.mark.parametrize("overhead", [40, 700])
@pytest.mark.parametrize("tokens_per_byte", [0.25, 0.5, 1, 2])
async def test_sections_match_the_linear_scan_oracle(
    user, tokens_per_byte, overhead, fallback_extra, mode, caller_cap
):
    await _prepare_against_oracle(
        user,
        tokens_per_byte=tokens_per_byte,
        overhead=overhead,
        fallback_extra=fallback_extra,
        mode=mode,
        caller_cap=caller_cap,
    )


@pytest.mark.parametrize("slack", ["constant", "misleading"])
@pytest.mark.parametrize("mode", ["process_each_section", "summarize"])
@pytest.mark.parametrize("fallback_extra", [None, 120], ids=["primary", "fallback"])
async def test_sections_match_the_oracle_when_package_sizes_mislead(
    user, slack, mode, fallback_extra
):
    await _prepare_against_oracle(
        user,
        tokens_per_byte=0.5,
        overhead=40,
        fallback_extra=fallback_extra,
        mode=mode,
        caller_cap=None,
        slack=slack,
    )


@pytest.mark.parametrize("tokens_per_byte", [1, 2])
async def test_sections_match_the_oracle_when_a_cheaper_fallback_is_selected(
    user, tokens_per_byte
):
    # Without bound output any fitting package admits a section, so the cheaper
    # fallback carries the cuts inside the run that has no whitespace.
    prepared, _ = await _prepare_against_oracle(
        user,
        tokens_per_byte=tokens_per_byte,
        overhead=40,
        fallback_extra=-30,
        mode="summarize",
        caller_cap=None,
    )
    assert any(
        call.prepared.completion_call.selected_package
        is call.prepared.completion_call.preflight.fallback
        for call in prepared.calls
    )


@pytest.mark.parametrize("mode", ["process_each_section", "summarize"])
@pytest.mark.parametrize("fallback_extra", [None, 120], ids=["primary", "fallback"])
async def test_section_search_takes_few_preflights_per_section(
    user, fallback_extra, mode
):
    # A performance target for this fixed corpus, not a runtime limit.
    prepared, preflights = await _prepare_against_oracle(
        user,
        tokens_per_byte=1 / 3,
        overhead=40,
        fallback_extra=fallback_extra,
        mode=mode,
        caller_cap=None,
    )
    sections = len(prepared.calls)
    assert sections > 1
    assert preflights <= 9 * sections + 4


_SEARCH_SLACKS = {
    "truthful": lambda remaining, length: remaining,
    "zero": lambda remaining, length: 0,
    "constant": lambda remaining, length: 700,
    "overstated": lambda remaining, length: remaining + 5000,
    "understated": lambda remaining, length: remaining // 10,
    "misleading": lambda remaining, length: length * 7919 % 3001,
}


@pytest.mark.parametrize(
    "limit,fitting",
    [
        (1, 1),
        (300, 0),
        (300, 1),
        (300, 299),
        (3000, 3000),
        (5000, 4095),
        (5000, 4097),
        (40_000, 12_345),
        (40_000, 39_999),
        (70_000, 70_000),
    ],
)
@pytest.mark.parametrize("hint", [None, 1.0, 10.0, 0.1])
@pytest.mark.parametrize("slack", sorted(_SEARCH_SLACKS))
async def test_section_search_finds_the_longest_fit_in_bounded_probes_per_slack_kind(
    slack, hint, limit, fitting
):
    from eneo.flows.runtime.step_handlers.text_sections import (
        _largest_fitting_end,
        _Probe,
    )

    start = 17
    measured = []
    remaining = _SEARCH_SLACKS[slack]

    async def measure(begin, end):
        assert begin == start < end <= start + limit
        measured.append(end)
        length = end - start
        if length > fitting:
            return None
        return _Probe(
            call=None,
            estimate=length,
            slack_tokens=remaining(fitting - length, length),
        )

    found = await _largest_fitting_end(
        measure,
        start,
        start + limit,
        empty_slack=remaining(fitting, 0),
        chars_per_token=hint,
    )

    if fitting == 0:
        assert found is None
    else:
        end, probe, _ = found
        assert end == start + fitting
        assert probe.estimate == fitting
        assert fitting == limit or end + 1 in measured
    assert len(measured) == len(set(measured))
    assert len(measured) <= 2 * math.ceil(math.log2(limit)) + 4


@pytest.mark.parametrize("top,period", [(30, 31), (20, 21), (12, 13)])
@pytest.mark.parametrize("fitting_share", ["all", "all_but_one", "third"])
@pytest.mark.parametrize("limit", [100_000, 500_000, 1_000_000])
async def test_section_search_stays_within_the_probe_bound_when_slack_halves_and_resets(
    limit, fitting_share, top, period
):
    # Each fit reports half the previous slack until it resets every period fits,
    # so the slack keeps halving while the fit barely moves.
    from eneo.flows.runtime.step_handlers.text_sections import (
        _largest_fitting_end,
        _Probe,
    )

    start = 17
    fitting = {"all": limit, "all_but_one": limit - 1, "third": limit // 3}[
        fitting_share
    ]
    measured = []
    fits = 0

    async def measure(begin, end):
        nonlocal fits
        assert begin == start < end <= start + limit
        measured.append(end)
        length = end - start
        if length > fitting:
            return None
        fits += 1
        return _Probe(
            call=None, estimate=length, slack_tokens=2 ** (top - fits % period)
        )

    found = await _largest_fitting_end(
        measure, start, start + limit, empty_slack=2**top, chars_per_token=None
    )

    assert found is not None
    end, probe, _ = found
    assert end == start + fitting
    assert probe.estimate == fitting
    assert fitting == limit or end + 1 in measured
    assert len(measured) == len(set(measured))
    assert len(measured) <= 2 * math.ceil(math.log2(limit)) + 4


async def test_section_search_starts_with_a_calibration_probe(user):
    # The first section has no density yet; one 4 KB probe supplies it.
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, text=_ORACLE_TEXT
    )
    preflight, _ = _monotone_section_model(
        tokens_per_byte=0.25,
        overhead=40,
        fallback_extra=None,
        caller_cap=None,
        bound_output=True,
    )
    assistant.preflight_response_context.side_effect = preflight
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    assistant.preflight_response_context.reset_mock()
    await prepare_text_sections(
        step=step, run=run, state=state, base=base, policy=FlowMappedExecutionPolicy()
    )
    questions = [
        call.kwargs["question"]
        for call in assistant.preflight_response_context.await_args_list
    ]
    assert questions[:2] == ["", text[:4096]]


async def test_section_search_propagates_other_refusals_unchanged(user):
    executor, repo, assistant, run, state, step, text, _, _, _ = _case(
        user, text=_ORACLE_TEXT
    )
    preflight, _ = _monotone_section_model(
        tokens_per_byte=0.5,
        overhead=40,
        fallback_extra=120,
        caller_cap=None,
        bound_output=True,
    )
    other = TypedIOValidationException(
        "Section rejected", code=FlowApiErrorCode.TYPED_IO_CONTRACT_VIOLATION.value
    )

    async def calibration_refused(**kwargs):
        if kwargs["question"] == text[:4096]:
            raise other
        return await preflight(**kwargs)

    assistant.preflight_response_context.side_effect = calibration_refused
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    with pytest.raises(TypedIOValidationException) as caught:
        await prepare_text_sections(
            step=step,
            run=run,
            state=state,
            base=base,
            policy=FlowMappedExecutionPolicy(),
        )
    assert caught.value is other
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


@pytest.mark.parametrize("inline", [False, True])
async def test_prompt_only_material_preserves_independent_flow_input_question(
    user, inline
):
    executor, _, assistant, run, state, step, text, _, questions, _ = _case(
        user, prompt="Material:\n{{step_1.output.text}}\nDone.", inline=inline
    )
    instruction = "ONLY INCLUDE RECORDS ABOUT SCHOOLS"
    run = run.model_copy(update={"input_payload_json": {"text": instruction}})
    step = replace(step, input_source="flow_input")

    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    sections = manifest.resplit(text)
    assert len(sections) > 1
    for section, question, call in zip(
        sections, questions, assistant.get_response.await_args_list, strict=True
    ):
        assert question == instruction
        assert call.kwargs["prompt_override"].split("\nDone.")[0] == (
            "Material:\n" + section
        )


async def test_section_preparation_keeps_selected_text_for_json_consumer(user):
    text = '{"report": "A plain text report encoded as JSON."}'
    executor, _, _, run, state, step, _, _, _, _ = _case(user, text=text)
    step = replace(step, input_type="json")
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )

    prepared, _ = await prepare_text_processing_call(
        step=step,
        run=run,
        state=state,
        base=base,
        section_text="SLICE",
    )

    assert prepared.prepared.step_input.text == "SLICE"


@pytest.mark.parametrize("input_type", ["text", "json"])
@pytest.mark.parametrize("binding", [None, "{{step_1.output.text}}"])
@pytest.mark.parametrize("structured", [{"records": []}, []])
async def test_sections_refuse_structured_upstream_before_preparation(
    user, input_type, binding, structured
):
    executor, _, assistant, run, state, step, _, _, _, _ = _case(user, inline=True)
    source = state.prior_results[0]
    source.output_payload_json["structured"] = structured
    step = replace(
        step,
        input_type=input_type,
        input_bindings={"question": binding} if binding else None,
    )
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert (
        caught.value.code
        == FlowApiErrorCode.TYPED_IO_INVALID_INPUT_SOURCE_COMBINATION.value
    )
    assert "structured" in str(caught.value)
    assistant.preflight_response_context.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


@pytest.mark.parametrize("input_type", ["text", "json"])
async def test_json_looking_inline_text_sections_preserve_implicit_source(
    user, input_type
):
    text = json.dumps({"report": "Municipal records. " * 200})
    executor, _, _, run, state, step, _, _, questions, _ = _case(
        user, text=text, inline=True
    )
    step = replace(step, input_type=input_type)
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    assert 1300 < len(text.encode()) < 8 * 1024 * 1024
    assert len(questions) > 1
    assert tuple(questions) == manifest.resplit(text)


async def test_sections_refuse_older_transcript_with_explained_cause(user):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(user, inline=True)
    run.input_payload_json = {"transkribering": text}
    step = replace(step, input_bindings={"question": "{{transkribering}}"})

    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert (
        caught.value.code
        == FlowApiErrorCode.TYPED_IO_INVALID_INPUT_SOURCE_COMBINATION.value
    )
    assert "transcript predates the current format" in str(caught.value)
    assistant.preflight_response_context.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


async def test_raw_inline_transcript_after_structured_completion_stays_text(user):
    from eneo.flows.domain.step_output import inline_transcript

    text = "Raw transcript. " * 200
    executor, _, _, run, state, step, _, _, questions, _ = _case(
        user, text=text, inline=True
    )
    source = state.prior_results[0]
    run.input_payload_json = {
        "transkribering": inline_transcript(
            text=text,
            source_step_id=source.step_id,
            source_attempt_no=source.current_attempt_no,
        ).model_dump(mode="json")
    }
    source.output_payload_json = {
        "text": "Transformed completion",
        "structured": {"summary": "Transformed"},
    }
    step = replace(step, input_bindings={"question": "{{transkribering}}"})
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    assert tuple(questions) == manifest.resplit(text)
    assert manifest.sources[0].selector.path == ("input", "text")


@pytest.mark.parametrize("source_count", [0, 2])
async def test_sections_refuse_zero_or_distinct_identical_inline_sources(
    user, source_count
):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(user, inline=True)
    if source_count == 0:
        state.prior_results.clear()
        state.completed_by_order.clear()
    else:
        second = state.prior_results[0].model_copy(
            update={"step_id": uuid4(), "step_order": 2}
        )
        state.prior_results.append(second)
        state.completed_by_order[2] = second
        step = replace(step, step_order=3, input_source="all_previous_steps")
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert (
        caught.value.code
        == FlowApiErrorCode.TYPED_IO_INVALID_INPUT_SOURCE_COMBINATION.value
    )
    assert str(caught.value) == "Section processing requires exactly one material."
    assistant.get_response.assert_not_awaited()


async def test_sections_refuse_knowledge_before_preflight_or_provider_calls(user):
    executor, run_repo, assistant, run, state, step, _, _, _, _ = _case(user)
    assistant.has_knowledge.return_value = True
    executor._retrieve_rag_chunks = AsyncMock(return_value=([], None, []))

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert (
        exc_info.value.code
        == FlowApiErrorCode.TYPED_IO_INVALID_INPUT_SOURCE_COMBINATION.value
    )
    executor._retrieve_rag_chunks.assert_not_awaited()
    assistant.preflight_response_context.assert_not_awaited()
    assistant.get_response.assert_not_awaited()
    run_repo.activate_step_attempt.assert_not_awaited()


async def test_failing_section_reports_completed_and_total_sections(user):
    executor, _, _, run, state, step, _, _, questions, progress = _case(user, fail_at=2)
    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert len(questions) == 2
    details = FlowRunErrorDetails.from_budget_context(exc_info.value.context)
    assert details.completed_items == 1
    assert details.total_items == progress[0][1]
    assert details.total_items > 1


async def test_section_aggregate_overflow_stops_before_the_next_call(user):
    executor, _, _, run, state, step, _, _, questions, progress = _case(
        user, output_size=500
    )
    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert (
        exc_info.value.code
        == FlowApiErrorCode.TYPED_IO_STRUCTURED_OUTPUT_EXCEEDS_LIMIT.value
    )
    details = FlowRunErrorDetails.from_budget_context(exc_info.value.context)
    assert details.completed_items == len(questions) == 4
    assert details.total_items == progress[0][1]
    assert details.total_items > 4
    assert failure_evidence(exc_info.value).completed_items == 4
    assert failure_evidence(exc_info.value).total_items == details.total_items


@pytest.mark.parametrize("binding", [None, "repeat", "prompt_only"])
@pytest.mark.parametrize("inline", [False, True])
async def test_sections_resplit_material_and_render_each_reference(
    user, binding, inline
):
    text = (
        " \n\t"
        + "".join(f"Å municipal material {index}.\n\t" for index in range(150))
        + "  \n"
    )
    prompt = "First:\n{{step_1.output.text}}\nSecond:\n{{step_1.output.text}}\nDone."
    executor, _, assistant, run, state, step, text, _, questions, _ = _case(
        user, prompt=prompt, text=text, inline=inline
    )
    question_template = {
        "repeat": "Read {{step_1.output.text}} and again {{step_1.output.text}}",
        "prompt_only": "Use the material in the prompt.",
    }.get(binding)
    if question_template is not None:
        step = replace(step, input_bindings={"question": question_template})
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    sections = manifest.resplit(text)
    assert len(sections) > 1
    assert "".join(sections) == text
    assert sections[0].startswith(" \n\t")
    assert sections[-1].endswith("  \n")
    for section, question, call in zip(
        sections, questions, assistant.get_response.await_args_list, strict=True
    ):
        assert question == (
            question_template.replace("{{step_1.output.text}}", section)
            if question_template is not None
            else section
        )
        rendered = call.kwargs["prompt_override"].split("\nDone.")[0]
        assert rendered == f"First:\n{section}\nSecond:\n{section}"
        assert call.kwargs["prepared_request"].fits


@pytest.mark.parametrize("second_file_backed", [True, False])
async def test_sections_refuse_multiple_materials_before_preflight_or_completion(
    user, second_file_backed
):
    executor, run_repo, assistant, run, state, step, _, file, _, _ = _case(
        user, text="First material. " * 20
    )
    second, second_file, reference = _file_backed_material(
        "Second material. " * 20, step_order=2
    )
    if not second_file_backed:
        second = second.model_copy(
            update={"output_payload_json": {"text": "Second material."}}
        )
    state.prior_results.append(second)
    state.completed_by_order[2] = second
    executor.file_service.get_owned_file_infos.return_value = [file, second_file]
    executor.file_service.repo.get_content_references.return_value.append(reference)
    executor.file_service.get_file_content.side_effect = lambda file_id: {
        file.id: file,
        second_file.id: second_file,
    }[file_id]
    step = replace(step, step_order=3, input_source="all_previous_steps")

    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert (
        exc_info.value.code
        == FlowApiErrorCode.TYPED_IO_INVALID_INPUT_SOURCE_COMBINATION.value
    )
    assistant.preflight_response_context.assert_not_awaited()
    assistant.get_response.assert_not_awaited()
    run_repo.activate_step_attempt.assert_not_awaited()


async def test_sections_use_complete_single_file_text_without_source_wrappers(user):
    text = " \n\t" + "".join(f"Å file part {i}.\n" for i in range(45)) + "  \n"
    executor, _, assistant, run, state, step, _, file, questions, _ = _case(
        user, text=text, prompt="Read {{step_input.text}}\nDone."
    )
    state.prior_results.clear()
    state.completed_by_order.clear()
    step = replace(
        step,
        step_order=1,
        input_source="flow_input",
        input_bindings={"question": "Material: {{step_input.text}}"},
        input_config={
            **step.input_config,
            "runtime_input": {"enabled": True, "input_format": "document"},
        },
    )
    executor._list_step_input_file_ids = AsyncMock(return_value=[file.id])
    executor.flow_run_repo.list_retained_input_file_ids.return_value = []
    executor.file_service.get_files_by_ids.return_value = [file]

    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    sections = manifest.resplit(text)
    assert len(sections) > 1
    assert manifest.sources[0].file_id == file.id
    assert manifest.sources[0].checksum == file.checksum
    for section, question, call in zip(
        sections, questions, assistant.get_response.await_args_list, strict=True
    ):
        assert question == "Material: " + section
        assert call.kwargs["prompt_override"].split("\nDone.")[0] == "Read " + section


@pytest.mark.parametrize("also_in_prompt", [False, True])
async def test_section_ordinal_question_binding_is_rejected_at_all_stages(
    user, also_in_prompt
):
    from eneo.flows.flow_authoring_spec import (
        AssistantSpec,
        FlowDraftSpecCore,
        StepSpec,
    )
    from eneo.flows.flow_authoring_variable_rewriting import (
        flow_step_validation_views_from_draft_spec,
    )
    from eneo.flows.flow_validators import validate_step_graph
    from eneo.main.exceptions import BadRequestException

    prompt = "S{{ section_index }}-" if also_in_prompt else "Extract a record."
    executor, repo, assistant, run, state, step, _, _, _, _ = _case(user, prompt=prompt)
    spec = FlowDraftSpecCore(
        flow_name="Sections",
        steps=[
            StepSpec(
                plan_step_ref="source",
                name="Read source",
                assistant_spec=AssistantSpec(instructions="Read the material."),
                input_source="flow_input",
            ),
            StepSpec(
                plan_step_ref="extract",
                name="Extract records",
                assistant_spec=AssistantSpec(instructions=prompt),
                input_source="previous_step",
                input_config=step.input_config,
                output_type="json",
                output_contract=step.output_contract,
                input_bindings={
                    "question": "Section {{ section_index }}: {{ source.output.text }}"
                },
            ),
        ],
    )
    authored = spec.steps[1]
    with pytest.raises(BadRequestException) as published:
        validate_step_graph(
            flow_step_validation_views_from_draft_spec(spec.steps),
            require_complete_template_fill_config=True,
        )
    assert published.value.code == "flow_input_binding_invalid_step_reference"

    state.step_ref_mapping = {"source": 1, "extract": 2}
    step = replace(step, input_bindings=authored.input_bindings)
    with pytest.raises(TypedIOValidationException) as executed:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert executed.value.code == "typed_io_variable_resolution_failed"
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


async def test_sections_refuse_metadata_only_request_before_activation(
    user, preflight_dispatch
):
    executor, repo, assistant, run, state, step, _, file, _, _ = _case(
        user, text="Sentence for coverage.\n" * 20
    )
    state.prior_results.clear()
    state.completed_by_order.clear()
    step = replace(
        step,
        step_order=1,
        input_source="flow_input",
        input_bindings={"question": "{{step_input.input_format}}"},
        input_config={
            **step.input_config,
            "runtime_input": {"enabled": True, "input_format": "document"},
        },
    )
    executor._list_step_input_file_ids = AsyncMock(return_value=[file.id])
    executor.flow_run_repo.list_retained_input_file_ids.return_value = []
    executor.file_service.get_files_by_ids.return_value = [file]
    h = preflight_dispatch
    executor.completion_service = h.service
    assistant.completion_model = h.model
    assistant.preflight_response_context.side_effect = (
        h.assistant.preflight_response_context
    )
    assistant.get_response.side_effect = h.assistant.get_response
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert caught.value.code == FlowApiErrorCode.TYPED_IO_CONTRACT_VIOLATION.value
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()
    h.transport.assert_not_awaited()


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("placement", ["default", "question", "prompt"])
@pytest.mark.parametrize("separator", ["\n", "\r\n", " "])
@pytest.mark.parametrize("mode", ["process_each_section", "summarize"])
async def test_sections_cover_material_in_prepared_primary_and_fallback_messages(
    user, inline, placement, separator, mode, preflight_dispatch, monkeypatch
):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user,
        text=" \t"
        + ("Å coverage e\u0301.\tInterior  spaces." + separator) * 90
        + " \t",
        inline=inline,
        prompt="{{step_1.output.text}}"
        if placement == "prompt"
        else "Extract a record.",
    )
    if placement == "question":
        step = replace(step, input_bindings={"question": "{{step_1.output.text}}"})
    elif placement == "prompt":
        step = replace(step, input_source="flow_input")
        run = run.model_copy(
            update={"input_payload_json": {"text": "Extract records."}}
        )
    step = replace(step, input_config={"text_processing": {"mode": mode}})
    h = preflight_dispatch
    h.model.max_input_tokens = 1800
    h.model.max_output_tokens = 300
    executor._persist_summarization = AsyncMock()
    executor.completion_service = h.service
    assistant.completion_model = h.model
    assistant.get_response.side_effect = h.assistant.get_response
    h.transport.return_value.choices[
        0
    ].message.content = '{"records":[{"value":"fact"}]}'

    from eneo.tokens.token_utils import TokenCount, TokenCountSource

    def measure(messages, tools, route, *, response_format=None):
        return TokenCount(
            tokens=len(json.dumps(messages, ensure_ascii=False).encode()),
            source=TokenCountSource.LITELLM,
        )

    monkeypatch.setattr(
        "eneo.completion_models.infrastructure.adapters.tenant_model_adapter.measure_provider_input_reserve",
        measure,
    )
    previews = []
    observer = SimpleNamespace(
        started=AsyncMock(return_value=uuid4()),
        completed=AsyncMock(),
        rejected=AsyncMock(),
        outcome_unknown=AsyncMock(),
    )
    monkeypatch.setattr(
        "eneo.flows.runtime.executor.FlowProviderCallRecorder",
        lambda **kwargs: observer,
    )

    async def packaged(**kwargs):
        preview = await h.assistant.preflight_response_context(**kwargs)
        previews.append(preview)
        return preview

    assistant.preflight_response_context.side_effect = packaged
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    sections = manifest.resplit(text)
    assert len(sections) > 1
    assert "".join(sections).encode() == text.encode()
    assert sections[0].startswith(" \t")
    assert any(core.endswith(separator) for core in sections[:-1])
    for core, dispatched in zip(
        sections, assistant.get_response.await_args_list[: len(sections)], strict=True
    ):
        selected = dispatched.kwargs["prepared_request"]
        preview = next(
            p for p in previews if selected is p.preferred or selected is p.fallback
        )
        assert preview.fallback is not None
        for package in preview.packages:
            contents = [
                message["content"]
                if isinstance(message["content"], str)
                else "".join(part["text"] for part in message["content"])
                for message in package.messages
            ]
            assert any(core.strip() in content for content in contents)
        assert selected.fits
    if mode == "summarize":
        assert len(h.transport.await_args_list) > len(sections)
    else:
        assert len(h.transport.await_args_list) == len(sections)
    for dispatched, sent in zip(
        assistant.get_response.await_args_list, h.transport.await_args_list, strict=True
    ):
        assert sent.kwargs["messages"] == dispatched.kwargs["prepared_request"].messages


@pytest.mark.parametrize("inline", [False, True])
async def test_sections_refuse_wholly_blank_material_before_activation(
    user, inline, preflight_dispatch
):
    executor, repo, assistant, run, state, step, _, _, _, _ = _case(
        user, text="\n" * 400, inline=inline
    )
    h = preflight_dispatch
    h.model.max_input_tokens = 1800
    h.model.max_output_tokens = 300
    executor.completion_service = h.service
    assistant.completion_model = h.model
    assistant.preflight_response_context.side_effect = (
        h.assistant.preflight_response_context
    )

    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert caught.value.code == FlowApiErrorCode.TYPED_IO_EMPTY_EXTRACTION.value
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()
    h.transport.assert_not_awaited()


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("leading", ["\n" * 400, " " * 400], ids=["newlines", "spaces"])
async def test_section_boundaries_do_not_dispatch_blank_leading_whitespace(
    user, inline, leading, preflight_dispatch, monkeypatch
):
    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user, text=leading + "ABCDEFGHIJKL" * 100, inline=inline
    )
    h = preflight_dispatch
    h.model.max_input_tokens = 1800
    h.model.max_output_tokens = 300
    executor.completion_service = h.service
    assistant.completion_model = h.model
    assistant.preflight_response_context.side_effect = (
        h.assistant.preflight_response_context
    )
    assistant.get_response.side_effect = h.assistant.get_response
    h.transport.return_value.choices[0].message.content = json.dumps(
        {"records": [{"value": "fact"}]}
    )
    observer = SimpleNamespace(
        started=AsyncMock(return_value=uuid4()),
        completed=AsyncMock(),
        rejected=AsyncMock(),
        outcome_unknown=AsyncMock(),
    )
    monkeypatch.setattr(
        "eneo.flows.runtime.executor.FlowProviderCallRecorder",
        lambda **kwargs: observer,
    )

    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    sections = manifest.resplit(text)
    assert len(sections) > 1
    assert len(sections[0]) > len(leading)
    assert "".join(sections).encode() == text.encode()
    for core, dispatched, sent in zip(
        sections,
        assistant.get_response.await_args_list,
        h.transport.await_args_list,
        strict=True,
    ):
        assert core.strip()
        assert sent.kwargs["messages"] == dispatched.kwargs["prepared_request"].messages
        user_messages = [
            message for message in sent.kwargs["messages"] if message["role"] == "user"
        ]
        contents = [
            message["content"]
            if isinstance(message["content"], str)
            else "".join(part["text"] for part in message["content"])
            for message in user_messages
        ]
        assert any(core.strip() in content for content in contents)
        assert all(content.strip() for content in contents)


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize(
    ("text", "refused", "expected"),
    [
        ("abc\nd fg      ", None, ("abc\nd ", "fg      ")),
        ("abc\ndef\n\t  \n", "abc\n", ("abc\nde", "f\n\t  \n")),
    ],
)
async def test_sections_keep_trailing_space_with_text_in_two_measured_calls(
    user, inline, text, refused, expected
):
    executor, _, assistant, run, state, step, _, _, questions, _ = _case(
        user, text=text, inline=inline
    )

    async def preflight(**kwargs):
        # The shorter prefix at a line break can cost more after tokenization.
        budget = 0 if kwargs["question"] == refused else 8
        return _byte_budget_preflight(budget, **kwargs)

    assistant.preflight_response_context.side_effect = preflight
    result = await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    manifest = SectionManifest.model_validate(
        result.output.output_payload_extensions["section_manifest"]
    )
    assert manifest.resplit(text) == tuple(questions) == expected
    assert assistant.get_response.await_count == 2


async def test_sections_refuse_forced_blank_raw_cut(user):
    executor, repo, assistant, run, state, step, _, _, _, _ = _case(
        user, text="\r𐀀000000"
    )
    assistant.preflight_response_context = AsyncMock(
        side_effect=lambda **kwargs: _byte_budget_preflight(4, **kwargs)
    )
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )
    blank, _ = await prepare_text_processing_call(
        step=step, run=run, state=state, base=base, section_text="\r"
    )
    assert blank.prepared.completion_call.selected_package.fits
    with pytest.raises(TypedIOValidationException) as no_fit:
        await prepare_text_processing_call(
            step=step, run=run, state=state, base=base, section_text="\r𐀀"
        )
    assert (
        no_fit.value.code == FlowApiErrorCode.TYPED_IO_INPUT_EXCEEDS_MODEL_WINDOW.value
    )

    with pytest.raises(TypedIOValidationException) as empty:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)

    assert empty.value.code == FlowApiErrorCode.TYPED_IO_EMPTY_EXTRACTION.value
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


@pytest.mark.parametrize("variant", ["primary", "fallback"])
async def test_sections_refuse_missing_message_text_even_with_schema_and_tool_decoys(
    user, variant
):
    executor, repo, assistant, run, state, step, text, _, _, _ = _case(
        user, text="The complete section must reach the model."
    )
    preflight = assistant.preflight_response_context.side_effect

    async def omitted(**kwargs):
        preview = await preflight(**kwargs)
        assert preview.fallback is not None
        missing = replace(
            preview.preferred if variant == "primary" else preview.fallback,
            messages=[
                {"role": "user", "content": [{"type": "image_url", "text": text}]}
            ],
            response_format={"type": "json_schema", "description": text},
            tools=[{"type": "function", "function": {"description": text}}],
        )
        return replace(
            preview, **{"preferred" if variant == "primary" else "fallback": missing}
        )

    assistant.preflight_response_context.side_effect = omitted
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert caught.value.code == FlowApiErrorCode.TYPED_IO_CONTRACT_VIOLATION.value
    repo.activate_step_attempt.assert_not_awaited()
    assistant.get_response.assert_not_awaited()


async def test_sections_stop_on_the_shared_step_deadline(user, monkeypatch):
    from eneo.flows.runtime import step_deadline

    clock = {"now": 0.0}
    monkeypatch.setattr(step_deadline, "_now", lambda: clock["now"])
    executor, _, assistant, run, state, step, _, _, questions, progress = _case(user)
    executor._step_deadline_seconds = lambda step: 1.5
    respond = assistant.get_response.side_effect

    async def delayed(**kwargs):
        response = await respond(**kwargs)
        clock["now"] += 1.0
        return response

    assistant.get_response.side_effect = delayed
    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert exc_info.value.code == FlowApiErrorCode.STEP_TIMEOUT.value
    assert len(questions) == 2
    assert exc_info.value.completed_items == 2
    assert exc_info.value.total_items == progress[0][1]


@pytest.mark.parametrize("records", [[], [{"value": "one"}, {"value": "two"}]])
async def test_sections_refuse_other_than_one_record(user, records):
    executor, _, assistant, run, state, step, _, _, _, _ = _case(user)
    assistant.get_response.side_effect = None
    assistant.get_response.return_value = SimpleNamespace(
        completion=json.dumps({"records": records}),
        total_token_count=3,
    )
    with pytest.raises(TypedIOValidationException) as exc_info:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert exc_info.value.context["completed_items"] == 0
    assert assistant.get_response.await_count == 1


async def test_provider_failure_persists_section_progress(user):
    failure = ProviderRejectedRequestException(
        "Provider rejected the section", code="provider_rejected_request"
    )
    executor, _, _, run, state, step, _, _, questions, progress = _case(
        user,
        fail_at=2,
        failure=failure,
    )
    with pytest.raises(ProviderRejectedRequestException):
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    claimed = _completed_step_result(
        run_id=run.id,
        flow_id=run.flow_id,
        tenant_id=run.tenant_id,
        step_order=2,
        text="",
    ).model_copy(update={"step_id": step.step_id})
    executor._terminalize_run = AsyncMock()

    await executor._handle_generic_step_failure(
        run_id=run.id,
        tenant_id=run.tenant_id,
        step=step,
        attempt_no=1,
        claimed=claimed,
        state=state,
        exc=failure,
    )

    error = executor._terminalize_run.await_args.kwargs["error"]
    assert error.code == FlowApiErrorCode.STEP_EXECUTION_FAILED
    assert error.details is not None
    assert error.details.completed_items == len(questions) - 1 == 1
    assert error.details.total_items == progress[0][1]
    assert error.details.phase is None


@st.composite
def _section_cases(draw):
    text = draw(st.text(min_size=8, max_size=256))
    budget = draw(st.integers(min_value=4, max_value=min(128, len(text) - 1)))
    return text, budget


@given(case=_section_cases())
@example(case=("猫Å🙂" * 500, 512))
@example(case=("abc\ndef\n\t  \n", 8))
@example(case=("abcdefgh  ", 8))
@example(case=("abc\ndef     ", 4))
@example(case=("\r𐀀000000", 4))
@example(case=("0000\r𐀀000", 4))
@example(case=("\r0000000", 4))
async def test_section_builder_round_trip(case):
    text, budget = case
    tenant = TenantInDB(id=uuid4(), name="test_tenant", quota_limit=0, quota_used=0)
    user = UserInDB(
        id=uuid4(),
        username="test_user",
        email="test@user.com",
        salt="test_salt",
        password="test_pass",
        tenant_id=tenant.id,
        tenant=tenant,
        state="active",
    )
    executor, repo, assistant, run, state, step, _, _, _, _ = _case(
        user, text=text, prompt="{{ section_index }}"
    )
    fitting_sections = {}

    async def preflight(**kwargs):
        preview = _byte_budget_preflight(budget, **kwargs)
        if kwargs["question"] and all(
            package.fits
            and len(kwargs["question"].encode()) <= package.output_cap_tokens
            for package in preview.packages
        ):
            ordinal = int(kwargs["prompt_override"].splitlines()[0])
            fitting_sections[ordinal] = kwargs
        return preview

    assistant.preflight_response_context = AsyncMock(side_effect=preflight)
    base = await executor._preview_assistant_step(
        step=step, run=run, state=state, version_metadata=None, attempt_no=1
    )

    def fits(start, end):
        # The package fits its budget and the section fits the output cap left.
        material = len(text[start:end].encode())
        return material <= budget and material <= 256 + budget - material

    oracle_ends, stopped = _oracle_section_ends(text, fits)
    try:
        prepared = await prepare_text_sections(
            step=step,
            run=run,
            state=state,
            base=base,
            policy=FlowMappedExecutionPolicy(),
        )
    except TypedIOValidationException as exc:
        assert stopped == "blank"
        ordinal = max(fitting_sections)
        start = sum(
            len(fitting_sections[index]["question"]) for index in range(1, ordinal)
        )
        assert start == (oracle_ends[-1] if oracle_ends else 0)
        measured = fitting_sections[ordinal]
        prefix = measured["question"]
        assert not prefix.strip()
        assert text[start : start + len(prefix)] == prefix
        for end in range(start + len(prefix) + 1, len(text) + 1):
            extension = text[start:end]
            preview = _byte_budget_preflight(
                budget, **{**measured, "question": extension}
            )
            assert any(
                not package.fits or len(extension.encode()) > package.output_cap_tokens
                for package in preview.packages
            )
        assert exc.code == FlowApiErrorCode.TYPED_IO_EMPTY_EXTRACTION.value
        repo.activate_step_attempt.assert_not_awaited()
        assistant.get_response.assert_not_awaited()
        return
    manifest = prepared.manifest
    assert stopped is None
    assert [section.core.end_char for section in manifest.sections] == oracle_ends
    questions = tuple(call.prepared.step_input.text for call in prepared.calls)
    assert len(questions) > 1
    assert manifest.resplit(text) == tuple(questions)
    assert "".join(questions) == text
    assert "".join(questions).encode() == text.encode()
    assert manifest.resplit(text) == tuple(
        call.prepared.step_input.source_text for call in prepared.calls
    )
    start = 0
    for index, (section, call) in enumerate(
        zip(manifest.sections, prepared.calls, strict=True)
    ):
        assert call.prepared.step_input.source_text.strip()
        assert section.output_index == index
        assert section.core.start_char == start
        assert section.core.end_char > start
        assert (
            call.prepared.step_input.source_text == text[start : section.core.end_char]
        )
        assert len(call.prepared.step_input.source_text.encode()) <= budget
        start = section.core.end_char
    assert start == len(text)
    changed = chr(ord(text[0]) ^ 1) + text[1:]
    assert len(changed) == len(text)
    assert len(changed.encode()) == len(text.encode())
    with pytest.raises(ValueError, match="hash"):
        manifest.resplit(changed)


async def test_linked_inline_material_refuses_inconsistent_selected_bytes(user):
    from eneo.flows.domain.step_output import inline_transcript

    executor, _, assistant, run, state, step, text, _, _, _ = _case(
        user,
        inline=True,
        prompt="{{transkribering}}",
    )
    source = state.prior_results[0]
    source.output_payload_json["text_source_selector"] = {
        "kind": "json_path",
        "path": ["input", "text"],
    }
    run.input_payload_json = {
        "transkribering": inline_transcript(
            text=text + "Changed",
            source_step_id=source.step_id,
            source_attempt_no=source.current_attempt_no,
        ).model_dump(mode="json")
    }
    with pytest.raises(TypedIOValidationException) as caught:
        await executor._execute_step(step=step, run=run, state=state, attempt_no=1)
    assert caught.value.code == FlowApiErrorCode.TYPED_IO_CONTRACT_VIOLATION.value
    assistant.get_response.assert_not_awaited()
