from collections.abc import Callable
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from eneo.main.exceptions import (
    BadRequestException,
    KnowledgeTranscriptionModelUnavailableException,
    ModelNotAvailableException,
    NoModelSelectedException,
    SecurityClassificationMismatchException,
    TranscriptionModelUnavailableException,
    UnauthorizedException,
)
from eneo.security_classifications.domain.entities.security_classification import (
    SecurityClassification,
)
from eneo.spaces.space import UNAUTHORIZED_EXCEPTION_MESSAGE, Space, SpaceRoleValue


@pytest.fixture
def space():
    return Space(
        id=None,
        tenant_id=None,
        tenant_space_id=None,
        user_id=None,
        name=MagicMock(),
        description=None,
        embedding_models=[],
        completion_models=[],
        transcription_models=[],
        mcp_servers=[],
        default_assistant=MagicMock(),
        assistants=[],
        apps=[],
        services=[],
        websites=[],
        collections=[],
        integration_knowledge_list=[],
        members={},
    )


def test_get_latest_available_embedding_model(space: Space):
    embedding_models = [
        MagicMock(created_at=datetime(2024, 1, 3 - i), can_access=True)
        for i in range(3)
    ]
    space.embedding_models = embedding_models

    embedding_model = space.get_latest_embedding_model()

    assert embedding_model == embedding_models[0]


def test_get_latest_available_embedding_model_when_not_ordered(space: Space):
    embedding_models = [
        MagicMock(created_at=datetime(2024, 1, 3 - i), can_access=True)
        for i in range(3)
    ]
    embedding_models = list(reversed(embedding_models))
    space.embedding_models = embedding_models

    embedding_model = space.get_latest_embedding_model()

    assert embedding_model == embedding_models[2]


def _transcription_model(day: int, *, migrated: bool = False, default: bool = False):
    return MagicMock(
        created_at=datetime(2024, 1, day),
        can_access=True,
        can_be_chosen=not migrated,
        is_org_default=default,
    )


def test_a_migrated_transcription_model_gives_way_to_another(space: Space):
    migrated = _transcription_model(3, migrated=True, default=True)
    other = _transcription_model(1)
    space.transcription_models = [migrated, other]

    assert space.get_latest_transcription_model() is other
    assert space.get_default_transcription_model() is other


def test_a_space_with_only_a_migrated_transcription_model(space: Space):
    """No new app starts on it, but recordings are transcribed as before."""
    migrated = _transcription_model(1, migrated=True)
    space.transcription_models = [migrated]

    assert space.get_latest_transcription_model() is None
    assert space.get_default_transcription_model() is migrated


def test_set_embedding_model_when_all_are_not_accessible(space: Space):
    embedding_models = [
        MagicMock(created_at=datetime(2024, 1, 3), can_access=False),
        MagicMock(created_at=datetime(2024, 1, 2), can_access=True),
        MagicMock(created_at=datetime(2024, 1, 1), can_access=True),
    ]

    with pytest.raises(UnauthorizedException):
        space.embedding_models = embedding_models


def test_space_update_embedding_model_no_acces(space: Space):
    embedding_model = MagicMock(can_access=False)

    with pytest.raises(UnauthorizedException, match=UNAUTHORIZED_EXCEPTION_MESSAGE):
        space.embedding_models = [embedding_model]


def test_space_update_embedding_models(space: Space):
    embedding_model = MagicMock(can_access=True)

    space.embedding_models = [embedding_model]

    assert space.embedding_models == [embedding_model]


def test_space_update_completion_models_no_access(space: Space):
    completion_model = MagicMock(can_access=False)

    with pytest.raises(UnauthorizedException, match=UNAUTHORIZED_EXCEPTION_MESSAGE):
        space.completion_models = [completion_model]


def test_space_update_completion_models(space: Space):
    completion_model = MagicMock(can_access=True)

    space.completion_models = [completion_model]

    assert space.completion_models == [completion_model]


def test_get_latest_completion_model(space: Space):
    completion_models = [
        MagicMock(created_at=datetime(2024, 1, 3 - i)) for i in range(3)
    ]
    completion_models = list(reversed(completion_models))

    space.completion_models = completion_models

    assert space.get_latest_completion_model() == completion_models[2]


def test_get_latest_completion_model_none(space: Space):
    space.completion_models = []

    assert space.get_latest_completion_model() is None


def test_get_default_model(space: Space):
    default_model = MagicMock()
    default_model.is_org_default = True
    default_model.can_access = True
    space.completion_models = [default_model]
    assert space.get_default_completion_model() is not None

    # Disable access - falls back to get_latest_completion_model which raises BadRequestException
    default_model.can_access = False
    with pytest.raises(BadRequestException):
        space.get_default_completion_model()

    non_default_model = MagicMock()
    non_default_model.is_org_default = False
    non_default_model.can_access = True
    non_default_model.created_at = datetime.now()
    space.completion_models = [non_default_model]
    assert space.get_default_completion_model() is not None


def test_is_completion_model_in_space(space: Space):
    completion_model = MagicMock(id=uuid4())
    space.completion_models = [completion_model]

    assert space.is_completion_model_in_space(completion_model.id)


def test_is_completion_model_not_in_space(space: Space):
    assert not space.is_completion_model_in_space(uuid4())


def test_is_group_in_space(space: Space):
    group = MagicMock(id=uuid4())
    space.collections = [group]

    assert space.is_group_in_space(group.id)


def test_is_group_not_in_space(space: Space):
    assert not space.is_group_in_space(uuid4())


def test_is_website_in_space(space: Space):
    website = MagicMock(id=uuid4())
    space.websites = [website]

    assert space.is_website_in_space(website.id)


def test_is_website_not_in_space(space: Space):
    assert not space.is_website_in_space(uuid4())


def test_is_integration_knowledge_in_space(space: Space):
    knowledge = MagicMock(id=uuid4())
    space.integration_knowledge_list = [knowledge]

    assert space.is_integration_knowledge_in_space(knowledge.id)


def test_is_integration_knowledge_not_in_space(space: Space):
    assert not space.is_integration_knowledge_in_space(uuid4())


def test_add_user_that_already_exists(space: Space):
    space.members = {"admin1": MagicMock(id="admin1", role=SpaceRoleValue.ADMIN)}

    with pytest.raises(BadRequestException):
        space.add_member(MagicMock(id="admin1"))


def test_add_user(space: Space):
    user = MagicMock()
    space.add_member(user)

    assert user in space.members.values()


def test_remove_user(space: Space):
    space.members = {12: MagicMock()}

    space.remove_member(12)

    assert space.members == {}


def test_remove_user_if_user_does_not_exist(space: Space):
    space.members = {}

    with pytest.raises(BadRequestException):
        space.remove_member("UUID")


def test_change_role_of_user(space: Space):
    space.members = {12: MagicMock(role=SpaceRoleValue.ADMIN)}

    space.change_member_role(12, SpaceRoleValue.EDITOR)

    assert space.get_member(12).role == SpaceRoleValue.EDITOR


def test_change_role_of_user_to_same(space: Space):
    space.members = {12: MagicMock(role=SpaceRoleValue.ADMIN)}

    space.change_member_role(12, SpaceRoleValue.ADMIN)

    assert space.get_member(12).role == SpaceRoleValue.ADMIN


def test_change_role_of_user_if_user_not_exist(space: Space):
    space.members = {}

    with pytest.raises(BadRequestException):
        space.change_member_role("UUID", SpaceRoleValue.ADMIN)


def test_add_member_in_personal_space(space: Space):
    space.user_id = MagicMock()

    with pytest.raises(BadRequestException):
        space.add_member(MagicMock())


def test_cannot_change_description_of_personal_space(space: Space):
    space.user_id = MagicMock()

    with pytest.raises(BadRequestException):
        space.update(description="new description")


def test_cannot_change_name_of_personal_space(space: Space):
    space.user_id = MagicMock()

    with pytest.raises(BadRequestException):
        space.update(name="new name")


def test_cannot_change_completion_models_of_personal_space(space: Space):
    space.user_id = MagicMock()

    with pytest.raises(BadRequestException):
        space.update(completion_models=[MagicMock()])


def test_add_group_member(space: Space):
    group = MagicMock(id=uuid4())

    space.add_group_member(group)

    assert group.id in space.group_members
    assert space.group_members[group.id] == group


def test_add_group_member_already_exists(space: Space):
    group_id = uuid4()
    space.group_members = {group_id: MagicMock(id=group_id)}

    with pytest.raises(BadRequestException, match="already a member"):
        space.add_group_member(MagicMock(id=group_id))


def test_cannot_add_group_member_to_personal_space(space: Space):
    space.user_id = MagicMock()  # Makes it a personal space

    with pytest.raises(BadRequestException, match="personal spaces"):
        space.add_group_member(MagicMock(id=uuid4()))


def test_remove_group_member(space: Space):
    group_id = uuid4()
    space.group_members = {group_id: MagicMock(id=group_id)}

    space.remove_group_member(group_id)

    assert group_id not in space.group_members


def test_remove_group_member_not_exists(space: Space):
    space.group_members = {}

    with pytest.raises(BadRequestException, match="not a member"):
        space.remove_group_member(uuid4())


def test_change_group_member_role(space: Space):
    group_id = uuid4()
    space.group_members = {group_id: MagicMock(id=group_id, role=SpaceRoleValue.ADMIN)}

    space.change_group_member_role(group_id, SpaceRoleValue.VIEWER)

    assert space.group_members[group_id].role == SpaceRoleValue.VIEWER


def test_change_group_member_role_not_exists(space: Space):
    space.group_members = {}

    with pytest.raises(BadRequestException, match="not a member"):
        space.change_group_member_role(uuid4(), SpaceRoleValue.ADMIN)


def test_get_group_member(space: Space):
    group_id = uuid4()
    group = MagicMock(id=group_id)
    space.group_members = {group_id: group}

    result = space.get_group_member(group_id)

    assert result == group


def _classification(level: int | None) -> SecurityClassification | None:
    if level is None:
        return None
    return SecurityClassification(
        tenant_id=uuid4(), name=f"K{level}", security_level=level, security_enabled=True
    )


def _model(
    *,
    level: int | None = None,
    can_access: bool = True,
    created_at: datetime | None = None,
    is_org_default: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        can_access=can_access,
        can_be_chosen=can_access,
        security_classification=_classification(level),
        created_at=created_at,
        is_org_default=is_org_default,
    )


def _space_with(
    space: Space, *, completion=(), transcription=(), level: int | None = None
) -> Space:
    """The space as it is loaded: a model whose own classification was lowered
    after it was added is still in it."""
    space._completion_models = list(completion)
    space._transcription_models = list(transcription)
    space.security_classification = _classification(level)
    return space


def test_app_runs_with_models_it_may_use_in_the_space(space: Space):
    completion, transcription = _model(level=2), _model(level=2)
    _space_with(space, completion=[completion], transcription=[transcription], level=2)
    app = SimpleNamespace(
        completion_model=completion, transcription_model=transcription
    )

    space.can_run_app(app)
    space.require_transcription_model(app)


@pytest.mark.parametrize(
    ("model", "in_space"),
    [
        (None, False),
        (_model(level=2), False),
        (_model(level=2, can_access=False), True),
        (_model(level=1), True),
        (_model(level=None), True),
    ],
    ids=["none", "not-in-space", "switched-off", "below-the-space", "unclassified"],
)
def test_only_audio_needs_a_usable_transcription_model(
    space: Space, model: SimpleNamespace | None, in_space: bool
):
    completion = _model(level=2)
    _space_with(
        space,
        completion=[completion],
        transcription=[model] if in_space else [],
        level=2,
    )
    app = SimpleNamespace(completion_model=completion, transcription_model=model)

    space.can_run_app(app)
    with pytest.raises(TranscriptionModelUnavailableException):
        space.require_transcription_model(app)


def test_audio_is_transcribed_by_a_model_above_the_space_or_in_an_unclassified_one(
    space: Space,
):
    above, unclassified = _model(level=3), _model()

    _space_with(space, transcription=[above], level=2)
    space.require_transcription_model(SimpleNamespace(transcription_model=above))

    _space_with(space, transcription=[unclassified])
    space.require_transcription_model(SimpleNamespace(transcription_model=unclassified))


@pytest.mark.parametrize(
    "pick",
    [Space.get_latest_transcription_model, Space.get_default_transcription_model],
    ids=["latest", "default"],
)
def test_only_a_transcription_model_the_space_may_use_is_picked_for_it(
    space: Space, pick: Callable[[Space], object]
):
    usable = _model(level=2, created_at=datetime(2024, 1, 1))
    lowered = _model(level=1, created_at=datetime(2024, 1, 2))
    unclassified = _model(created_at=datetime(2024, 1, 3), is_org_default=True)
    switched_off = _model(level=2, can_access=False, created_at=datetime(2024, 1, 4))

    _space_with(
        space, transcription=[usable, lowered, unclassified, switched_off], level=2
    )
    assert pick(space) is usable

    _space_with(space, transcription=[lowered, unclassified, switched_off], level=2)
    assert pick(space) is None


def test_migrated_fallback_for_knowledge_still_requires_classification(space: Space):
    retired = _model(level=1, is_org_default=True)
    retired.can_be_chosen = False
    _space_with(space, transcription=[retired], level=2)
    assert space.get_default_transcription_model() is None

    retired.security_classification = _classification(2)
    assert space.get_default_transcription_model() is retired
    assert space.get_latest_transcription_model() is None


def test_knowledge_takes_audio_only_with_a_transcription_model_it_may_use(space: Space):
    usable, lowered = _model(level=2), _model(level=1)

    _space_with(space, transcription=[lowered, usable], level=2)
    assert space.require_knowledge_transcription_model() is usable

    _space_with(space, transcription=[lowered], level=2)
    with pytest.raises(KnowledgeTranscriptionModelUnavailableException):
        space.require_knowledge_transcription_model()


@pytest.mark.parametrize(
    ("model", "in_space", "reason"),
    [
        (None, False, NoModelSelectedException),
        (_model(level=2), False, ModelNotAvailableException),
        (_model(level=2, can_access=False), True, ModelNotAvailableException),
        (_model(level=1), True, SecurityClassificationMismatchException),
        (_model(level=None), True, SecurityClassificationMismatchException),
    ],
    ids=["none", "not-in-space", "switched-off", "below-the-space", "unclassified"],
)
def test_app_is_refused_with_the_reason_its_completion_model_gives(
    space: Space,
    model: SimpleNamespace | None,
    in_space: bool,
    reason: type[Exception],
):
    _space_with(space, completion=[model] if in_space else [], level=2)
    app = SimpleNamespace(completion_model=model, transcription_model=None)

    with pytest.raises(reason):
        space.can_run_app(app)
