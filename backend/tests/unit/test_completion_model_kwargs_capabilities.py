from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from eneo.ai_models.completion_models.completion_model import (
    CompletionModel,
    CompletionModelCreate,
    CompletionModelPublic,
    CompletionModelSecurityStatus,
    CompletionModelSparse,
    CompletionModelUpdate,
    ModelKwargs,
)
from eneo.completion_models.domain.completion_model import (
    CompletionModel as CompletionModelDomain,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    reasoning_effort_options_from_model_info,
    snapshot_supported_model_kwargs,
)
from eneo.completion_models.presentation.completion_model_assembler import (
    CompletionModelAssembler,
)


def _completion_model_sparse(**overrides: object) -> CompletionModelSparse:
    now = datetime.now(timezone.utc)
    values = {
        "id": uuid4(),
        "created_at": now,
        "updated_at": now,
        "name": "gpt-4o",
        "nickname": "GPT-4o",
        "family": "openai",
        "max_input_tokens": 128000,
        "max_output_tokens": 4096,
        "is_deprecated": False,
        "vision": False,
        "reasoning": False,
        "supports_tool_calling": True,
    }
    values.update(overrides)
    return CompletionModelSparse(**values)


def test_completion_models_describe_user_configurable_kwargs():
    model = _completion_model_sparse()

    assert model.supported_model_kwargs.temperature.supported is True
    assert model.supported_model_kwargs.temperature.minimum == 0
    assert model.supported_model_kwargs.temperature.maximum == 2
    assert model.supported_model_kwargs.reasoning_effort.supported is False


def test_tenant_models_expose_advanced_sampling_kwargs():
    model = _completion_model_sparse(provider_type="vllm")

    assert model.supported_model_kwargs.temperature.supported is True
    assert model.supported_model_kwargs.top_p.supported is True
    assert model.supported_model_kwargs.presence_penalty.supported is True
    assert model.supported_model_kwargs.frequency_penalty.supported is True
    assert model.supported_model_kwargs.top_k.supported is True


def test_discovered_capabilities_are_snapshotted_explicitly():
    snapshot = snapshot_supported_model_kwargs(
        ["temperature", "top_p", "reasoning_effort"], reasoning=False
    )

    assert snapshot.temperature.supported is True
    assert snapshot.top_p.supported is True
    assert snapshot.reasoning_effort.supported is True
    assert snapshot.frequency_penalty.supported is False
    assert snapshot.top_k.supported is False


def test_snapshot_honors_reasoning_flag_when_discovery_misses_it():
    snapshot = snapshot_supported_model_kwargs(["temperature"], reasoning=True)

    assert snapshot.reasoning_effort.supported is True
    assert snapshot.reasoning_effort.options == ["low", "medium", "high"]
    assert snapshot.temperature.supported is True


def test_snapshot_fallback_honors_reasoning_flag():
    snapshot = snapshot_supported_model_kwargs(None, reasoning=True)

    assert snapshot.reasoning_effort.supported is True
    assert snapshot.temperature.supported is False


def test_snapshot_keeps_discovered_reasoning_options_over_fallback():
    snapshot = snapshot_supported_model_kwargs(
        ["reasoning_effort"],
        reasoning=True,
        reasoning_effort_options=["low", "medium", "high", "xhigh"],
    )

    assert snapshot.reasoning_effort.options == ["low", "medium", "high", "xhigh"]


def test_litellm_reasoning_flags_map_to_exact_supported_options():
    options = reasoning_effort_options_from_model_info(
        {
            "supports_reasoning": True,
            "supports_none_reasoning_effort": True,
            "supports_minimal_reasoning_effort": True,
            "supports_low_reasoning_effort": True,
            "supports_xhigh_reasoning_effort": True,
            "supports_max_reasoning_effort": True,
        }
    )

    assert options == ["none", "minimal", "low", "medium", "high", "xhigh", "max"]


def test_the_registrys_own_level_list_wins_over_its_flags():
    # The flags cannot leave out `medium` or `high`; the list can.
    options = reasoning_effort_options_from_model_info(
        {
            "supports_reasoning": True,
            "supports_xhigh_reasoning_effort": True,
            "reasoning_effort_levels": ["high"],
        }
    )

    assert options == ["high"]


def test_a_level_the_registry_adds_is_kept_after_the_named_ones():
    info = {
        "supports_reasoning": True,
        "reasoning_effort_levels": ["later-word", "high", "none", "high", "", 3],
    }

    options = reasoning_effort_options_from_model_info(info)

    assert options == ["none", "high", "later-word"]
    snapshot = snapshot_supported_model_kwargs(
        ["reasoning_effort"], reasoning=True, reasoning_effort_options=options
    )
    assert snapshot.reasoning_effort.accepts("later-word")
    assert not snapshot.reasoning_effort.accepts("medium")


@pytest.mark.parametrize("listed", [[], None, "high"])
def test_an_empty_or_malformed_level_list_is_left_to_the_flags(listed: object):
    options = reasoning_effort_options_from_model_info(
        {
            "supports_reasoning": True,
            "supports_none_reasoning_effort": True,
            "reasoning_effort_levels": listed,
        }
    )

    assert options == ["none", "low", "medium", "high"]


def test_a_level_list_says_nothing_for_a_model_that_does_not_reason():
    options = reasoning_effort_options_from_model_info(
        {"supports_reasoning": False, "reasoning_effort_levels": ["low", "high"]}
    )

    assert options == []


def test_snapshot_does_not_invent_reasoning_options_after_explicit_discovery():
    snapshot = snapshot_supported_model_kwargs(
        ["reasoning_effort"],
        reasoning=False,
        reasoning_effort_options=[],
    )

    assert snapshot.reasoning_effort.supported is False


def test_admin_reasoning_flag_restores_conservative_options_after_empty_discovery():
    snapshot = snapshot_supported_model_kwargs(
        ["reasoning_effort"],
        reasoning=True,
        reasoning_effort_options=[],
    )

    assert snapshot.reasoning_effort.options == ["low", "medium", "high"]


def test_capability_override_wins_over_model_name_and_reasoning_flag():
    model = _completion_model_sparse(
        name="gpt-5.1",
        reasoning=True,
        model_kwargs_capabilities={
            "temperature": {
                "supported": True,
                "control": "slider",
                "minimum": 0,
                "maximum": 2,
                "step": 0.01,
            }
        },
    )

    assert model.supported_model_kwargs.temperature.supported is True
    assert model.supported_model_kwargs.reasoning_effort.supported is False
    assert model.supported_model_kwargs.verbosity.supported is False


def test_reasoning_flag_disables_stored_reasoning_effort_capability():
    model = _completion_model_sparse(
        name="gpt-5.1",
        reasoning=False,
        model_kwargs_capabilities={
            "reasoning_effort": {
                "supported": True,
                "control": "select",
                "options": ["low", "medium", "high"],
            },
            "verbosity": {
                "supported": True,
                "control": "select",
                "options": ["low", "medium", "high"],
            },
        },
    )

    assert model.supported_model_kwargs.reasoning_effort.supported is False
    assert model.supported_model_kwargs.verbosity.supported is True


def test_filter_unsupported_strips_disabled_kwargs():
    model = _completion_model_sparse(name="gpt-5.1", reasoning=False)
    kwargs = ModelKwargs(temperature=0.4, reasoning_effort="high", verbosity="low")

    filtered = kwargs.filter_unsupported(model.supported_model_kwargs)

    assert filtered.temperature == 0.4
    assert filtered.reasoning_effort is None
    assert filtered.verbosity is None


def test_filter_unsupported_returns_self_when_all_supported():
    model = _completion_model_sparse(name="gpt-5.1", reasoning=True)
    kwargs = ModelKwargs(reasoning_effort="medium")

    filtered = kwargs.filter_unsupported(model.supported_model_kwargs)

    assert filtered is kwargs


def test_filter_unsupported_strips_unadvertised_select_values():
    model = _completion_model_sparse(
        reasoning=True,
        model_kwargs_capabilities={
            "reasoning_effort": {
                "supported": True,
                "control": "select",
                "options": ["low", "medium", "high"],
            }
        },
    )

    filtered = ModelKwargs(reasoning_effort="ultra").filter_unsupported(
        model.supported_model_kwargs
    )

    assert filtered.reasoning_effort is None


def test_filter_unsupported_rejects_select_values_without_an_option_set():
    model = _completion_model_sparse(
        reasoning=True,
        model_kwargs_capabilities={
            "reasoning_effort": {
                "supported": True,
                "control": "select",
                "options": None,
            }
        },
    )

    filtered = ModelKwargs(reasoning_effort="high").filter_unsupported(
        model.supported_model_kwargs
    )

    assert filtered.reasoning_effort is None


def test_filter_unsupported_preserves_response_format():
    model = _completion_model_sparse(reasoning=False)
    kwargs = ModelKwargs(response_format={"type": "json_object"})

    filtered = kwargs.filter_unsupported(model.supported_model_kwargs)

    assert filtered.response_format == {"type": "json_object"}


def test_reasoning_fallback_is_name_agnostic():
    model = _completion_model_sparse(name="gpt-5.1", reasoning=True)

    assert model.supported_model_kwargs.temperature.supported is False
    assert model.supported_model_kwargs.reasoning_effort.supported is True
    assert model.supported_model_kwargs.reasoning_effort.options == [
        "low",
        "medium",
        "high",
    ]
    assert model.supported_model_kwargs.verbosity.supported is False


def test_explicit_reasoning_capabilities_expose_verbosity_and_none_option():
    model = _completion_model_sparse(
        name="reasoning-model",
        reasoning=True,
        model_kwargs_capabilities={
            "reasoning_effort": {
                "supported": True,
                "control": "select",
                "options": ["none", "low", "medium", "high"],
            },
            "verbosity": {
                "supported": True,
                "control": "select",
                "options": ["low", "medium", "high"],
            },
        },
    )

    assert model.supported_model_kwargs.reasoning_effort.options == [
        "none",
        "low",
        "medium",
        "high",
    ]
    assert model.supported_model_kwargs.verbosity.supported is True
    assert model.supported_model_kwargs.verbosity.options == ["low", "medium", "high"]


def test_invalid_api_capability_metadata_is_rejected():
    with pytest.raises(ValidationError):
        _completion_model_sparse(
            model_kwargs_capabilities={"temperature": {"control": "dial"}}
        )


def test_invalid_stored_capability_metadata_falls_back(
    caplog: pytest.LogCaptureFixture,
):
    now = datetime.now(timezone.utc)
    source_model = SimpleNamespace(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="stored-model",
        nickname="Stored Model",
        family=None,
        max_input_tokens=128000,
        max_output_tokens=4096,
        is_deprecated=False,
        nr_billion_parameters=None,
        hf_link=None,
        stability=None,
        hosting=None,
        open_source=None,
        description=None,
        deployment_name=None,
        org=None,
        vision=False,
        reasoning=False,
        supports_tool_calling=True,
        base_url=None,
        litellm_model_name=None,
        model_kwargs_capabilities={"temperature": {"control": "dial"}},
        provider_type=None,
    )

    with caplog.at_level(
        logging.WARNING,
        logger="eneo.completion_models.domain.model_kwargs_capabilities",
    ):
        model = CompletionModelSparse.model_validate(source_model)

    assert model.model_kwargs_capabilities is None
    assert model.supported_model_kwargs.temperature.supported is True
    assert "Invalid completion model kwargs capabilities" in caplog.text


def test_domain_model_normalizes_invalid_capabilities_before_public_assembly():
    now = datetime.now(timezone.utc)
    db_model = SimpleNamespace(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="stored-model",
        nickname="Stored Model",
        family=None,
        max_input_tokens=128000,
        max_output_tokens=4096,
        vision=False,
        hosting=None,
        org=None,
        stability=None,
        open_source=None,
        description=None,
        nr_billion_parameters=None,
        hf_link=None,
        is_deprecated=False,
        deployment_name=None,
        is_enabled=True,
        is_default=False,
        reasoning=False,
        supports_tool_calling=True,
        base_url=None,
        litellm_model_name=None,
        model_kwargs_capabilities={"temperature": {"control": "dial"}},
        input_cost_per_token=None,
        output_cost_per_token=None,
        security_classification=None,
        tenant_id=uuid4(),
        provider_id=uuid4(),
        migrated_to_model_id=None,
        deleted_at=None,
    )
    domain_model = CompletionModelDomain.create_from_db(
        db_model,
        user=SimpleNamespace(tenant=None),
        provider_name=None,
        provider_type=None,
    )

    public_model = CompletionModelAssembler().from_completion_model_to_model(
        domain_model
    )

    assert domain_model.model_kwargs_capabilities is None
    assert public_model.supported_model_kwargs.temperature.supported is True


def test_completion_model_input_schemas_accept_explicit_capability_metadata():
    for model_type in [CompletionModelCreate, CompletionModelUpdate]:
        properties = model_type.model_json_schema(mode="validation")["properties"]

        assert "model_kwargs_capabilities" in properties
        assert "supported_model_kwargs" not in properties


def test_completion_model_response_schemas_expose_resolved_capabilities():
    for model_type in [
        CompletionModelPublic,
        CompletionModelSecurityStatus,
        CompletionModelSparse,
    ]:
        properties = model_type.model_json_schema(mode="serialization")["properties"]

        assert "model_kwargs_capabilities" in properties
        assert "supported_model_kwargs" in properties


def test_sparse_completion_model_preserves_provider_capabilities():
    now = datetime.now(timezone.utc)
    source_model = SimpleNamespace(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="meta-llama/Llama-3.1-70B-Instruct",
        nickname="Llama 3.1",
        family=None,
        max_input_tokens=128000,
        max_output_tokens=4096,
        is_deprecated=False,
        nr_billion_parameters=70,
        hf_link=None,
        stability=None,
        hosting="self-hosted",
        open_source=True,
        description=None,
        deployment_name=None,
        org=None,
        vision=False,
        reasoning=False,
        supports_tool_calling=True,
        base_url="https://vllm.example.local/v1",
        litellm_model_name="vllm/meta-llama/Llama-3.1-70B-Instruct",
        model_kwargs_capabilities=None,
        provider_type="vllm",
    )

    sparse_model = CompletionModelAssembler.from_completion_model_to_sparse(
        source_model
    )

    assert sparse_model.provider_type == "vllm"
    assert sparse_model.litellm_model_name == "vllm/meta-llama/Llama-3.1-70B-Instruct"
    assert sparse_model.supported_model_kwargs.top_p.supported is True
    assert sparse_model.supported_model_kwargs.top_k.supported is True


def test_sparse_projection_preserves_admin_completion_model_provider_type():
    now = datetime.now(timezone.utc)
    admin_model = CompletionModel(
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="meta-llama/Llama-3.1-70B-Instruct",
        nickname="Llama 3.1",
        family=None,
        max_input_tokens=128000,
        max_output_tokens=4096,
        is_deprecated=False,
        nr_billion_parameters=70,
        hf_link=None,
        stability=None,
        hosting="self-hosted",
        open_source=True,
        description=None,
        deployment_name=None,
        org=None,
        vision=False,
        reasoning=False,
        supports_tool_calling=True,
        base_url=None,
        litellm_model_name=None,
        model_kwargs_capabilities=None,
        provider_type="vllm",
    )

    sparse_model = CompletionModelSparse.model_validate(admin_model)

    assert sparse_model.provider_type == "vllm"
    assert sparse_model.supported_model_kwargs.top_p.supported is True
    assert sparse_model.supported_model_kwargs.top_k.supported is True


def test_public_completion_model_preserves_litellm_capabilities():
    now = datetime.now(timezone.utc)
    source_model = CompletionModelDomain(
        user=SimpleNamespace(tenant=None, tenant_id=uuid4()),
        id=uuid4(),
        created_at=now,
        updated_at=now,
        name="mistral-large-latest",
        nickname="Mistral Large",
        family=None,
        max_input_tokens=128000,
        max_output_tokens=4096,
        is_deprecated=False,
        nr_billion_parameters=None,
        hf_link=None,
        stability=None,
        hosting=None,
        open_source=None,
        description=None,
        deployment_name=None,
        org=None,
        vision=False,
        reasoning=True,
        supports_tool_calling=True,
        base_url=None,
        litellm_model_name="mistral/mistral-large-latest",
        model_kwargs_capabilities={
            "reasoning_effort": {
                "supported": True,
                "control": "select",
                "options": ["low", "medium", "high"],
            }
        },
        is_org_enabled=True,
        is_org_default=False,
        security_classification=None,
        tenant_id=uuid4(),
        provider_id=uuid4(),
        provider_name="Mistral",
        provider_type="mistral",
        migrated_to_model_id=None,
    )

    public_model = CompletionModelAssembler().from_completion_model_to_model(
        source_model
    )

    assert public_model.litellm_model_name == "mistral/mistral-large-latest"
    assert public_model.provider_type == "mistral"
    assert public_model.supported_model_kwargs.reasoning_effort.supported is True
    assert public_model.supported_model_kwargs.top_p.supported is False


def test_previous_gemini_snapshot_cannot_offer_sampling_dropped_by_litellm():
    stored = snapshot_supported_model_kwargs(
        ["temperature", "top_p", "top_k", "reasoning_effort"], reasoning=True
    )
    model = _completion_model_sparse(
        name="gemini-3.5-flash-lite",
        provider_type="gemini",
        reasoning=True,
        model_kwargs_capabilities=stored,
    )
    supported = model.supported_model_kwargs
    saved = ModelKwargs(temperature=0.2, top_p=0.9, top_k=10, reasoning_effort="high")
    assert saved.filter_unsupported(supported) == ModelKwargs(reasoning_effort="high")
    assert stored.temperature.supported
    assert model.model_copy(
        update={"provider_type": "hosted_vllm"}
    ).supported_model_kwargs.temperature.supported


def test_new_mistral_levels_replace_discovery_but_keep_manual_choices():
    stored = snapshot_supported_model_kwargs(
        ["reasoning_effort"], reasoning=True, reasoning_effort_options=["none", "high"]
    )
    model = _completion_model_sparse(
        name="mistral-large-4",
        provider_type="mistral",
        reasoning=True,
        model_kwargs_capabilities=stored,
    )
    assert model.supported_model_kwargs.reasoning_effort.options == [
        "low",
        "medium",
        "high",
    ]
    stored.reasoning_effort.manual = True
    assert model.supported_model_kwargs.reasoning_effort.options == ["none", "high"]


@pytest.mark.parametrize(
    ("provider", "name", "level", "supported"),
    [
        ("vertex_ai", "gemini-3.1-flash-lite", "minimal", True),
        ("azure_ai", "claude-fable-5", "max", False),
    ],
)
def test_individual_reasoning_flags_refresh_automatic_levels_only(
    provider, name, level, supported
):
    stored = snapshot_supported_model_kwargs(
        ["reasoning_effort"], reasoning=True, reasoning_effort_options=["high", "max"]
    )
    model = _completion_model_sparse(
        name=name,
        provider_type=provider,
        reasoning=True,
        model_kwargs_capabilities=stored,
    )
    assert model.supported_model_kwargs.reasoning_effort.accepts(level) is supported
    stored.reasoning_effort.manual = True
    assert model.supported_model_kwargs.reasoning_effort.options == ["high", "max"]


def test_registry_limits_do_not_overwrite_ranges_manual_controls_or_private_models():
    stored = snapshot_supported_model_kwargs(
        ["temperature", "presence_penalty", "frequency_penalty"], reasoning=False
    )
    stored.temperature.maximum = 0.8
    stored.presence_penalty.manual = True
    model = _completion_model_sparse(
        name="anthropic.claude-haiku-4-5",
        provider_type="bedrock_mantle",
        model_kwargs_capabilities=stored,
    )
    effective = model.supported_model_kwargs
    assert not effective.frequency_penalty.supported
    assert effective.presence_penalty == stored.presence_penalty
    assert effective.temperature == stored.temperature
    assert not effective.top_p.supported
    private = model.model_copy(update={"name": "my-deployment"})
    assert private.supported_model_kwargs == stored
