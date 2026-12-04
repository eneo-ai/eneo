from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from eneo.actors.actors.space_actor import SpaceActor, SpaceRole
from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.assistants.api.assistant_models import (
    AssistantBase,
    AssistantCreatePublic,
    KnowledgeMode,
)
from eneo.assistants.assistant import Assistant, AssistantOrigin
from eneo.assistants.assistant_service import AssistantService
from eneo.assistants.assistant_update import (
    AssistantUpdate,
    AssistantUpdateCaller,
    AssistantUpdateCommand,
)
from eneo.completion_models.domain.model_kwargs_capabilities import (
    ModelKwargCapability,
    SupportedModelKwargs,
)
from eneo.data_retention.constants import MAX_RETENTION_DAYS
from eneo.document_templates.domain import DocumentTemplateChoice
from eneo.files.file_models import FileType
from eneo.governance_policy.domain.policy_resolver import EffectiveConfig
from eneo.main.exceptions import (
    BadRequestException,
    ModelNotAvailableException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.main.models import NOT_PROVIDED, ModelId
from eneo.prompts.api.prompt_models import PromptCreate
from eneo.roles.permissions import Permission
from eneo.skills.domain.skill import (
    AssistantSkillBindingReplacement,
    SkillBindingIntent,
    SkillBindingReference,
)
from tests.fixtures import (
    TEST_ASSISTANT,
    TEST_COLLECTION,
    TEST_MODEL_GPT4,
    TEST_USER,
    TEST_UUID,
)


@dataclass
class Setup:
    assistant: AssistantBase
    service: AssistantService
    group_service: AsyncMock


async def test_default_assistant_cannot_be_deleted(setup: Setup):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.is_default = True
    with pytest.raises(
        BadRequestException, match="default assistant cannot be deleted"
    ):
        await setup.service.delete_assistant(TEST_UUID)
    setup.service.repo.delete.assert_not_awaited()


@pytest.fixture(name="setup")
def setup_fixture():
    repo = AsyncMock()
    # repo.session.execute() is used by MCP validation; return an object whose
    # fetchall() yields an empty list so the set comprehension works.
    mock_db_result = MagicMock()
    mock_db_result.fetchall.return_value = []
    repo.session.execute = AsyncMock(return_value=mock_db_result)
    user = TEST_USER
    auth_service = MagicMock()
    assistant = AssistantCreatePublic(
        name="test_name",
        prompt=PromptCreate(text="test_prompt"),
        space_id=TEST_UUID,
        completion_model=ModelId(id=TEST_MODEL_GPT4.id),
    )

    space_repo = AsyncMock()
    mock_assistant = MagicMock()
    mock_assistant.is_default = False
    mock_assistant.mcp_servers = []
    mock_assistant.collections = []
    mock_assistant.websites = []
    mock_assistant.integration_knowledge_list = []
    mock_assistant.attachments = []
    mock_assistant.has_knowledge.return_value = False
    mock_assistant.has_mcp.return_value = False
    mock_space = MagicMock()
    mock_space.id = TEST_UUID
    mock_space.mcp_servers = []
    mock_space.get_assistant.return_value = mock_assistant
    space_repo.get_space_by_assistant.return_value = mock_space

    # The helper-assistant guard checks both repos before every ``ask``;
    # default them to "not a helper" so non-guard tests in this file don't
    # incidentally trip the 403 path.
    role_repo_mock = AsyncMock()
    role_repo_mock.exists_active_for_assistant.return_value = False
    history_repo_mock = AsyncMock()
    history_repo_mock.exists_for_assistant.return_value = False

    service = AssistantService(
        repo=repo,
        space_repo=space_repo,
        user=user,
        auth_service=auth_service,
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
        org_space_assistant_role_repo=role_repo_mock,
        help_assistant_assignment_history_repo=history_repo_mock,
        skill_service=AsyncMock(),
        api_key_scope_revoker=AsyncMock(),
    )

    # Attachment fit validation needs a real model + token counts; it is
    # exercised directly in test_attachment_budget.py. Stub it here so these
    # orchestration tests (update flow, model selection, permissions) aren't
    # coupled to the token-counting subsystem.
    service._validate_attachments_fit = AsyncMock()
    service.skill_service.replace_assistant_bindings.return_value = (
        AssistantSkillBindingReplacement(
            bindings=(),
            on_demand_skill_ids_requiring_validation=frozenset(),
        )
    )

    setup = Setup(assistant=assistant, service=service, group_service=AsyncMock())

    return setup


async def _update_assistant(
    service: AssistantService,
    assistant_id: UUID = TEST_UUID,
    *,
    update: AssistantUpdateCommand | None = None,
    caller: AssistantUpdateCaller = AssistantUpdateCaller.STANDALONE,
    include_hidden: bool = False,
    **fields: object,
):
    if update is None:
        update = AssistantUpdateCommand.model_validate(fields)
    elif fields:
        raise AssertionError("pass either update or fields, not both")

    return await service.update_assistant(
        assistant_id=assistant_id,
        update=update,
        caller=caller,
        include_hidden=include_hidden,
    )


@pytest.fixture
async def assistant_service():
    return AssistantService(
        repo=AsyncMock(),
        user=MagicMock(id=uuid4()),
        auth_service=MagicMock(),
        service_repo=AsyncMock(),
        step_repo=AsyncMock(),
        completion_model_crud_service=AsyncMock(),
        space_service=AsyncMock(),
        factory=AsyncMock(),
        prompt_repo=AsyncMock(),
        integration_knowledge_repo=AsyncMock(),
        icon_repo=AsyncMock(),
    )


def with_two_different_groups(setup: Setup, attr: str, value_1: Any, value_2: Any):
    collection_1 = deepcopy(TEST_COLLECTION)
    collection_2 = deepcopy(TEST_COLLECTION)

    setattr(collection_1, attr, value_1)
    setattr(collection_2, attr, value_2)

    assistant = deepcopy(TEST_ASSISTANT)
    assistant.collections = [collection_1, collection_2]

    setup.service.repo.add.return_value = assistant
    setup.service.user.id = 1
    setup.service.user.tenant_id = 1


async def test_update_space_assistant_not_member(setup: Setup):
    actor = MagicMock()
    actor.can_edit_assistants.return_value = False
    setup.service.actor_manager.get_space_actor_from_space.return_value = actor

    with pytest.raises(UnauthorizedException):
        await _update_assistant(setup.service, name="new name!")


async def test_update_space_assistant_member(setup: Setup):
    await _update_assistant(setup.service, name="new name!")


@pytest.mark.parametrize("retention_actor", [SpaceRole.EDITOR], indirect=True)
@pytest.mark.parametrize("days", [None, 1, MAX_RETENTION_DAYS])
async def test_editor_cannot_change_assistant_retention(
    setup: Setup, retention_actor: SpaceActor, days: int | None
):
    assistant = deepcopy(TEST_ASSISTANT)
    assistant.data_retention_days = 30
    space = setup.service.space_repo.get_space_by_assistant.return_value
    space.is_personal.return_value = False
    space.get_assistant.return_value = assistant
    setup.service.actor_manager.get_space_actor_from_space.return_value = (
        retention_actor
    )

    with pytest.raises(UnauthorizedException, match="retention"):
        await _update_assistant(
            setup.service,
            assistant.id,
            name="Changed",
            data_retention_days=days,
        )

    assert assistant.data_retention_days == 30
    assert assistant.name == TEST_ASSISTANT.name


@pytest.mark.parametrize(
    "retention_actor", [SpaceRole.ADMIN, SpaceRole.OWNER], indirect=True
)
@pytest.mark.parametrize("days", [None, 1, MAX_RETENTION_DAYS])
async def test_retention_admin_can_set_or_clear_assistant_override(
    setup: Setup, retention_actor: SpaceActor, days: int | None
):
    assistant = deepcopy(TEST_ASSISTANT)
    assistant.data_retention_days = 30
    space = setup.service.space_repo.get_space_by_assistant.return_value
    space.is_personal.return_value = retention_actor.space.is_personal()
    space.default_assistant = None
    space.data_retention_days = 30
    space.get_assistant.return_value = assistant
    # The service re-reads the space after saving only this assistant.
    setup.service.space_repo.one.return_value = space
    setup.service.actor_manager.get_space_actor_from_space.return_value = (
        retention_actor
    )

    updated, _ = await _update_assistant(
        setup.service, assistant.id, data_retention_days=days
    )

    assert updated.data_retention_days == days
    assert space.data_retention_days == 30


@pytest.mark.parametrize("retention_actor", [SpaceRole.EDITOR], indirect=True)
async def test_editor_can_edit_assistant_when_retention_is_omitted(
    setup: Setup, retention_actor: SpaceActor
):
    assistant = deepcopy(TEST_ASSISTANT)
    assistant.data_retention_days = 30
    space = setup.service.space_repo.get_space_by_assistant.return_value
    space.is_personal.return_value = False
    space.get_assistant.return_value = assistant
    # The service re-reads the space after saving only this assistant.
    setup.service.space_repo.one.return_value = space
    setup.service.actor_manager.get_space_actor_from_space.return_value = (
        retention_actor
    )

    updated, _ = await _update_assistant(setup.service, assistant.id, name="Changed")

    assert updated.name == "Changed"
    assert updated.data_retention_days == 30


async def test_is_help_assistant_true_when_active_role_exists(setup: Setup):
    assistant_id = uuid4()
    role_repo = setup.service.org_space_assistant_role_repo
    role_repo.exists_active_for_assistant.return_value = True

    assert await setup.service.is_help_assistant(assistant_id) is True
    role_repo.exists_active_for_assistant.assert_awaited_once_with(assistant_id)


async def test_is_help_assistant_false_when_no_active_role(setup: Setup):
    assistant_id = uuid4()
    role_repo = setup.service.org_space_assistant_role_repo
    role_repo.exists_active_for_assistant.return_value = False

    assert await setup.service.is_help_assistant(assistant_id) is False


async def test_help_assistant_ids_asks_the_role_repo_once_for_all(setup: Setup):
    helper_id, ordinary_id = uuid4(), uuid4()
    role_repo = setup.service.org_space_assistant_role_repo
    role_repo.active_assistant_ids.return_value = {helper_id}

    assert await setup.service.help_assistant_ids([helper_id, ordinary_id]) == {
        helper_id
    }
    role_repo.active_assistant_ids.assert_awaited_once_with([helper_id, ordinary_id])


async def test_delete_space_assistant_not_member(setup: Setup):
    actor = MagicMock()
    actor.can_delete_assistants.return_value = False
    setup.service.actor_manager.get_space_actor_from_space.return_value = actor

    with pytest.raises(UnauthorizedException):
        await setup.service.delete_assistant(TEST_UUID)


async def test_delete_space_assistant_member(setup: Setup):
    await setup.service.delete_assistant(TEST_UUID)

    # Only the target goes: a whole-space write would rewrite or delete the
    # other assistants from this request's snapshot.
    setup.service.repo.delete.assert_awaited_once_with(TEST_UUID, TEST_UUID)


async def test_delete_that_matched_no_row_is_not_found(setup: Setup):
    setup.service.repo.delete.side_effect = NotFoundException()

    with pytest.raises(NotFoundException):
        await setup.service.delete_assistant(TEST_UUID)


async def test_publish_writes_only_the_published_flag(setup: Setup):
    space = setup.service.space_repo.get_space_by_assistant.return_value
    assistant = space.get_assistant.return_value
    setup.service.actor_manager.get_space_actor_from_space.return_value = MagicMock()

    returned, _ = await setup.service.publish_assistant(TEST_UUID, False)

    # Reloaded after the permission check, so the result is what is stored now.
    assert setup.service.space_repo.get_space_by_assistant.await_count == 2
    setup.service.repo.apply_update.assert_awaited_once_with(
        TEST_UUID, TEST_UUID, AssistantUpdate(published=False)
    )
    assistant.update.assert_called_once_with(published=False)
    assert returned is assistant


async def test_delete_flow_managed_assistants_has_every_deletion_effect(
    setup: Setup,
):
    flow_id, assistant_id, other_id, icon_id = uuid4(), uuid4(), uuid4(), uuid4()
    service = setup.service
    service.api_key_scope_revoker = AsyncMock()
    service.repo.session.begin_nested = MagicMock(return_value=nullcontext())
    service.repo.delete_removable_flow_managed.return_value = {
        assistant_id: icon_id,
        other_id: None,
    }

    await service.delete_flow_managed_assistants(
        flow_id=flow_id, assistant_ids={assistant_id, other_id}
    )

    # Flow edit access authorizes it: no assistant permission check, and one
    # delete statement instead of a space write per assistant.
    service.actor_manager.get_space_actor_from_space.assert_not_called()
    assert {
        call.kwargs["scope_id"]
        for call in service.api_key_scope_revoker.revoke_scope.await_args_list
    } == {assistant_id, other_id}
    service.repo.delete_removable_flow_managed.assert_awaited_once()
    assert (
        service.repo.delete_removable_flow_managed.await_args.kwargs["flow_id"]
        == flow_id
    )
    assert set(
        service.repo.delete_removable_flow_managed.await_args.kwargs["assistant_ids"]
    ) == {
        assistant_id,
        other_id,
    }
    service.icon_repo.delete_if_unreferenced.assert_awaited_once_with(
        icon_id, tenant_id=service.user.tenant_id
    )


async def test_update_assistant_completion_model_not_in_space(setup: Setup):
    space = MagicMock()
    space.is_completion_model_in_space.return_value = False
    setup.service.space_repo.get_space_by_assistant.return_value = space

    with pytest.raises(
        BadRequestException,
        match="Completion model is not in space.",
    ):
        await _update_assistant(
            setup.service, assistant_id=TEST_UUID, completion_model_id=uuid4()
        )


async def test_partial_update_skips_completion_model_validation(setup: Setup):
    """Partial updates (e.g. icon_id) should not fail when completion model is stale."""
    space = MagicMock()
    space.is_completion_model_in_space.return_value = False
    setup.service.space_repo.get_space_by_assistant.return_value = space

    # Should NOT raise — we're only changing icon_id, not completion model
    await _update_assistant(setup.service, assistant_id=TEST_UUID, icon_id=uuid4())

    space.is_completion_model_in_space.assert_not_called()


async def test_update_assistant_omitted_completion_model_preserves_existing_model(
    setup: Setup,
):
    await _update_assistant(setup.service, assistant_id=TEST_UUID, name="new name")

    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assert assistant.update.call_args.kwargs["completion_model"] is NOT_PROVIDED


async def test_update_assistant_explicit_none_clears_completion_model(setup: Setup):
    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_id=None,
    )

    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assert assistant.update.call_args.kwargs["completion_model"] is None


async def test_update_assistant_command_preserves_clears_and_sets_completion_model(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    space = setup.service.space_repo.get_space_by_assistant.return_value

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(name="preserve"),
    )
    assert assistant.update.call_args.kwargs["completion_model"] is NOT_PROVIDED

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(completion_model_id=None),
    )
    assert assistant.update.call_args.kwargs["completion_model"] is None

    model_id = uuid4()
    model = MagicMock(id=model_id)
    space.get_completion_model.return_value = model
    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(completion_model_id=model_id),
    )
    assert assistant.update.call_args.kwargs["completion_model"] == model


async def test_update_model_kwargs_without_model_uses_existing_model(setup: Setup):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.origin = AssistantOrigin.FLOW_MANAGED
    assistant.managing_flow_id = uuid4()
    assistant.completion_model = MagicMock()
    assistant.completion_model.get_supported_model_kwargs.return_value = (
        SupportedModelKwargs(
            temperature=ModelKwargCapability(supported=True, control="slider")
        )
    )
    kwargs = ModelKwargs(temperature=0.2)

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(completion_model_kwargs=kwargs),
        caller=AssistantUpdateCaller.FLOW_MANAGED,
    )

    assistant.completion_model.get_supported_model_kwargs.assert_called_once_with()
    assert assistant.update.call_args.kwargs["completion_model"] is NOT_PROVIDED
    assert assistant.update.call_args.kwargs["completion_model_kwargs"] == kwargs


def _flow_assistant_with_stale_effort(setup: Setup) -> MagicMock:
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.origin = AssistantOrigin.FLOW_MANAGED
    assistant.managing_flow_id = uuid4()
    assistant.completion_model = MagicMock(id=uuid4())
    assistant.completion_model.get_supported_model_kwargs.return_value = (
        SupportedModelKwargs(
            temperature=ModelKwargCapability(supported=True, control="slider"),
            reasoning_effort=ModelKwargCapability(
                supported=True, control="select", options=["low", "medium", "high"]
            ),
        )
    )
    # Stored before the model's options changed.
    assistant.completion_model_kwargs = ModelKwargs(
        reasoning_effort="none", temperature=0.2
    )
    return assistant


async def test_update_keeps_a_stored_setting_the_model_no_longer_offers(
    setup: Setup,
):
    # The editor sends the stored settings back with one value changed; the
    # unchanged stored effort is kept as saved (and left out when sent).
    assistant = _flow_assistant_with_stale_effort(setup)
    kwargs = ModelKwargs(reasoning_effort="none", temperature=0.5)

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(completion_model_kwargs=kwargs),
        caller=AssistantUpdateCaller.FLOW_MANAGED,
    )

    assert assistant.update.call_args.kwargs["completion_model_kwargs"] == kwargs


@pytest.mark.parametrize(
    ("kwargs", "new_model"),
    [
        (ModelKwargs(reasoning_effort="xhigh", temperature=0.2), False),
        # Another model: every value is validated against it.
        (ModelKwargs(reasoning_effort="none", temperature=0.2), True),
    ],
    ids=["changed-value", "other-model"],
)
async def test_update_rejects_a_new_setting_the_model_does_not_offer(
    setup: Setup, kwargs: ModelKwargs, new_model: bool
):
    assistant = _flow_assistant_with_stale_effort(setup)
    fields: dict[str, object] = {"completion_model_kwargs": kwargs}
    if new_model:
        other = reasoning_model("low", "medium", "high")
        setup.service.space_repo.get_space_by_assistant.return_value.get_completion_model.return_value = other
        fields["completion_model_id"] = other.id

    with pytest.raises(
        BadRequestException, match="value unsupported by the selected model"
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            update=AssistantUpdateCommand.model_validate(fields),
            caller=AssistantUpdateCaller.FLOW_MANAGED,
        )

    assistant.update.assert_not_called()


async def test_update_rejects_model_kwargs_when_model_is_cleared(setup: Setup):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.completion_model = MagicMock()
    assistant.completion_model.get_supported_model_kwargs.return_value = (
        SupportedModelKwargs(
            temperature=ModelKwargCapability(supported=True, control="slider")
        )
    )

    with pytest.raises(
        BadRequestException,
        match="Select a completion model before configuring model settings",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            update=AssistantUpdateCommand(
                completion_model_id=None,
                completion_model_kwargs=ModelKwargs(temperature=0.2),
            ),
        )

    assistant.update.assert_not_called()


async def test_update_assistant_command_translates_clearable_fields_to_domain(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    icon_id = uuid4()

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(name="preserve"),
    )
    preserve_kwargs = assistant.update.call_args.kwargs
    assert preserve_kwargs["description"] is NOT_PROVIDED
    assert preserve_kwargs["data_retention_days"] is NOT_PROVIDED
    assert preserve_kwargs["metadata_json"] is NOT_PROVIDED
    assert preserve_kwargs["icon_id"] is NOT_PROVIDED

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(
            description=None,
            data_retention_days=None,
            metadata_json=None,
            icon_id=None,
        ),
    )
    clear_kwargs = assistant.update.call_args.kwargs
    assert clear_kwargs["description"] is None
    assert clear_kwargs["data_retention_days"] is None
    assert clear_kwargs["metadata_json"] is None
    assert clear_kwargs["icon_id"] is None

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(
            description="Description",
            data_retention_days=30,
            metadata_json={"source": "test"},
            icon_id=icon_id,
        ),
    )
    set_kwargs = assistant.update.call_args.kwargs
    assert set_kwargs["description"] == "Description"
    assert set_kwargs["data_retention_days"] == 30
    assert set_kwargs["metadata_json"] == {"source": "test"}
    assert set_kwargs["icon_id"] == icon_id


async def test_update_assistant_command_preserves_omitted_list_and_clears_empty_list(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(name="preserve"),
    )
    assert assistant.update.call_args.kwargs["collections"] is None

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(groups=[]),
    )
    assert assistant.update.call_args.kwargs["collections"] == []


async def test_update_assistant_rejects_standalone_flow_managed_before_side_effects(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.id = TEST_UUID
    assistant.origin = AssistantOrigin.FLOW_MANAGED
    assistant.managing_flow_id = uuid4()
    setup.service.effective_config_service = AsyncMock()

    with pytest.raises(BadRequestException, match="Flow-managed assistants"):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            update=AssistantUpdateCommand(
                prompt=PromptCreate(text="new prompt"),
                completion_model_id=uuid4(),
            ),
        )

    setup.service.prompt_service.create_prompt.assert_not_awaited()
    setup.service.effective_config_service.resolve_for.assert_not_awaited()
    setup.service.repo.apply_update.assert_not_awaited()
    assistant.update.assert_not_called()


async def test_update_assistant_allows_flow_managed_caller(setup: Setup):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.origin = AssistantOrigin.FLOW_MANAGED
    assistant.managing_flow_id = uuid4()

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(name="Renamed"),
        caller=AssistantUpdateCaller.FLOW_MANAGED,
    )

    assert assistant.update.call_args.kwargs["name"] == "Renamed"


async def test_update_assistant_flow_managed_caller_rejects_regular_assistant(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.id = TEST_UUID
    assistant.origin = AssistantOrigin.USER

    with pytest.raises(BadRequestException, match="Flow-managed update caller"):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            update=AssistantUpdateCommand(name="Renamed"),
            caller=AssistantUpdateCaller.FLOW_MANAGED,
        )

    assistant.update.assert_not_called()


async def test_update_assistant_completion_model_in_space(setup: Setup):
    space = MagicMock()
    space.is_completion_model_in_space.return_value = True
    setup.service.space_service.get_space.return_value = space

    await _update_assistant(setup.service, TEST_UUID)


async def test_update_assistant_persists_empty_prompt_to_clear_it(setup: Setup):
    # Regression: clearing the prompt textarea in the assistant edit page and
    # pressing Save used to silently keep the old prompt because the service
    # treated ``prompt.text == ""`` as "no prompt update" (truthy guard). An
    # empty string here is a deliberate "clear the prompt" action, so the
    # service must call create_prompt with the empty string just like it
    # would for any other value.
    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        prompt=PromptCreate(text="", description=""),
    )

    setup.service.prompt_service.create_prompt.assert_awaited_once()
    create_args = setup.service.prompt_service.create_prompt.await_args
    # text is the first positional arg; description the second.
    assert create_args.args[0] == ""
    assert create_args.args[1] == ""


async def test_update_assistant_skips_prompt_creation_when_field_omitted(setup: Setup):
    # Counterpart to the regression above — make sure the fix did not flip
    # the other behaviour. A partial update that does NOT touch the prompt
    # (``prompt=None``, the field's default) must NOT create a new prompt
    # version, otherwise every unrelated edit (e.g. just renaming the
    # assistant) would pollute the prompt history.
    await _update_assistant(setup.service, assistant_id=TEST_UUID, name="renamed")

    setup.service.prompt_service.create_prompt.assert_not_awaited()


async def test_update_runs_fit_check_for_prompt_only_change(setup: Setup):
    # Wiring guard for f961deaca: a prompt-only update must trigger the fit
    # check, because the prompt counts toward the context ceiling on its own.
    # If the gate were narrowed back to `attachments is not None`, this fails.
    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        prompt=PromptCreate(text="some prompt", description=""),
    )

    setup.service._validate_attachments_fit.assert_awaited_once()
    assert (
        setup.service._validate_attachments_fit.await_args.kwargs[
            "validate_all_on_demand_candidates"
        ]
        is True
    )


async def test_update_runs_full_candidate_fit_for_model_change(setup: Setup):
    model_id = uuid4()
    model = MagicMock(id=model_id)
    space = setup.service.space_repo.get_space_by_assistant.return_value
    space.is_completion_model_available.return_value = True
    space.is_completion_model_in_space.return_value = True
    space.get_completion_model.return_value = model

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_id=model_id,
    )

    setup.service._validate_attachments_fit.assert_awaited_once()
    assert (
        setup.service._validate_attachments_fit.await_args.kwargs[
            "validate_all_on_demand_candidates"
        ]
        is True
    )


async def test_update_skips_fit_check_for_unrelated_change(setup: Setup):
    # Counterpart: a rename touches neither prompt, model nor attachments, so the
    # fit check must not run — it would be wasted work and could spuriously
    # reject on an edit that can't change the context cost.
    await _update_assistant(setup.service, assistant_id=TEST_UUID, name="renamed")

    setup.service._validate_attachments_fit.assert_not_awaited()
    setup.service.skill_service.replace_assistant_bindings.assert_not_awaited()


async def test_update_runs_full_candidate_fit_for_mcp_tool_change(setup: Setup):
    projected_servers = [MagicMock()]
    setup.service.space_repo.project_assistant_mcp_servers.return_value = (
        projected_servers
    )

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        mcp_tools=[],
    )

    setup.service.space_repo.project_assistant_mcp_servers.assert_awaited_once_with(
        space_id=TEST_UUID,
        assistant_id=TEST_UUID,
        mcp_servers=[],
        tool_settings=[],
    )
    setup.service._validate_attachments_fit.assert_awaited_once()
    fit_kwargs = setup.service._validate_attachments_fit.await_args.kwargs
    assert fit_kwargs["validate_all_on_demand_candidates"] is True
    assert fit_kwargs["mcp_servers_override"] == projected_servers


async def test_update_replaces_assistant_skills_before_fit_and_parent_persist(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.space_id = TEST_UUID
    space = setup.service.space_repo.get_space_by_assistant.return_value
    setup.service.space_repo.one.return_value = space
    intents = [
        SkillBindingIntent(
            reference=SkillBindingReference(skill_id=uuid4(), skill_revision_id=uuid4())
        ),
        SkillBindingIntent(
            reference=SkillBindingReference(skill_id=uuid4(), skill_revision_id=uuid4())
        ),
    ]
    events: list[str] = []

    assistant.update.side_effect = lambda **_: events.append("parent_update")

    async def replace_bindings(**_):
        events.append("binding_replace")
        return AssistantSkillBindingReplacement(
            bindings=(),
            on_demand_skill_ids_requiring_validation=frozenset(),
        )

    async def validate_fit(*_, **__):
        events.append("fit")

    async def persist_parent(*_, **__):
        events.append("persist")
        return space

    setup.service.skill_service.replace_assistant_bindings.side_effect = (
        replace_bindings
    )
    setup.service._validate_attachments_fit.side_effect = validate_fit
    setup.service.repo.apply_update.side_effect = persist_parent

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        update=AssistantUpdateCommand(skill_binding_intents=intents),
    )

    setup.service.skill_service.replace_assistant_bindings.assert_awaited_once_with(
        space_id=TEST_UUID,
        assistant_id=TEST_UUID,
        intents=intents,
    )
    assert events == ["parent_update", "binding_replace", "fit", "persist"]
    assert (
        setup.service._validate_attachments_fit.await_args.kwargs[
            "validate_all_on_demand_candidates"
        ]
        is True
    )


async def test_update_assistant_binding_fit_failure_skips_parent_persist(
    setup: Setup,
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.space_id = TEST_UUID
    setup.service._validate_attachments_fit.side_effect = BadRequestException(
        "Composed context is too large"
    )

    with pytest.raises(BadRequestException, match="too large"):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            update=AssistantUpdateCommand(skill_binding_intents=[]),
        )

    setup.service.skill_service.replace_assistant_bindings.assert_awaited_once_with(
        space_id=TEST_UUID,
        assistant_id=TEST_UUID,
        intents=[],
    )
    setup.service.repo.apply_update.assert_not_awaited()


def configure_personal_default_assistant(
    setup: Setup, *, can_manage_assistants: bool = False
):
    assistant = setup.service.space_repo.get_space_by_assistant.return_value.get_assistant.return_value
    assistant.id = TEST_UUID
    assistant.is_default = True
    assistant.collections = []
    assistant.websites = []
    assistant.integration_knowledge_list = []

    space = setup.service.space_repo.get_space_by_assistant.return_value
    space.is_personal.return_value = True
    space.default_assistant = MagicMock(id=TEST_UUID)
    space.get_assistant.return_value = assistant
    space.is_completion_model_available.return_value = True
    space.is_completion_model_in_space.return_value = True
    setup.service.space_service.get_space.return_value = space

    actor = MagicMock()
    actor.can_edit_default_assistant.return_value = True
    actor.can_edit_assistants.return_value = can_manage_assistants
    actor.can_toggle_insight.return_value = True
    actor.get_assistant_permissions.return_value = []
    setup.service.actor_manager.get_space_actor_from_space.return_value = actor

    return assistant, space


def reasoning_model(*options: str) -> MagicMock:
    model = MagicMock(id=uuid4())
    model.get_supported_model_kwargs.return_value = SupportedModelKwargs(
        reasoning_effort=ModelKwargCapability(
            supported=True,
            control="select",
            options=list(options),
        )
    )
    return model


def governed_reasoning_config(
    *models: MagicMock,
    default_model: MagicMock | None = None,
    user_configurable: bool = True,
) -> EffectiveConfig:
    return EffectiveConfig(
        models_enforced=True,
        available_models=list(models),
        locked_model=None,
        policy_default_model=default_model or (models[0] if models else None),
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=True,
        inline_file_text=None,
        reasoning_effort_user_configurable=user_configurable,
    )


async def test_personal_chat_can_change_personal_default_completion_model(setup: Setup):
    assistant, space = configure_personal_default_assistant(setup)
    completion_model_id = uuid4()
    completion_model = MagicMock(id=completion_model_id)
    space.get_completion_model.return_value = completion_model

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_id=completion_model_id,
    )

    assistant.update.assert_called_once()
    assert assistant.update.call_args.kwargs["completion_model"] == completion_model


async def test_personal_chat_can_change_reasoning_effort_when_policy_allows(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)
    assistant.completion_model_kwargs = ModelKwargs(
        temperature=0.7,
        top_p=0.8,
        reasoning_effort="low",
        response_format={"type": "json_object"},
    )
    assistant.completion_model = MagicMock()
    assistant.completion_model.get_supported_model_kwargs.return_value = (
        SupportedModelKwargs(
            reasoning_effort=ModelKwargCapability(
                supported=True,
                control="select",
                options=["low", "medium", "high"],
            )
        )
    )
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = EffectiveConfig(
        models_enforced=False,
        available_models=[],
        locked_model=None,
        policy_default_model=None,
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=True,
        inline_file_text=None,
        reasoning_effort_user_configurable=True,
    )
    kwargs = ModelKwargs(reasoning_effort="high")

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_kwargs=kwargs,
    )

    assert assistant.update.call_args.kwargs["completion_model_kwargs"] == ModelKwargs(
        temperature=0.7,
        top_p=0.8,
        reasoning_effort="high",
        response_format={"type": "json_object"},
    )


async def test_personal_chat_rejects_reasoning_kwargs_when_model_is_cleared(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)
    assistant.completion_model = reasoning_model("high")
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config(assistant.completion_model)
    )

    with pytest.raises(
        BadRequestException,
        match="Select a completion model before configuring model settings",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            completion_model_id=None,
            completion_model_kwargs=ModelKwargs(reasoning_effort="high"),
        )

    assistant.completion_model.get_supported_model_kwargs.assert_not_called()
    assistant.update.assert_not_called()


@pytest.mark.parametrize("can_manage_assistants", [False, True])
async def test_personal_chat_validates_reasoning_against_governed_model(
    setup: Setup,
    can_manage_assistants: bool,
):
    assistant, _ = configure_personal_default_assistant(
        setup, can_manage_assistants=can_manage_assistants
    )
    stored_model = reasoning_model("low")
    governed_model = reasoning_model("high")
    assistant.completion_model = stored_model
    assistant.completion_model_kwargs = ModelKwargs(
        temperature=0.7,
        reasoning_effort="low",
    )
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config(governed_model)
    )

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_kwargs=ModelKwargs(reasoning_effort="high"),
    )

    assert assistant.update.call_args.kwargs["completion_model_kwargs"] == ModelKwargs(
        temperature=0.7,
        reasoning_effort="high",
    )


@pytest.mark.parametrize("can_manage_assistants", [False, True])
async def test_personal_chat_rejects_effort_only_supported_by_replaced_model(
    setup: Setup,
    can_manage_assistants: bool,
):
    assistant, _ = configure_personal_default_assistant(
        setup, can_manage_assistants=can_manage_assistants
    )
    stored_model = reasoning_model("low")
    governed_model = reasoning_model("high")
    assistant.completion_model = stored_model
    assistant.completion_model_kwargs = ModelKwargs(reasoning_effort="low")
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config(governed_model)
    )

    with pytest.raises(
        BadRequestException,
        match="value unsupported by the selected model",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            completion_model_kwargs=ModelKwargs(reasoning_effort="low"),
        )

    assistant.update.assert_not_called()


async def test_personal_chat_rejects_reasoning_update_without_governed_model(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)
    assistant.completion_model = MagicMock(id=uuid4())
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config()
    )

    with pytest.raises(
        BadRequestException,
        match="governance policy has no allowed models",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            completion_model_kwargs=ModelKwargs(reasoning_effort="high"),
        )

    assistant.update.assert_not_called()


async def test_personal_chat_explicit_model_precedes_governed_model_for_update(
    setup: Setup,
):
    assistant, space = configure_personal_default_assistant(
        setup, can_manage_assistants=True
    )
    governed_model = reasoning_model("high")
    explicit_model = reasoning_model("max")
    assistant.completion_model = MagicMock(id=uuid4())
    assistant.completion_model_kwargs = ModelKwargs(reasoning_effort="high")
    space.get_completion_model.return_value = explicit_model
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config(
            governed_model,
            explicit_model,
            default_model=governed_model,
            user_configurable=False,
        )
    )

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_id=explicit_model.id,
        completion_model_kwargs=ModelKwargs(reasoning_effort="max"),
    )

    assert assistant.update.call_args.kwargs["completion_model"] is explicit_model
    assert assistant.update.call_args.kwargs["completion_model_kwargs"] == ModelKwargs(
        reasoning_effort="max"
    )


@pytest.mark.parametrize(
    ("reasoning_effort", "accepted"),
    [("high", True), ("low", False)],
)
async def test_personal_chat_repeated_excluded_model_uses_governed_capabilities(
    setup: Setup,
    reasoning_effort: str,
    accepted: bool,
):
    assistant, space = configure_personal_default_assistant(setup)
    stored_model = reasoning_model("low")
    governed_model = reasoning_model("high")
    assistant.completion_model = stored_model
    assistant.completion_model_kwargs = ModelKwargs(reasoning_effort="low")
    space.get_completion_model.return_value = stored_model
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = (
        governed_reasoning_config(governed_model)
    )

    update = _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        completion_model_id=stored_model.id,
        completion_model_kwargs=ModelKwargs(reasoning_effort=reasoning_effort),
    )
    if accepted:
        await update
        assert assistant.update.call_args.kwargs[
            "completion_model_kwargs"
        ] == ModelKwargs(reasoning_effort="high")
    else:
        with pytest.raises(
            BadRequestException,
            match="value unsupported by the selected model",
        ):
            await update
        assistant.update.assert_not_called()


async def test_personal_chat_cannot_combine_reasoning_effort_with_protected_changes(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)

    with pytest.raises(
        UnauthorizedException,
        match="only allows changing the personal assistant's completion model or "
        "policy-permitted reasoning effort",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            name="Renamed",
            completion_model_kwargs=ModelKwargs(reasoning_effort="high"),
        )

    assistant.update.assert_not_called()


async def test_personal_chat_cannot_change_reasoning_effort_when_policy_forbids_it(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = MagicMock(
        reasoning_effort_user_configurable=False
    )

    with pytest.raises(
        BadRequestException,
        match="managed by the personal assistant policy",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            completion_model_kwargs=ModelKwargs(reasoning_effort="high"),
        )

    assistant.update.assert_not_called()


async def test_personal_chat_cannot_store_unsupported_reasoning_effort(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(setup)
    assistant.completion_model = MagicMock()
    assistant.completion_model.get_supported_model_kwargs.return_value = (
        SupportedModelKwargs(
            reasoning_effort=ModelKwargCapability(
                supported=True,
                control="select",
                options=["low", "medium", "high"],
            )
        )
    )
    setup.service.effective_config_service = AsyncMock()
    setup.service.effective_config_service.resolve_for.return_value = EffectiveConfig(
        models_enforced=False,
        available_models=[],
        locked_model=None,
        policy_default_model=None,
        mcp_enforced=False,
        available_mcp_servers=[],
        prompt_enforced=False,
        enforced_prompt_text=None,
        reasoning_policy_configured=True,
        inline_file_text=None,
        reasoning_effort_user_configurable=True,
    )

    with pytest.raises(
        BadRequestException,
        match="value unsupported by the selected model",
    ):
        await _update_assistant(
            setup.service,
            assistant_id=TEST_UUID,
            completion_model_kwargs=ModelKwargs(reasoning_effort="max"),
        )

    assistant.update.assert_not_called()


@pytest.mark.parametrize(
    "update",
    [
        {"name": "Renamed"},
        {"prompt": PromptCreate(text="Changed prompt")},
        {"completion_model_kwargs": ModelKwargs()},
        {"logging_enabled": False},
        {"groups": []},
        {"websites": []},
        {"integration_knowledge_ids": []},
        {"mcp_server_ids": []},
        {"mcp_tools": []},
        {"attachments": []},
        {"description": None},
        {"insight_enabled": False},
        {"inline_file_text": False},
        {"knowledge_mode": KnowledgeMode.INJECT},
        {"data_retention_days": None},
        {"metadata_json": {}},
        {"icon_id": uuid4()},
        {"document_template": DocumentTemplateChoice(mode="builtin")},
        {"rerank_model_id": uuid4()},
        {"rerank_model_id": None},
    ],
)
async def test_personal_chat_cannot_change_extended_default_assistant_fields(
    setup: Setup, update: dict[str, Any]
):
    assistant, _ = configure_personal_default_assistant(setup)

    with pytest.raises(
        UnauthorizedException,
        match="only allows changing the personal assistant's completion model",
    ):
        await _update_assistant(setup.service, assistant_id=TEST_UUID, **update)

    assistant.update.assert_not_called()
    setup.service.repo.apply_update.assert_not_awaited()


@pytest.mark.parametrize("can_manage_assistants", [False, True])
async def test_own_personal_chat_skills_need_personal_skills_whatever_else_is_held(
    setup: Setup, can_manage_assistants: bool
):
    assistant, _ = configure_personal_default_assistant(
        setup, can_manage_assistants=can_manage_assistants
    )
    [role] = TEST_USER.roles
    setup.service.user = TEST_USER.model_copy(
        update={
            "roles": [
                role.model_copy(
                    update={
                        "permissions": [
                            permission
                            for permission in role.permissions
                            if permission is not Permission.PERSONAL_SKILLS
                        ]
                    }
                )
            ]
        }
    )

    with pytest.raises(UnauthorizedException, match="Own Skills permission"):
        await _update_assistant(
            setup.service, assistant_id=TEST_UUID, skill_binding_intents=[]
        )

    assistant.update.assert_not_called()


async def test_assistant_managers_can_edit_extended_personal_default_fields(
    setup: Setup,
):
    assistant, _ = configure_personal_default_assistant(
        setup, can_manage_assistants=True
    )

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        name="Renamed",
    )

    assert assistant.update.call_args.kwargs["name"] == "Renamed"


@pytest.mark.parametrize("template_in_space", [True, False])
async def test_create_from_template_prefers_template_model_when_available(
    setup: Setup,
    template_in_space: bool,
):
    fallback_model = MagicMock(id=uuid4())
    template_model = MagicMock(id=uuid4())
    template = MagicMock(
        completion_model=template_model,
        completion_model_kwargs={},
        prompt_text=None,
        name="Template",
        description="Description",
    )
    template.validate_assistant_wizard_data = MagicMock()

    template_data = MagicMock(id=uuid4())
    template_data.get_ids_by_type.return_value = []

    space = MagicMock()
    space.id = uuid4()
    space.is_completion_model_in_space.return_value = template_in_space
    space.is_completion_model_available.return_value = template_in_space
    space.get_completion_model.return_value = template_model

    created_assistant = MagicMock(id=uuid4())
    created_assistant.attachments = []  # no attachments -> fit check is a no-op
    refreshed_space = MagicMock()
    refreshed_space.get_assistant.return_value = created_assistant

    setup.service.assistant_template_service.get_consumable_assistant_template.return_value = template
    setup.service.file_service.get_file_infos.return_value = []
    setup.service.factory.create_assistant.return_value = created_assistant
    setup.service.space_service.get_space.return_value = refreshed_space

    await setup.service._create_from_template(
        space=space,
        template_data=template_data,
        completion_model=fallback_model,
    )

    expected_model = template_model if template_in_space else fallback_model
    assert (
        setup.service.factory.create_assistant.call_args.kwargs["completion_model"]
        == expected_model
    )


async def test_create_from_template_keeps_fallback_when_template_has_no_model(
    setup: Setup,
):
    fallback_model = MagicMock(id=uuid4())
    template = MagicMock(
        completion_model=None,
        completion_model_kwargs={},
        prompt_text=None,
        name="Template",
        description="Description",
    )
    template.validate_assistant_wizard_data = MagicMock()

    template_data = MagicMock(id=uuid4())
    template_data.get_ids_by_type.return_value = []

    created_assistant = MagicMock(id=uuid4())
    created_assistant.attachments = []  # no attachments -> fit check is a no-op
    refreshed_space = MagicMock()
    refreshed_space.get_assistant.return_value = created_assistant

    setup.service.assistant_template_service.get_consumable_assistant_template.return_value = template
    setup.service.file_service.get_file_infos.return_value = []
    setup.service.factory.create_assistant.return_value = created_assistant
    setup.service.space_service.get_space.return_value = refreshed_space

    await setup.service._create_from_template(
        space=MagicMock(id=uuid4()),
        template_data=template_data,
        completion_model=fallback_model,
    )

    assert (
        setup.service.factory.create_assistant.call_args.kwargs["completion_model"]
        == fallback_model
    )


async def test_update_allows_mcp_alongside_knowledge(setup: Setup):
    """Knowledge and MCP servers coexist on an assistant."""
    assistant = MagicMock()
    assistant.has_knowledge.return_value = True
    assistant.has_mcp.return_value = False
    assistant.mcp_servers = []

    space = MagicMock()
    space.get_assistant.return_value = assistant
    setup.service.space_repo.get_space_by_assistant.return_value = space

    mcp_id = uuid4()
    # Mock DB to return the MCP server as tenant-enabled and space-assigned
    mock_result = MagicMock()
    mock_result.fetchall.return_value = [(mcp_id, "general")]
    setup.service.repo.session.execute = AsyncMock(return_value=mock_result)

    await _update_assistant(
        setup.service,
        assistant_id=TEST_UUID,
        mcp_server_ids=[mcp_id],
    )

    assistant.update.assert_called_once()


async def test_update_persists_only_the_updated_assistant(setup: Setup):
    """The other assistants of the space are not rewritten, so a concurrent
    change to one of them cannot fail or be lost in this update."""
    space = setup.service.space_repo.get_space_by_assistant.return_value
    assistant = space.get_assistant.return_value
    refreshed = MagicMock()
    setup.service.space_repo.one.return_value = refreshed

    returned, _ = await _update_assistant(
        setup.service, include_hidden=True, name="renamed"
    )

    setup.service.repo.apply_update.assert_awaited_once_with(
        TEST_UUID, assistant.space_id, AssistantUpdate(name="renamed")
    )
    setup.service.space_repo.one.assert_awaited_once_with(
        id=assistant.space_id, hidden_assistant_ids={TEST_UUID}
    )
    assert returned is refreshed.get_assistant.return_value


async def test_error_when_assistant_cannot_be_used_in_space(setup: Setup):
    assistant = MagicMock(completion_model_id=uuid4(), space_id=uuid4(), hidden=False)
    space = MagicMock()
    space.get_assistant.return_value = assistant
    space.can_ask_assistant.side_effect = ModelNotAvailableException(
        "The selected AI model is not available in this space."
    )
    setup.service.space_repo.get_space_by_assistant.return_value = space

    with pytest.raises(ModelNotAvailableException):
        await setup.service.ask(question="hello", assistant_id=MagicMock())


async def test_publish_assistant_unauthorized_has_actionable_message(setup: Setup):
    space = MagicMock()
    space.get_assistant.return_value = MagicMock()
    setup.service.space_repo.get_space_by_assistant.return_value = space

    actor = MagicMock()
    actor.can_publish_assistants.return_value = False
    setup.service.actor_manager.get_space_actor_from_space.return_value = actor

    with pytest.raises(UnauthorizedException) as exc_info:
        await setup.service.publish_assistant(TEST_UUID, True)

    assert "Publishing assistants" in str(exc_info.value)


async def test_publish_assistant_rejects_flow_managed_before_side_effects(
    setup: Setup,
):
    space = setup.service.space_repo.get_space_by_assistant.return_value
    assistant = space.get_assistant.return_value
    assistant.origin = AssistantOrigin.FLOW_MANAGED
    assistant.managing_flow_id = uuid4()
    actor = setup.service.actor_manager.get_space_actor_from_space.return_value
    actor.can_publish_assistants.return_value = True

    with pytest.raises(BadRequestException, match="Flow-managed assistants"):
        await setup.service.publish_assistant(TEST_UUID, True)

    setup.service._validate_attachments_fit.assert_not_awaited()
    setup.service.repo.apply_update.assert_not_awaited()
    assistant.update.assert_not_called()


def _mock_file(file_type, parent_file_id=None):
    mimetype = "image/jpeg" if file_type == FileType.IMAGE else "application/pdf"
    return MagicMock(
        id=uuid4(),
        file_type=file_type,
        parent_file_id=parent_file_id,
        mimetype=mimetype,
        size=1,
    )


def _assistant_with_attachments(attachments):
    return Assistant(
        id=None,
        user=MagicMock(),
        name="test",
        space_id=MagicMock(),
        prompt=None,
        completion_model=MagicMock(),
        completion_model_kwargs=ModelKwargs(),
        logging_enabled=False,
        websites=[],
        collections=[],
        attachments=attachments,
        published=False,
    )


async def test_completion_file_inputs_include_prompt_derivatives_without_mutating_persistent_attachments(
    setup: Setup,
):
    pdf = _mock_file(FileType.TEXT)
    derived = _mock_file(FileType.IMAGE, parent_file_id=pdf.id)
    attachment = _mock_file(FileType.TEXT)
    attachment_image = _mock_file(FileType.IMAGE, parent_file_id=attachment.id)
    assistant = _assistant_with_attachments([attachment])
    session = MagicMock(questions=[])
    setup.service.file_service.with_derived_images.side_effect = [
        [attachment, attachment_image],
        [pdf, derived],
    ]

    result = await setup.service._build_completion_file_inputs(
        files=[pdf],
        session=session,
        assistant=assistant,
        completion_model=MagicMock(vision=True),
    )

    assert result.completion_message_files == [pdf, derived]
    assert result.completion_prompt_files == [attachment, attachment_image]
    assert assistant.attachments == [attachment]


async def test_vision_derivatives_skip_everything_without_vision(setup: Setup):
    pdf = _mock_file(FileType.TEXT)
    assistant = MagicMock()
    assistant.attachments = []
    session = MagicMock(questions=[])

    result = await setup.service._build_completion_file_inputs(
        files=[pdf],
        session=session,
        assistant=assistant,
        completion_model=MagicMock(vision=False),
    )

    assert result.completion_message_files == [pdf]
    assert result.completion_prompt_files == []
    setup.service.file_service.with_derived_images.assert_not_awaited()
    setup.service.file_service.get_derived_images.assert_not_awaited()


async def test_vision_derivatives_gate_on_effective_model_not_configured(
    setup: Setup,
):
    """Governance can steer to a different model than the assistant's own —
    derived images must follow the model that actually answers."""
    pdf = _mock_file(FileType.TEXT)
    derived = _mock_file(FileType.IMAGE, parent_file_id=pdf.id)
    assistant = MagicMock()
    assistant.completion_model.vision = False  # configured model lacks vision
    assistant.attachments = []
    session = MagicMock(questions=[])
    setup.service.file_service.with_derived_images.return_value = [pdf, derived]

    result = await setup.service._build_completion_file_inputs(
        files=[pdf],
        session=session,
        assistant=assistant,
        completion_model=MagicMock(vision=True),  # policy-enforced model has it
    )

    assert result.completion_message_files == [pdf, derived]
    assert result.completion_prompt_files == []


async def test_history_derivatives_attach_to_their_own_question(setup: Setup):
    pdf_one = _mock_file(FileType.TEXT)
    pdf_two = _mock_file(FileType.TEXT)
    derived_one = _mock_file(FileType.IMAGE, parent_file_id=pdf_one.id)
    derived_two = _mock_file(FileType.IMAGE, parent_file_id=pdf_two.id)
    question_one = MagicMock(files=[pdf_one])
    question_two = MagicMock(files=[pdf_two])
    session = MagicMock(questions=[question_one, question_two])
    setup.service.file_service.get_derived_images.return_value = [
        derived_one,
        derived_two,
    ]

    await setup.service._attach_history_derivatives(session=session)

    assert question_one.files == [pdf_one, derived_one]
    assert question_two.files == [pdf_two, derived_two]
    (_, kwargs) = setup.service.file_service.get_derived_images.await_args
    assert set(kwargs["parent_ids"]) == {pdf_one.id, pdf_two.id}


async def test_history_derivatives_do_not_duplicate_present_images(setup: Setup):
    pdf = _mock_file(FileType.TEXT)
    derived = _mock_file(FileType.IMAGE, parent_file_id=pdf.id)
    question = MagicMock(files=[pdf, derived])
    session = MagicMock(questions=[question])
    setup.service.file_service.get_derived_images.return_value = [derived]

    await setup.service._attach_history_derivatives(session=session)

    assert question.files == [pdf, derived]


async def test_update_rejects_a_rerank_model_the_space_may_not_use(setup: Setup):
    space = MagicMock()
    space.security_classification = MagicMock(name="classification")
    setup.service.space_repo.get_space_by_assistant.return_value = space
    setup.service.rerank_service = AsyncMock()
    setup.service.rerank_service.selectable.return_value = False
    chosen = uuid4()

    with pytest.raises(
        BadRequestException, match="rerank model is not available in the space"
    ):
        await _update_assistant(
            setup.service, assistant_id=TEST_UUID, rerank_model_id=chosen
        )

    setup.service.rerank_service.selectable.assert_awaited_once_with(
        chosen, space.security_classification
    )


async def test_update_persists_an_allowed_rerank_model(setup: Setup):
    setup.service.rerank_service = AsyncMock()
    setup.service.rerank_service.selectable.return_value = True
    chosen = uuid4()

    await _update_assistant(
        setup.service, assistant_id=TEST_UUID, rerank_model_id=chosen
    )

    update = setup.service.repo.apply_update.await_args.args[2]
    assert update.rerank_model_id == chosen


async def test_update_clears_the_rerank_model_without_asking_the_service(setup: Setup):
    setup.service.rerank_service = AsyncMock()

    await _update_assistant(setup.service, assistant_id=TEST_UUID, rerank_model_id=None)

    setup.service.rerank_service.selectable.assert_not_awaited()
    update = setup.service.repo.apply_update.await_args.args[2]
    assert update.rerank_model_id is None


async def test_partial_update_leaves_the_rerank_model_alone(setup: Setup):
    setup.service.rerank_service = AsyncMock()

    await _update_assistant(setup.service, assistant_id=TEST_UUID, name="renamed")

    setup.service.rerank_service.selectable.assert_not_awaited()
    update = setup.service.repo.apply_update.await_args.args[2]
    assert "rerank_model_id" not in update.scalar_values()
