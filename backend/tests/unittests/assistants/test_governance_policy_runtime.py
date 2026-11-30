import asyncio
import copy
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch
from uuid import uuid4

import pytest

from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.assistants.assistant_service import AssistantService
from eneo.assistants.assistant_update import AssistantUpdateCommand
from eneo.completion_models.domain.completion_model import (
    CompletionModel as DomainCompletionModel,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    ModelKwargCapability,
    SupportedModelKwargs,
)
from eneo.completion_models.domain.skill_activation import (
    SKILL_ACTIVATION_TOOL_NAME,
    ProviderToolCall,
)
from eneo.completion_models.domain.skill_context import SkillContextMeasurement
from eneo.governance_policy.domain.policy_resolver import EffectiveConfig
from eneo.main.exceptions import BadRequestException
from eneo.main.models import NOT_PROVIDED
from eneo.services.service import DatastoreResult
from eneo.sessions.session import SessionInDB
from eneo.skills.domain.personal_chat_skill_layers import plan_personal_chat_turn
from eneo.skills.domain.skill import (
    PersonalSkillLayerReason,
    PersonalSkillLayerStatus,
    ResolvedSkillBinding,
    SkillActivationEvidenceV2,
    SkillActivationMode,
    SkillBindingSource,
    SkillRuntimePolicy,
    SkillRuntimeResolution,
    SkillTurnPlan,
)
from eneo.tokens.token_utils import TokenCountSource
from tests.fixtures import TEST_MODEL_CHATGPT, TEST_MODEL_GPT4, TEST_USER


def _not_helper_role_repo():
    repo = AsyncMock()
    repo.exists_active_for_assistant.return_value = False
    return repo


def _not_helper_history_repo():
    repo = AsyncMock()
    repo.exists_for_assistant.return_value = False
    return repo


_RUNTIME_POLICY = SkillRuntimePolicy(
    selective_activation_enabled=False,
    max_attached_skills=100,
    context_share_percent=10,
    max_activations_per_turn=10,
)


def _empty_skill_service(*, holds_personal_skills: bool = True):
    service = AsyncMock()
    service.resolve_assistant_bindings_for_runtime.return_value = (
        SkillRuntimeResolution(eligible=(), blocked=())
    )
    service.create_turn_plan.side_effect = (
        lambda *, base_instructions, resolution: SkillTurnPlan.create(
            base_instructions=base_instructions,
            resolution=resolution,
            policy=_RUNTIME_POLICY,
        )
    )
    service.create_personal_chat_turn_plan.side_effect = (
        lambda **kwargs: plan_personal_chat_turn(
            **kwargs,
            policy=_RUNTIME_POLICY,
            holds_permission=holds_personal_skills,
        )
    )
    return service


def _service_with_effective_config(effective_config_service: AsyncMock):
    return AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(),
        assistant_template_service=AsyncMock(),
        session_service=AsyncMock(),
        actor_manager=MagicMock(),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )


async def _update_assistant(
    service: AssistantService,
    *,
    assistant_id,
    **fields: object,
):
    return await service.update_assistant(
        assistant_id=assistant_id,
        update=AssistantUpdateCommand.model_validate(fields),
    )


async def test_ask_uses_effective_model_for_session_metadata_and_response():
    assistant_id = uuid4()
    now = datetime.now(UTC)
    effective_model = DomainCompletionModel(
        tenant=TEST_USER.tenant,
        id=TEST_MODEL_GPT4.id,
        created_at=now,
        updated_at=now,
        nickname=TEST_MODEL_GPT4.nickname,
        name=TEST_MODEL_GPT4.name,
        max_input_tokens=TEST_MODEL_GPT4.max_input_tokens,
        max_output_tokens=TEST_MODEL_GPT4.max_output_tokens,
        vision=False,
        family="openai",
        hosting="usa",
        org="OpenAI",
        stability="stable",
        open_source=False,
        description=None,
        nr_billion_parameters=None,
        hf_link=None,
        is_deprecated=False,
        deployment_name=None,
        is_org_enabled=True,
        is_org_default=False,
        reasoning=True,
        model_kwargs_capabilities=SupportedModelKwargs(
            reasoning_effort=ModelKwargCapability(
                supported=True,
                control="select",
                options=["high"],
            )
        ),
        tenant_id=TEST_USER.tenant_id,
        provider_type="openai",
    )
    session = SessionInDB(
        id=uuid4(),
        name="hello",
        user_id=TEST_USER.id,
        questions=[],
    )
    response = MagicMock()
    datastore_result = DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[])

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.completion_model_kwargs = ModelKwargs()
    assistant.request_model_kwargs.side_effect = _sendable_stored_settings
    assistant.tool_assistants = []
    assistant.get_prompt_text.return_value = ""
    assistant.ask = AsyncMock(return_value=(response, datastore_result))

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.security_classification = None

    actor = MagicMock()
    actor.can_read_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = EffectiveConfig(
        models_enforced=True,
        available_models=[effective_model],
        locked_model=None,
        policy_default_model=effective_model,
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=True,
        inline_file_text=None,
        default_reasoning_effort="high",
        reasoning_effort_user_configurable=True,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )
    session_service = AsyncMock(
        create_session=AsyncMock(return_value=session),
        create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
        create_session_with_question_placeholder=AsyncMock(
            return_value=(session, uuid4(), None)
        ),
    )

    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=session_service,
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]

    result = await service.ask(question="hello", assistant_id=assistant_id)

    service._handle_response.assert_awaited_once()
    assert (
        service._handle_response.await_args.kwargs["completion_model"]
        is effective_model
    )
    assert result.completion_model.id == effective_model.id
    assert (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "completion_model"
        ]
        is effective_model
    )
    assert (
        assistant.ask.await_args.kwargs["completion_model_override"] is effective_model
    )
    assert (
        assistant.ask.await_args.kwargs["model_kwargs_override"].reasoning_effort
        == "high"
    )
    # The stored settings are filtered against the model the policy chose,
    # and the policy's effort replaces the stored one.
    assistant.request_model_kwargs.assert_called_once_with(
        effective_model, reasoning_effort="high"
    )
    assert assistant.ask.await_args.kwargs["prompt_override"] is None
    assert (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "skill_provenance"
        ]
        is None
    )
    effective_config_service.resolve_for.assert_awaited_once_with(
        assistant, space_is_personal=True
    )


async def test_ask_rejects_empty_model_policy_before_creating_history():
    assistant_id = uuid4()

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.tool_assistants = []

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.security_classification = None

    actor = MagicMock()
    actor.can_read_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=True,
        available_models=[],
        policy_default_model=None,
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )
    session_service = AsyncMock(
        create_session=AsyncMock(),
        create_question_placeholder=AsyncMock(),
    )

    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=session_service,
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )

    with pytest.raises(
        BadRequestException,
        match="Personal assistant governance policy has no allowed models",
    ):
        await service.ask(question="hello", assistant_id=assistant_id)

    session_service.create_session.assert_not_called()
    session_service.create_question_placeholder.assert_not_called()


async def test_ask_grants_policy_mcp_servers_to_personal_assistant():
    """GRANT semantics: a personal default assistant gets the policy's MCP
    servers at ask-time even though it has none attached on the entity."""
    assistant_id = uuid4()
    session = SessionInDB(
        id=uuid4(),
        name="hello",
        user_id=TEST_USER.id,
        questions=[],
    )
    response = MagicMock()
    datastore_result = DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[])
    policy_server = SimpleNamespace(id=uuid4(), name="Sundsvall.se", purpose=None)

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.tool_assistants = []
    assistant.mcp_servers = []  # nothing attached on the entity
    assistant.ask = AsyncMock(return_value=(response, datastore_result))

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.security_classification = None

    actor = MagicMock()
    actor.can_read_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        policy_default_model=None,
        mcp_enforced=True,
        available_mcp_servers=[policy_server],
        enabled_capabilities=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )

    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=AsyncMock(
            create_session=AsyncMock(return_value=session),
            create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
            create_session_with_question_placeholder=AsyncMock(
                return_value=(session, uuid4(), None)
            ),
        ),
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]

    await service.ask(question="hello", assistant_id=assistant_id)

    assistant.ask.assert_awaited_once()
    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == [policy_server]


def _sendable_stored_settings(
    model: object, *, reasoning_effort: object = NOT_PROVIDED
) -> ModelKwargs:
    """Stand-in for Assistant.request_model_kwargs with empty stored settings."""
    if reasoning_effort is NOT_PROVIDED:
        return ModelKwargs()
    return ModelKwargs.model_validate({"reasoning_effort": reasoning_effort})


@pytest.mark.parametrize(
    ("supports_tool_calling", "expected_inline"),
    [
        # Tool-calling model: the policy's URL-only mode applies.
        (True, False),
        # No tool calling: the model could not open a reference, so the text
        # is inlined after all despite the policy.
        (False, True),
    ],
)
async def test_ask_applies_governed_file_policy_to_personal_assistant(
    supports_tool_calling: bool, expected_inline: bool
):
    """The file policy replaces the entity's own inlining flag for the request,
    so every downstream reader (fit gate, files tool, completion) sees it."""
    assistant_id = uuid4()
    model = copy.copy(TEST_MODEL_CHATGPT)
    model.supports_tool_calling = supports_tool_calling
    session = SessionInDB(
        id=uuid4(),
        name="hello",
        user_id=TEST_USER.id,
        questions=[],
    )
    response = MagicMock()
    datastore_result = DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[])

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = model
    assistant.tool_assistants = []
    assistant.mcp_servers = []
    assistant.inline_file_text = True
    assistant.ask = AsyncMock(return_value=(response, datastore_result))

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.security_classification = None

    actor = MagicMock()
    actor.can_read_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        policy_default_model=None,
        mcp_enforced=False,
        available_mcp_servers=[],
        enabled_capabilities=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=False,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )

    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=AsyncMock(
            create_session=AsyncMock(return_value=session),
            create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
            create_session_with_question_placeholder=AsyncMock(
                return_value=(session, uuid4(), None)
            ),
        ),
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]

    await service.ask(question="hello", assistant_id=assistant_id)

    assistant.ask.assert_awaited_once()
    assert assistant.inline_file_text is expected_inline


async def test_ask_respects_disabled_mcp_server_ids():
    """A per-request opt-out narrows the effective MCP set (here the granted
    policy servers) by the servers the user switched off in the composer."""
    assistant_id = uuid4()
    session = SessionInDB(id=uuid4(), name="hello", user_id=TEST_USER.id, questions=[])
    response = MagicMock()
    datastore_result = DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[])
    server_a = SimpleNamespace(id=uuid4(), name="Sundsvall.se", purpose=None)
    server_b = SimpleNamespace(id=uuid4(), name="Confluence", purpose=None)

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.tool_assistants = []
    assistant.mcp_servers = []
    assistant.ask = AsyncMock(return_value=(response, datastore_result))

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.security_classification = None
    # Kills the mutant that asks the space's own list for a policy grant: the
    # policy is what gives these servers to the personal assistant.
    space.is_mcp_server_in_space.return_value = False

    actor = MagicMock()
    actor.can_read_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        policy_default_model=None,
        mcp_enforced=True,
        available_mcp_servers=[server_a, server_b],
        enabled_capabilities=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )

    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=AsyncMock(
            create_session=AsyncMock(return_value=session),
            create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
            create_session_with_question_placeholder=AsyncMock(
                return_value=(session, uuid4(), None)
            ),
        ),
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]

    await service.ask(
        question="hello",
        assistant_id=assistant_id,
        disabled_mcp_server_ids=[server_a.id],
    )

    assistant.ask.assert_awaited_once()
    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == [server_b]


async def test_ask_skips_a_server_the_space_no_longer_has():
    # Kills the mutant that asks the space only when an assistant is saved: a
    # server a space admin removed stayed callable for assistants that had it.
    service, assistant, _ = _runtime_service(
        personal_default=False, skill_service=_empty_skill_service()
    )
    kept = SimpleNamespace(id=uuid4(), name="kept", purpose=None)
    removed = SimpleNamespace(id=uuid4(), name="removed", purpose=None)
    assistant.mcp_servers = [kept, removed]
    space = service.space_repo.get_space_by_assistant.return_value
    space.security_classification = None
    space.is_mcp_server_in_space.side_effect = lambda server_id: server_id == kept.id

    await service.ask(question="hello", assistant_id=assistant.id)

    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == [kept]


async def test_ask_asks_the_space_when_a_policy_does_not_govern_mcp():
    # Kills the mutant that lets ANY policy grant every server: only a policy
    # that enforces MCP replaces the space's own list.
    service, assistant, _ = _runtime_service(
        personal_default=True,
        skill_service=_empty_skill_service(),
        effective_config=SimpleNamespace(
            models_enforced=False,
            available_models=[],
            policy_default_model=None,
            mcp_enforced=False,
            available_mcp_servers=[],
            enabled_capabilities=[],
            prompt_enforced=False,
            enforced_prompt_text=None,
            reasoning_policy_configured=False,
            inline_file_text=None,
            governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
        ),
    )
    kept = SimpleNamespace(id=uuid4(), name="kept", purpose=None)
    removed = SimpleNamespace(id=uuid4(), name="removed", purpose=None)
    assistant.mcp_servers = [kept, removed]
    space = service.space_repo.get_space_by_assistant.return_value
    space.security_classification = None
    space.is_mcp_server_in_space.side_effect = lambda server_id: server_id == kept.id

    await service.ask(question="hello", assistant_id=assistant.id)

    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == [kept]


async def test_ask_skips_a_removed_server_when_a_capability_is_requested(monkeypatch):
    # Kills the mutant that resolves capabilities without the space: that path
    # replaces the server list, so the removed server came back with web search.
    monkeypatch.setattr(
        "eneo.mcp_servers.application.capability_resolver.active_capability_providers",
        AsyncMock(return_value=[]),
    )
    service, assistant, _ = _runtime_service(
        personal_default=False, skill_service=_empty_skill_service()
    )
    kept = SimpleNamespace(id=uuid4(), name="kept", purpose=None)
    removed = SimpleNamespace(id=uuid4(), name="removed", purpose=None)
    assistant.mcp_servers = [kept, removed]
    assistant.enabled_capabilities = ["web_search"]
    space = service.space_repo.get_space_by_assistant.return_value
    space.security_classification = None
    space.enabled_capabilities = ["web_search"]
    space.is_mcp_server_in_space.side_effect = lambda server_id: server_id == kept.id

    await service.ask(question="hello", assistant_id=assistant.id)

    assert assistant.ask.await_args.kwargs["mcp_servers_override"] == [kept]


async def test_update_guard_rejects_disallowed_model_on_personal_default_assistant():
    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=True,
        available_models=[TEST_MODEL_GPT4],
        mcp_enforced=False,
        available_mcp_servers=[],
    )
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = True
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
    )

    with pytest.raises(
        BadRequestException,
        match="Model not allowed by personal assistant governance policy",
    ):
        await service._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=uuid4(),
            mcp_server_ids=None,
        )


def _personal_default_update_subject(effective_config):
    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = effective_config
    service = _service_with_effective_config(effective_config_service)

    assistant = MagicMock()
    assistant.hidden = False
    assistant.id = uuid4()
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.integration_knowledge_list = []
    assistant.get_prompt_text.return_value = ""

    space = MagicMock()
    space.is_personal.return_value = True
    space.default_assistant = assistant
    space.get_assistant.return_value = assistant
    space.is_completion_model_available.return_value = True
    space.is_completion_model_in_space.return_value = True
    service.space_repo.get_space_by_assistant.return_value = space
    service.space_repo.one.return_value = space

    actor = MagicMock()
    actor.can_edit_default_assistant.return_value = True
    actor.can_edit_assistants.return_value = False
    service.actor_manager.get_space_actor_from_space.return_value = actor

    return service, effective_config_service, assistant, space


async def test_update_assistant_omitted_model_is_not_a_model_change():
    """An omitted completion model must not be read as a model update."""
    service, effective_config_service, assistant, _ = _personal_default_update_subject(
        EffectiveConfig(
            models_enforced=True,
            available_models=[TEST_MODEL_GPT4],
            locked_model=None,
            policy_default_model=None,
            mcp_enforced=False,
            available_mcp_servers=[],
            prompt_enforced=False,
            enforced_prompt_text=None,
        )
    )

    await _update_assistant(service, assistant_id=assistant.id)

    assistant.update.assert_called_once()
    assert assistant.update.call_args.kwargs["completion_model"] is NOT_PROVIDED
    effective_config_service.resolve_for.assert_awaited_once_with(
        assistant, space_is_personal=True
    )


async def test_update_assistant_allows_allowed_model_change():
    service, effective_config_service, assistant, space = (
        _personal_default_update_subject(
            EffectiveConfig(
                models_enforced=True,
                available_models=[TEST_MODEL_GPT4],
                locked_model=None,
                policy_default_model=None,
                mcp_enforced=False,
                available_mcp_servers=[],
                prompt_enforced=False,
                enforced_prompt_text=None,
                governance_skill_resolution=SkillRuntimeResolution(
                    eligible=(), blocked=()
                ),
            )
        )
    )
    space.get_completion_model.return_value = TEST_MODEL_GPT4

    await _update_assistant(
        service,
        assistant_id=assistant.id,
        completion_model_id=TEST_MODEL_GPT4.id,
    )

    assistant.update.assert_called_once()
    assert assistant.update.call_args.kwargs["completion_model"] is TEST_MODEL_GPT4
    assert effective_config_service.resolve_for.await_args_list == [
        call(assistant, space_is_personal=True),
        call(assistant, space_is_personal=True),
    ]


async def test_update_assistant_rejects_disallowed_model_change():
    """A real requested model change must still be governed."""
    disallowed_model_id = uuid4()
    service, effective_config_service, assistant, _ = _personal_default_update_subject(
        EffectiveConfig(
            models_enforced=True,
            available_models=[TEST_MODEL_GPT4],
            locked_model=None,
            policy_default_model=None,
            mcp_enforced=False,
            available_mcp_servers=[],
            prompt_enforced=False,
            enforced_prompt_text=None,
            governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
        )
    )

    with pytest.raises(
        BadRequestException,
        match="Model not allowed by personal assistant governance policy",
    ):
        await _update_assistant(
            service,
            assistant_id=assistant.id,
            completion_model_id=disallowed_model_id,
        )

    assistant.update.assert_not_called()
    assert effective_config_service.resolve_for.await_args_list == [
        call(assistant, space_is_personal=True),
        call(assistant, space_is_personal=True),
    ]


async def test_update_assistant_explicit_none_clears_model():
    """Explicit None clears the model and validates the resulting runtime."""
    service, effective_config_service, assistant, _ = _personal_default_update_subject(
        EffectiveConfig(
            models_enforced=True,
            available_models=[TEST_MODEL_GPT4],
            locked_model=None,
            policy_default_model=None,
            mcp_enforced=False,
            available_mcp_servers=[],
            prompt_enforced=False,
            enforced_prompt_text=None,
            governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
        )
    )

    await _update_assistant(
        service,
        assistant_id=assistant.id,
        completion_model_id=None,
    )

    assistant.update.assert_called_once()
    assert assistant.update.call_args.kwargs["completion_model"] is None
    assert effective_config_service.resolve_for.await_args_list == [
        call(assistant, space_is_personal=True),
        call(assistant, space_is_personal=True),
    ]


async def test_update_guard_rejects_prompt_change_when_prompt_enforced():
    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=True,
    )
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = True
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
    )

    with pytest.raises(
        BadRequestException,
        match="Prompt is locked by personal assistant governance policy",
    ):
        await service._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=None,
            mcp_server_ids=None,
            prompt_changing=True,
        )


async def test_update_guard_ignores_non_personal_default_assistant():
    effective_config_service = AsyncMock()
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = False
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
    )

    await service._ensure_governance_policy_allows_update(
        space=space,
        assistant=assistant,
        completion_model_id=uuid4(),
        mcp_server_ids=None,
    )

    effective_config_service.resolve_for.assert_not_called()


async def test_update_guard_grandfathers_already_attached_mcp_server():
    """Tightening the MCP whitelist must not block re-saving an assistant that
    still references a now-disallowed server it already had."""
    allowed = SimpleNamespace(id=uuid4())
    already_attached = SimpleNamespace(id=uuid4())  # no longer in the whitelist

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=True,
        available_mcp_servers=[allowed],
    )
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = True
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
        mcp_servers=[already_attached],
    )

    # Keeping the grandfathered server (plus an allowed one) must not raise.
    await service._ensure_governance_policy_allows_update(
        space=space,
        assistant=assistant,
        completion_model_id=None,
        mcp_server_ids=[already_attached.id, allowed.id],
    )


async def test_update_guard_reuses_passed_effective_config_without_reresolving():
    """update_assistant resolves the effective config once (to also decide
    whether to skip the space-assignment check) and passes it in. The guard must
    reuse that config instead of issuing a second policy round-trip."""
    allowed = SimpleNamespace(id=uuid4())
    pre_resolved = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=True,
        available_mcp_servers=[allowed],
    )

    effective_config_service = AsyncMock()
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = True
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
        mcp_servers=[],
    )

    await service._ensure_governance_policy_allows_update(
        space=space,
        assistant=assistant,
        completion_model_id=None,
        mcp_server_ids=[allowed.id],
        effective_config=pre_resolved,
    )

    effective_config_service.resolve_for.assert_not_called()


async def test_update_guard_rejects_newly_added_disallowed_mcp_server():
    allowed = SimpleNamespace(id=uuid4())

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=True,
        available_mcp_servers=[allowed],
    )
    service = _service_with_effective_config(effective_config_service)

    space = MagicMock()
    space.is_personal.return_value = True
    assistant = SimpleNamespace(
        is_default=True,
        completion_model=TEST_MODEL_CHATGPT,
        mcp_servers=[],  # nothing attached → the new server is not grandfathered
    )

    with pytest.raises(
        BadRequestException,
        match="MCP servers not allowed by personal assistant governance policy",
    ):
        await service._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=None,
            mcp_server_ids=[uuid4()],
        )


def _service_with_actor(actor, effective_config_service=None):
    service = _service_with_effective_config(effective_config_service or AsyncMock())
    service.actor_manager = MagicMock()
    service.actor_manager.get_space_actor_from_space.return_value = actor
    return service


def _personal_default_space(assistant):
    space = MagicMock()
    space.is_personal.return_value = True
    space.default_assistant = assistant
    space.get_assistant.return_value = assistant
    return space


async def test_get_assistant_with_effective_config_enforces_read_auth():
    # Preflight is reachable with an arbitrary assistant_id; it must not return
    # an assistant the caller cannot read.
    from eneo.main.exceptions import UnauthorizedException

    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.is_default = False
    assistant.completion_model = TEST_MODEL_CHATGPT

    space = MagicMock()
    space.is_personal.return_value = False
    space.default_assistant = None
    space.get_assistant.return_value = assistant

    actor = MagicMock()
    actor.can_read_assistant.return_value = False
    actor.can_read_default_assistant.return_value = False

    service = _service_with_actor(actor)
    service.space_repo = AsyncMock()
    service.space_repo.get_space_by_assistant = AsyncMock(return_value=space)

    with pytest.raises(UnauthorizedException):
        await service.get_assistant_with_effective_config(assistant.id)


async def test_get_assistant_with_effective_config_allows_personal_default_for_baseline_user():
    # A PERSONAL_CHAT-only user (no ASSISTANTS permission) can read their own
    # personal default assistant via the carve-out.
    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = uuid4()
    assistant.is_default = True
    assistant.completion_model = TEST_MODEL_CHATGPT

    space = _personal_default_space(assistant)

    actor = MagicMock()
    actor.can_read_assistants.return_value = False
    actor.can_read_default_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for = AsyncMock(
        return_value=SimpleNamespace(
            models_enforced=False,
            available_models=[],
            default_model=None,
            locked_model=None,
        )
    )

    service = _service_with_actor(actor, effective_config_service)
    service.space_repo = AsyncMock()
    service.space_repo.get_space_by_assistant = AsyncMock(return_value=space)

    resolved, _, effective_config = await service.get_assistant_with_effective_config(
        assistant.id
    )
    assert resolved is assistant
    assert effective_config is effective_config_service.resolve_for.return_value


# The test Assistant's space; own Skills live there.
_SPACE_ID = uuid4()


def _resolved_skill(
    *,
    position: int = 0,
    name: str = "Payroll",
    activation_mode: SkillActivationMode = SkillActivationMode.ALWAYS,
):
    return ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=_SPACE_ID,
        slug=name.lower(),
        revision_number=3,
        current_revision_number=3,
        display_name=name,
        instructions=f"Instructions for {name}",
        content_digest="a" * 64,
        position=position,
        source=SkillBindingSource.SPACE,
        activation_mode=activation_mode,
    )


def _skill_service_with_resolution(
    *,
    eligible: tuple[ResolvedSkillBinding, ...] = (),
    blocked: tuple[ResolvedSkillBinding, ...] = (),
):
    service = _empty_skill_service()
    service.resolve_assistant_bindings_for_runtime.return_value = (
        SkillRuntimeResolution(eligible=eligible, blocked=blocked)
    )
    return service


def _runtime_service(
    *,
    personal_default: bool,
    skill_service: AsyncMock,
    effective_config: SimpleNamespace | None = None,
):
    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = uuid4()
    assistant.space_id = _SPACE_ID
    assistant.name = "Assistant"
    assistant.description = None
    assistant.is_default = personal_default
    assistant.completion_model = TEST_MODEL_CHATGPT
    assistant.tool_assistants = []
    assistant.mcp_servers = []
    assistant.attachments = []
    assistant.get_prompt_text.return_value = "Stored base"
    assistant.ask = AsyncMock(
        return_value=(
            MagicMock(),
            DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[]),
        )
    )

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = personal_default
    space.default_assistant = assistant if personal_default else None

    actor = MagicMock()
    actor.can_read_assistant.return_value = True
    actor.can_read_default_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = effective_config
    session = SessionInDB(
        id=uuid4(),
        name="hello",
        user_id=TEST_USER.id,
        questions=[],
    )
    session_service = AsyncMock(
        create_session=AsyncMock(return_value=session),
        create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
        create_session_with_question_placeholder=AsyncMock(
            return_value=(session, uuid4(), None)
        ),
        get_session_by_uuid=AsyncMock(return_value=session),
    )
    service = _service_with_effective_config(effective_config_service)
    service.skill_service = skill_service
    service.space_repo.get_space_by_assistant.return_value = space
    service.actor_manager.get_space_actor_from_space.return_value = actor
    service.file_service.get_files_by_ids.return_value = []
    service.session_service = session_service
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]
    return service, assistant, session_service


async def test_ordinary_assistant_uses_composed_prompt_and_persists_provenance():
    binding = _resolved_skill()
    skill_service = _skill_service_with_resolution(eligible=(binding,))
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=skill_service,
    )

    await service.ask(question="hello", assistant_id=assistant.id)

    prompt_override = assistant.ask.await_args.kwargs["prompt_override"]
    assert prompt_override.startswith("Stored base\n\n")
    assert "Instructions for Payroll" in prompt_override
    placeholder = (
        session_service.create_session_with_question_placeholder.await_args.kwargs
    )
    assert placeholder["skill_provenance"][0].skill_revision_id == (
        binding.skill_revision_id
    )
    activation = placeholder["skill_activation"]
    assert activation.effective_mode == "always_only"
    assert activation.available[0].skill_revision_id == binding.skill_revision_id
    assert activation.initially_active == ("skill-1",)
    assert activation.selected_model_id == TEST_MODEL_CHATGPT.id
    assert activation.selected_model_route == TEST_MODEL_CHATGPT.get_model_route()


async def test_skill_measurement_and_evidence_use_the_provider_route():
    binding = _resolved_skill()
    skill_service = _skill_service_with_resolution(eligible=(binding,))
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=skill_service,
    )
    assistant.completion_model = TEST_MODEL_CHATGPT.model_copy(
        update={"provider_type": "azure"}
    )
    expected_route = f"azure/{TEST_MODEL_CHATGPT.name}"

    with patch(
        "eneo.completion_models.domain.skill_activation.measure_skill_context",
        return_value=SkillContextMeasurement(
            tokens=12,
            limit=100,
            source=TokenCountSource.LITELLM,
        ),
    ) as measure:
        await service.ask(question="hello", assistant_id=assistant.id)

    assert measure.call_args.kwargs["model_name"] == expected_route
    placeholder = (
        session_service.create_session_with_question_placeholder.await_args.kwargs
    )
    assert placeholder["skill_activation"].selected_model_route == expected_route


async def test_provider_failure_persists_activation_that_happened_before_error():
    binding = _resolved_skill(activation_mode=SkillActivationMode.ON_DEMAND)
    skill_service = _skill_service_with_resolution(eligible=(binding,))
    skill_service.create_turn_plan.side_effect = (
        lambda *, base_instructions, resolution: SkillTurnPlan.create(
            base_instructions=base_instructions,
            resolution=resolution,
            policy=SkillRuntimePolicy(
                selective_activation_enabled=True,
                max_attached_skills=100,
                context_share_percent=100,
                max_activations_per_turn=3,
            ),
        )
    )
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=skill_service,
    )
    assistant.completion_model = TEST_MODEL_CHATGPT.model_copy(
        update={"supports_tool_calling": True}
    )

    async def activate_then_fail(**kwargs):
        runtime = kwargs["skill_runtime"]
        runtime.apply_provider_tool_calls(
            calls=(
                ProviderToolCall(
                    call_id="activation-1",
                    name=SKILL_ACTIVATION_TOOL_NAME,
                    arguments='{"skill_key":"skill-1"}',
                ),
            ),
            messages=[{"role": "system", "content": runtime.prompt}],
        )
        raise RuntimeError("provider failed")

    assistant.ask.side_effect = activate_then_fail

    with (
        patch(
            "eneo.sessions.session_service.persist_final_skill_runtime_state",
            AsyncMock(),
        ) as persist_final_state,
        pytest.raises(RuntimeError, match="provider failed"),
    ):
        await service.ask(question="hello", assistant_id=assistant.id)

    state = persist_final_state.await_args.kwargs
    assert state["tenant_id"] == TEST_USER.tenant_id
    assert state["skill_activation"].accepted == ("skill-1",)
    assert state["skill_activation"].activation_rounds == 1
    assert state["skill_provenance"][0].skill_revision_id == (binding.skill_revision_id)
    session_service.update_question_skill_runtime_state.assert_not_awaited()


async def test_evidence_write_failure_does_not_mask_provider_failure():
    binding = _resolved_skill(activation_mode=SkillActivationMode.ON_DEMAND)
    skill_service = _skill_service_with_resolution(eligible=(binding,))
    skill_service.create_turn_plan.side_effect = (
        lambda *, base_instructions, resolution: SkillTurnPlan.create(
            base_instructions=base_instructions,
            resolution=resolution,
            policy=SkillRuntimePolicy(
                selective_activation_enabled=True,
                max_attached_skills=100,
                context_share_percent=100,
                max_activations_per_turn=3,
            ),
        )
    )
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=skill_service,
    )
    assistant.completion_model = TEST_MODEL_CHATGPT.model_copy(
        update={"supports_tool_calling": True}
    )

    async def activate_then_fail(**kwargs):
        runtime = kwargs["skill_runtime"]
        runtime.apply_provider_tool_calls(
            calls=(
                ProviderToolCall(
                    call_id="activation-1",
                    name=SKILL_ACTIVATION_TOOL_NAME,
                    arguments='{"skill_key":"skill-1"}',
                ),
            ),
            messages=[{"role": "system", "content": runtime.prompt}],
        )
        raise RuntimeError("provider failed")

    assistant.ask.side_effect = activate_then_fail

    with (
        patch(
            "eneo.sessions.session_service.persist_final_skill_runtime_state",
            AsyncMock(side_effect=RuntimeError("evidence write failed")),
        ),
        pytest.raises(RuntimeError, match="provider failed"),
    ):
        await service.ask(question="hello", assistant_id=assistant.id)


async def test_existing_session_persists_composed_skill_provenance():
    binding = _resolved_skill()
    skill_service = _skill_service_with_resolution(eligible=(binding,))
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=skill_service,
    )
    existing_session = session_service.get_session_by_uuid.return_value

    await service.ask(
        question="hello",
        assistant_id=assistant.id,
        session_id=existing_session.id,
    )

    session_service.create_session_with_question_placeholder.assert_not_awaited()
    placeholder = session_service.create_question_placeholder.await_args.kwargs
    assert placeholder["skill_provenance"][0].skill_revision_id == (
        binding.skill_revision_id
    )
    assert placeholder["skill_activation"].available[0].skill_revision_id == (
        binding.skill_revision_id
    )


async def test_zero_skill_turn_persists_honest_empty_evidence():
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=_empty_skill_service(),
    )

    await service.ask(question="hello", assistant_id=assistant.id)

    placeholder = (
        session_service.create_session_with_question_placeholder.await_args.kwargs
    )
    activation = placeholder["skill_activation"]
    assert placeholder["skill_provenance"] is None
    assert activation.available == ()
    assert activation.blocked == ()
    assert activation.initially_active == ()
    assert activation.skill_context_tokens == 0


@pytest.mark.parametrize(
    ("failure_stage", "error_type"),
    [
        ("provider", RuntimeError),
        ("provider", TimeoutError),
        ("response", RuntimeError),
        ("response", asyncio.CancelledError),
    ],
)
async def test_frozen_evidence_is_persisted_before_runtime_failure_or_disconnect(
    failure_stage: str,
    error_type: type[BaseException],
):
    binding = _resolved_skill()
    service, assistant, session_service = _runtime_service(
        personal_default=False,
        skill_service=_skill_service_with_resolution(eligible=(binding,)),
    )
    if failure_stage == "provider":
        assistant.ask.side_effect = error_type()
    else:
        service._handle_response.side_effect = error_type()

    with pytest.raises(error_type):
        await service.ask(
            question="hello",
            assistant_id=assistant.id,
            stream=failure_stage == "response",
        )

    placeholder = (
        session_service.create_session_with_question_placeholder.await_args.kwargs
    )
    activation = placeholder["skill_activation"]
    assert activation.available[0].skill_revision_id == binding.skill_revision_id
    assert activation.initially_active == ("skill-1",)


def _personal_chat_config(*organisation: ResolvedSkillBinding) -> SimpleNamespace:
    return SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(
            eligible=organisation, blocked=()
        ),
    )


async def test_personal_chat_runs_own_skills_after_organisation_skills():
    organisation = replace(
        _resolved_skill(name="Klarsprak"), source=SkillBindingSource.ORGANIZATION
    )
    own = _resolved_skill(name="Svar")
    skill_service = _skill_service_with_resolution(eligible=(own,))
    service, assistant, session_service = _runtime_service(
        personal_default=True,
        skill_service=skill_service,
        effective_config=_personal_chat_config(organisation),
    )

    await service.ask(question="hello", assistant_id=assistant.id)

    prompt = assistant.ask.await_args.kwargs["prompt_override"]
    assert prompt.index("Instructions for Klarsprak") < prompt.index(
        "Instructions for Svar"
    )
    activation = (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "skill_activation"
        ]
    )
    assert isinstance(activation, SkillActivationEvidenceV2)
    assert activation.personal_layer.status is PersonalSkillLayerStatus.APPLIED
    assert [r.skill_id for r in activation.personal_layer.references] == [own.skill_id]


async def test_personal_chat_without_personal_skills_runs_organisation_skills_only():
    own = _resolved_skill(name="Svar")
    skill_service = _empty_skill_service(holds_personal_skills=False)
    skill_service.resolve_assistant_bindings_for_runtime.return_value = (
        SkillRuntimeResolution(eligible=(own,), blocked=())
    )
    service, assistant, session_service = _runtime_service(
        personal_default=True,
        skill_service=skill_service,
        effective_config=_personal_chat_config(),
    )

    await service.ask(question="hello", assistant_id=assistant.id)

    # With no organisation Skills and the own layer suspended, nothing is
    # composed and the stored base prompt is used unchanged.
    prompt = assistant.ask.await_args.kwargs["prompt_override"] or ""
    assert "Instructions for Svar" not in prompt
    activation = (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "skill_activation"
        ]
    )
    assert isinstance(activation, SkillActivationEvidenceV2)
    assert activation.personal_layer.reason is (
        PersonalSkillLayerReason.PERMISSION_MISSING
    )
    assert activation.available == ()


@pytest.mark.parametrize("origin", ["organisation", "another_space"])
async def test_personal_chat_refuses_stored_skills_from_outside_its_space(origin: str):
    """Only the person's own personal-space Skills may run in the own layer,
    whatever wrote the binding (docs/adr/personal-chat-skill-layers.md, 4)."""
    own = _resolved_skill(name="Svar")
    stray = (
        replace(own, source=SkillBindingSource.ORGANIZATION)
        if origin == "organisation"
        else replace(own, skill_space_id=uuid4())
    )
    service, assistant, _ = _runtime_service(
        personal_default=True,
        skill_service=_skill_service_with_resolution(eligible=(stray,)),
        effective_config=_personal_chat_config(),
    )

    with pytest.raises(BadRequestException):
        await service.ask(question="hello", assistant_id=assistant.id)


async def test_personal_chat_preflight_counts_blocked_own_skills_without_failing():
    skill_service = _skill_service_with_resolution(blocked=(_resolved_skill(),))
    service, assistant, _ = _runtime_service(
        personal_default=True,
        skill_service=skill_service,
        effective_config=_personal_chat_config(),
    )

    baseline = await service.get_preflight_baseline(
        await service.get_preflight_target(assistant.id)
    )

    assert baseline.skill_context_tokens >= 0


async def test_personal_chat_preflight_measures_what_the_turn_runs():
    """Preflight and the turn agree on Skill context, applied or suspended."""
    organisation = replace(
        _resolved_skill(name="Klarsprak"), source=SkillBindingSource.ORGANIZATION
    )
    own = _resolved_skill(name="Svar")
    measured = {}
    for holds_personal_skills in (True, False):
        skill_service = _empty_skill_service(
            holds_personal_skills=holds_personal_skills
        )
        skill_service.resolve_assistant_bindings_for_runtime.return_value = (
            SkillRuntimeResolution(eligible=(own,), blocked=())
        )
        service, assistant, session_service = _runtime_service(
            personal_default=True,
            skill_service=skill_service,
            effective_config=_personal_chat_config(organisation),
        )

        baseline = await service.get_preflight_baseline(
            await service.get_preflight_target(assistant.id)
        )
        await service.ask(question="hello", assistant_id=assistant.id)

        activation = (
            session_service.create_session_with_question_placeholder.await_args.kwargs[
                "skill_activation"
            ]
        )
        assert baseline.skill_context_tokens == activation.skill_context_tokens
        measured[activation.personal_layer.status] = activation.skill_context_tokens

    applied = measured[PersonalSkillLayerStatus.APPLIED]
    suspended = measured[PersonalSkillLayerStatus.SUSPENDED]
    assert applied > suspended > 0


async def test_governance_skill_composes_after_enforced_prompt():
    binding = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=uuid4(),
        slug="payroll",
        revision_number=4,
        current_revision_number=4,
        display_name="Payroll",
        instructions="Use the approved payroll rules.",
        content_digest="b" * 64,
        position=0,
        source=SkillBindingSource.ORGANIZATION,
    )
    blocked = _resolved_skill(position=1, name="Incident")
    skill_service = _empty_skill_service()
    effective_config = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=True,
        enforced_prompt_text="Enforced tenant base",
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(
            eligible=(binding,),
            blocked=(blocked,),
        ),
    )
    service, assistant, session_service = _runtime_service(
        personal_default=True,
        skill_service=skill_service,
        effective_config=effective_config,
    )

    await service.ask(question="hello", assistant_id=assistant.id)

    prompt_override = assistant.ask.await_args.kwargs["prompt_override"]
    assert prompt_override.startswith("Enforced tenant base\n\n")
    assert "Use the approved payroll rules." in prompt_override
    assert "Stored base" not in prompt_override
    provenance = (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "skill_provenance"
        ]
    )
    assert provenance[0].skill_revision_id == binding.skill_revision_id
    activation = (
        session_service.create_session_with_question_placeholder.await_args.kwargs[
            "skill_activation"
        ]
    )
    assert activation.available[0].skill_revision_id == binding.skill_revision_id
    assert activation.blocked[0].skill_revision_id == blocked.skill_revision_id
    assert "Instructions for Incident" not in activation.model_dump_json()


async def test_governance_prompt_rechecks_persistent_baseline_on_plain_turn():
    skill_service = _empty_skill_service()
    effective_config = SimpleNamespace(
        models_enforced=False,
        available_models=[],
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=True,
        enforced_prompt_text="Enforced tenant base",
        reasoning_policy_configured=False,
        inline_file_text=None,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )
    service, assistant, _ = _runtime_service(
        personal_default=True,
        skill_service=skill_service,
        effective_config=effective_config,
    )
    service._assert_message_attachments_fit = AsyncMock()

    await service.ask(question="hello", assistant_id=assistant.id)

    assert (
        service._assert_message_attachments_fit.await_args.kwargs[
            "validate_persistent_baseline"
        ]
        is True
    )


async def test_ask_checks_space_with_policy_default_when_assistant_has_no_model():
    """A personal default assistant with no stored model must not be rejected
    before the policy default is resolved (the frontend already shows that
    model as selected)."""
    assistant_id = uuid4()
    now = datetime.now(UTC)
    effective_model = DomainCompletionModel(
        tenant=TEST_USER.tenant,
        id=TEST_MODEL_GPT4.id,
        created_at=now,
        updated_at=now,
        nickname=TEST_MODEL_GPT4.nickname,
        name=TEST_MODEL_GPT4.name,
        max_input_tokens=TEST_MODEL_GPT4.max_input_tokens,
        max_output_tokens=TEST_MODEL_GPT4.max_output_tokens,
        vision=False,
        family="openai",
        hosting="usa",
        org="OpenAI",
        stability="stable",
        open_source=False,
        description=None,
        nr_billion_parameters=None,
        hf_link=None,
        is_deprecated=False,
        deployment_name=None,
        is_org_enabled=True,
        is_org_default=False,
        reasoning=False,
        tenant_id=TEST_USER.tenant_id,
        provider_type="openai",
    )
    session = SessionInDB(id=uuid4(), name="hello", user_id=TEST_USER.id, questions=[])
    assistant = MagicMock()
    assistant.hidden = False
    assistant.specialists = []
    assistant.id = assistant_id
    assistant.name = "Personal assistant"
    assistant.description = None
    assistant.is_default = True
    assistant.completion_model = None
    assistant.completion_model_kwargs = ModelKwargs()
    assistant.request_model_kwargs.side_effect = _sendable_stored_settings
    assistant.tool_assistants = []
    assistant.ask = AsyncMock(
        return_value=(
            MagicMock(),
            DatastoreResult(chunks=[], no_duplicate_chunks=[], info_blobs=[]),
        )
    )

    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.return_value = None
    space.is_personal.return_value = True
    space.default_assistant = assistant
    space.security_classification = None

    actor = MagicMock()
    actor.can_read_default_assistant.return_value = True

    effective_config_service = AsyncMock()
    effective_config_service.resolve_for.return_value = EffectiveConfig(
        models_enforced=True,
        available_models=[effective_model],
        locked_model=None,
        policy_default_model=effective_model,
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=False,
        inline_file_text=None,
        default_reasoning_effort=None,
        reasoning_effort_user_configurable=False,
        governance_skill_resolution=SkillRuntimeResolution(eligible=(), blocked=()),
    )
    session_service = AsyncMock(
        create_session=AsyncMock(return_value=session),
        create_question_placeholder=AsyncMock(return_value=(uuid4(), None)),
        create_session_with_question_placeholder=AsyncMock(
            return_value=(session, uuid4(), None)
        ),
    )
    service = AssistantService(
        repo=AsyncMock(),
        space_repo=AsyncMock(get_space_by_assistant=AsyncMock(return_value=space)),
        user=TEST_USER,
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=MagicMock(),
        prompt_service=AsyncMock(),
        file_service=AsyncMock(get_files_by_ids=AsyncMock(return_value=[])),
        assistant_template_service=AsyncMock(),
        session_service=session_service,
        actor_manager=MagicMock(
            get_space_actor_from_space=MagicMock(return_value=actor)
        ),
        integration_knowledge_repo=AsyncMock(),
        completion_service=AsyncMock(),
        references_service=AsyncMock(),
        icon_repo=AsyncMock(),
        org_space_assistant_role_repo=_not_helper_role_repo(),
        help_assistant_assignment_history_repo=_not_helper_history_repo(),
        skill_service=_empty_skill_service(),
        api_key_scope_revoker=AsyncMock(),
        effective_config_service=effective_config_service,
    )
    service._handle_response = AsyncMock(return_value="answer")  # type: ignore[method-assign]

    await service.ask(question="hello", assistant_id=assistant_id)

    space.can_ask_assistant.assert_called_once_with(
        assistant=assistant, completion_model=effective_model
    )
