from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.actors import SpaceAction
from eneo.groups_legacy.group_service import GroupService
from eneo.info_blobs.info_blob_repo import InfoBlobRepository, WebsiteInfoBlobPage
from eneo.info_blobs.info_blob_service import InfoBlobService
from eneo.main.exceptions import (
    NameCollisionException,
    NotFoundException,
    UnauthorizedException,
)


@dataclass
class Setup:
    repo: InfoBlobRepository
    service: InfoBlobService
    group_service: GroupService


@pytest.fixture
def setup():
    repo = AsyncMock()
    group_service = AsyncMock()

    service = InfoBlobService(
        repo=repo,
        space_repo=AsyncMock(),
        user=MagicMock(),
        quota_service=AsyncMock(),
        group_service=group_service,
        update_website_size_service=AsyncMock(),
        space_service=AsyncMock(),
        actor_manager=MagicMock(),
        datastore=AsyncMock(),
        object_content=AsyncMock(),
    )

    setup = Setup(repo=repo, service=service, group_service=group_service)

    return setup


async def test_get_info_blob_does_not_exist(setup: Setup):
    setup.repo.get.return_value = None

    with pytest.raises(NotFoundException, match="InfoBlob not found"):
        await setup.service.get_by_id("non-existant id 1")


async def test_update_info_blob_does_not_exist(setup: Setup):
    setup.repo.get.return_value = None

    with pytest.raises(NotFoundException, match="InfoBlob not found"):
        await setup.service.update_info_blob(MagicMock(id="blob-id", title=None))

    setup.repo.update.assert_not_awaited()


async def test_delete_info_blob_does_not_exist(setup: Setup):
    # With secure delete, we fetch the blob first to validate authorization
    setup.repo.get.return_value = None

    with pytest.raises(NotFoundException, match="InfoBlob not found"):
        await setup.service.delete("UUID")


async def test_get_by_user_empty_list_when_no_info_blobs(setup: Setup):
    setup.repo.get_by_creator.return_value = []
    setup.repo.hydrate_original_availability.return_value = []

    info_blobs_by_user = await setup.service.get_by_user()

    assert info_blobs_by_user == []


async def test_get_by_user_projects_original_availability_after_filtering(setup: Setup):
    included = MagicMock()
    included.model_dump.return_value = {"title": "included"}
    excluded = MagicMock()
    excluded.model_dump.return_value = {"title": "excluded"}
    metadata_filter = MagicMock()
    metadata_filter.model_dump.return_value = {"title": "included"}
    setup.repo.get_by_creator.return_value = [included, excluded]
    setup.repo.hydrate_original_availability.return_value = [included]

    result = await setup.service.get_by_user(metadata_filter=metadata_filter)

    assert result == [included]
    setup.repo.hydrate_original_availability.assert_awaited_once_with([included])


async def test_get_by_website_page_projects_original_availability(setup: Setup):
    website_id = uuid4()
    cursor = uuid4()
    next_cursor = uuid4()
    stored = MagicMock(original_available=False)
    projected = MagicMock(original_available=True)
    setup.service._authorize_website_info_blobs = AsyncMock()
    setup.repo.get_by_website_page.return_value = WebsiteInfoBlobPage(
        items=[stored],
        total_count=7,
        next_cursor=next_cursor,
    )
    setup.repo.hydrate_original_availability.return_value = [projected]

    result = await setup.service.get_by_website_page(
        website_id,
        limit=3,
        cursor=cursor,
    )

    assert result == WebsiteInfoBlobPage(
        items=[projected],
        total_count=7,
        next_cursor=next_cursor,
    )
    setup.service._authorize_website_info_blobs.assert_awaited_once_with(website_id)
    setup.repo.get_by_website_page.assert_awaited_once_with(
        website_id=website_id,
        limit=3,
        cursor=cursor,
        q="",
        prefix="",
    )
    setup.repo.hydrate_original_availability.assert_awaited_once_with([stored])


async def test_website_folder_listing_requires_content_read_permission(setup: Setup):
    website_id = uuid4()
    setup.service.space_service.get_space_by_website.return_value = MagicMock()
    actor = setup.service.actor_manager.get_space_actor_from_space.return_value
    actor.can_read_info_blobs.return_value = False

    with pytest.raises(UnauthorizedException):
        await setup.service.get_website_folders(website_id)

    setup.repo.get_website_folders.assert_not_awaited()


async def test_update_fails_if_info_blob_with_same_name_exists(setup: Setup):
    setup.repo.get_by_title_and_group.return_value = MagicMock()

    with pytest.raises(NameCollisionException):
        await setup.service.update_info_blob(MagicMock())


async def test_update_projects_original_availability_before_returning(setup: Setup):
    current = MagicMock(group_id=None)
    updated = MagicMock()
    projected = MagicMock(original_available=True)
    update = MagicMock(id="blob-id", title=None)
    setup.repo.get.return_value = current
    setup.repo.update.return_value = updated
    setup.repo.hydrate_original_availability.return_value = [projected]
    setup.service._validate = AsyncMock()

    result = await setup.service.update_info_blob(update)

    assert result is projected
    setup.repo.hydrate_original_availability.assert_awaited_once_with([updated])


async def test_add_info_blobs_projects_original_availability_once(setup: Setup):
    published = [MagicMock(), MagicMock()]
    projected = [
        MagicMock(original_available=False),
        MagicMock(original_available=False),
    ]
    setup.service._can_perform_action = AsyncMock()
    setup.service.publish_info_blob_without_validation = AsyncMock(
        side_effect=published
    )
    setup.repo.hydrate_original_availability.return_value = projected

    result = await setup.service.add_info_blobs(
        "group-id",
        [MagicMock(), MagicMock()],
        embedding_model=MagicMock(),
    )

    assert result == projected
    setup.repo.hydrate_original_availability.assert_awaited_once_with(published)


async def test_delete_projects_unavailable_after_reference_removal(setup: Setup):
    current = MagicMock()
    deleted = MagicMock()
    projected = MagicMock(original_available=False)
    setup.repo.get.return_value = current
    setup.repo.delete.return_value = deleted
    setup.repo.hydrate_original_availability.return_value = [projected]
    setup.service._validate = AsyncMock()

    result = await setup.service.delete("blob-id")

    assert result is projected
    setup.repo.hydrate_original_availability.assert_awaited_once_with([deleted])


async def test_update_checks_edit_permission_on_the_stored_blob_before_writing(
    setup: Setup,
):
    current = MagicMock(group_id=None)
    setup.repo.get.return_value = current
    setup.service._validate = AsyncMock(side_effect=UnauthorizedException())

    with pytest.raises(UnauthorizedException):
        await setup.service.update_info_blob(MagicMock(id="blob-id", title=None))

    setup.service._validate.assert_awaited_once_with(current, action=SpaceAction.EDIT)
    setup.repo.update.assert_not_awaited()
