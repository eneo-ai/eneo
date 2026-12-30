"""Deleting a session removes the files only its questions used.

Uploads and generated images (tool results persisted as files) go with the
conversation unless another question, Assistant, App or App run still uses
them.
"""

import asyncio
from uuid import UUID

import pytest
import sqlalchemy as sa

from eneo.database.database import sessionmanager
from eneo.database.tables.files_table import Files
from eneo.questions.question import QuestionAdd
from tests.integration.fixtures.locks import settle, waits_for


async def _file_exists(file_id: UUID) -> bool:
    async with sessionmanager.session() as session, session.begin():
        return (
            await session.scalar(sa.select(Files.id).where(Files.id == file_id))
        ) is not None


async def test_delete_session_removes_files_only_it_used(db_container, admin_user):
    async with db_container() as container:
        file_service = container.file_service()
        upload = await file_service.save_image_from_bytes(
            b"\x89PNG-upload", name="upload.png", mimetype="image/png"
        )
        generated = await file_service.save_image_from_bytes(
            b"\x89PNG-generated", name="generated_image.png", mimetype="image/png"
        )
        shared = await file_service.save_image_from_bytes(
            b"\x89PNG-shared", name="generated_image.png", mimetype="image/png"
        )
        shared_upload = await file_service.save_image_from_bytes(
            b"\x89PNG-shared-upload", name="shared-upload.png", mimetype="image/png"
        )

        session_service = container.session_service()
        doomed = await session_service.create_session(name="doomed")
        survivor = await session_service.create_session(name="survivor")

        question_repo = container.question_repo()
        await question_repo.add(
            QuestionAdd(
                question="draw",
                answer="here",
                num_tokens_question=0,
                num_tokens_answer=0,
                tenant_id=admin_user.tenant_id,
                session_id=doomed.id,
            ),
            files=[upload, shared_upload],
            generated_files=[generated, shared],
        )
        await question_repo.add(
            QuestionAdd(
                question="reuse",
                answer="same image",
                num_tokens_question=0,
                num_tokens_answer=0,
                tenant_id=admin_user.tenant_id,
                session_id=survivor.id,
            ),
            files=[shared_upload],
            generated_files=[shared],
        )

    async with db_container() as container:
        await container.session_service().delete(doomed.id)

    assert not await _file_exists(generated.id)
    assert not await _file_exists(upload.id)
    # Still referenced by the surviving session's question.
    assert await _file_exists(shared.id)
    assert await _file_exists(shared_upload.id)


@pytest.mark.parametrize("linked_by", ["answer", "saved-version", "follow-up"])
async def test_delete_session_waits_for_a_file_that_is_being_linked(
    db_container, admin_user, linked_by
):
    """A file that joins the conversation while it is deleted goes with it."""

    def question(text: str) -> QuestionAdd:
        return QuestionAdd(
            question=text,
            answer="",
            num_tokens_question=0,
            num_tokens_answer=0,
            tenant_id=admin_user.tenant_id,
            session_id=doomed.id,
        )

    async with db_container() as container:
        file = await container.file_service().save_image_from_bytes(
            b"\x89PNG-late", name="late.png", mimetype="image/png"
        )
        doomed = await container.session_service().create_session(name="doomed")
        asked = await container.question_repo().add(question("draw"))

    deleter_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def delete() -> None:
        async with db_container() as container:
            deleter_pid.set_result(
                await container.session().scalar(sa.text("SELECT pg_backend_pid()"))
            )
            await container.session_service().delete(doomed.id)

    async with db_container() as linking:
        question_repo = linking.question_repo()
        if linked_by == "answer":
            await question_repo.update_with_answer(
                question_id=asked.id,
                tenant_id=admin_user.tenant_id,
                answer="here",
                generated_files=[file],
            )
        elif linked_by == "saved-version":
            await question_repo.add_generated_file(question_id=asked.id, file=file)
        else:
            await question_repo.add(question("and this one"), files=[file])

        deleting = asyncio.create_task(delete())
        try:
            assert await waits_for(linking.session(), deleting, deleter_pid)
        except BaseException:
            await settle(deleting)
            raise

    await asyncio.wait_for(deleting, timeout=10)
    assert not await _file_exists(file.id)
