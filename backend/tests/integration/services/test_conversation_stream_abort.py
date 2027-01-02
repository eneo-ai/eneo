"""Integration tests for the chat-stream-abort persistence flow (issue #349).

These tests exercise the new placeholder + update persistence path against a real
PostgreSQL database. The streaming generator and SSE infrastructure are exercised
end-to-end at the unit level (tests/unit/test_chat_stream_abort_persistence.py); this
file focuses on the DB-level behavior that those unit tests can't validate with mocks:

1. The placeholder Question row is durably persisted before any stream begins.
2. The late update_with_answer call correctly updates the same row.
3. The abort-path `persist_partial_question_answer` works through a fresh sessionmanager
   session and refuses to write across tenants (defense-in-depth on the WHERE clause).
4. What a failed turn stored while it answered stays, through every endpoint that asks.
5. An older endpoint tells a client that streams when an answer broke off.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient, Response

from eneo.ai_models.completion_models.completion_model import (
    AssistantConsultation,
    Completion,
    CompletionModelResponse,
    GeneratedFile,
    McpToolReference,
    ResponseType,
    TokenUsage,
)
from eneo.completion_models.domain.execution_budget import ExecutionLimitReached
from eneo.completion_models.domain.skill_activation import (
    SKILL_ACTIVATION_TOOL_NAME,
    ProviderToolCall,
)
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import EmbeddingModels
from eneo.database.tables.assistant_table import Assistants, AssistantSpecialists
from eneo.database.tables.collections_table import CollectionsTable
from eneo.database.tables.info_blobs_table import InfoBlobs, InfoBlobVersionState
from eneo.database.tables.mcp_tool_references_table import (
    McpToolReference as StoredReference,
)
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.spaces_table import SpacesCompletionModels
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.mcp_servers.domain.model_tool_identity import ModelToolIdentity
from eneo.questions.question import QuestionAdd, ToolCallInfo
from eneo.questions.questions_repo import QuestionRepository
from eneo.sessions import session_service
from eneo.sessions.session_service import (
    SessionService,
    persist_final_skill_runtime_state,
    persist_partial_question_answer,
)
from eneo.skills.domain.personal_chat_skill_layers import plan_personal_chat_turn
from eneo.skills.domain.skill import (
    ResolvedSkillBinding,
    SkillActivationEvidenceV2,
    SkillActivationEvidenceV3,
    SkillActivationMode,
    SkillBindingSource,
    SkillRuntimePolicy,
    SkillRuntimeResolution,
    SkillTurnPlan,
)


@dataclass
class QuestionSnapshot:
    id: UUID
    question: str
    answer: str
    answer_status: str | None
    num_tokens_question: int
    num_tokens_answer: int
    tenant_id: UUID
    session_id: UUID | None


async def _create_space(client, bearer_token: str) -> str:
    response = await client.post(
        "/api/v1/spaces/",
        json={"name": f"abort-space-{uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _create_assistant(client, bearer_token: str, space_id: str) -> str:
    response = await client.post(
        "/api/v1/assistants/",
        json={"name": f"abort-assistant-{uuid4().hex[:8]}", "space_id": space_id},
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture
async def default_user(db_container):
    async with db_container() as container:
        user_repo = container.user_repo()
        user = await user_repo.get_user_by_email("test@example.com")
    return user


@pytest.fixture
async def default_user_token(db_container, patch_auth_service_jwt, default_user):
    async with db_container() as container:
        auth_service = container.auth_service()
        token = auth_service.create_access_token_for_user(default_user)
    return token


async def _get_question_row(question_id: UUID) -> QuestionSnapshot | None:
    async with sessionmanager.session() as session, session.begin():
        result = await session.execute(
            sa.select(Questions).where(Questions.id == question_id)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        # Snapshot the fields while the session is still open — otherwise the ORM
        # object becomes detached and attribute access raises.
        return QuestionSnapshot(
            id=row.id,
            question=row.question,
            answer=row.answer,
            answer_status=row.answer_status,
            num_tokens_question=row.num_tokens_question,
            num_tokens_answer=row.num_tokens_answer,
            tenant_id=row.tenant_id,
            session_id=row.session_id,
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_placeholder_persists_user_question_before_stream(
    client, db_container, default_user, default_user_token
):
    """Phase 1: a placeholder row with the user's question and empty answer must be
    durably written to the DB by `create_question_placeholder`. This is the linchpin
    of the fix — if the stream is aborted before the assistant replies, the user's
    message must still be queryable on the next refresh."""

    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="abort-test", assistant_id=UUID(assistant_id)
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="What happens if I press ESC?",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )

    row = await _get_question_row(question_id)
    assert row is not None
    assert row.question == "What happens if I press ESC?"
    assert row.answer == ""
    assert row.num_tokens_question == 0
    assert row.num_tokens_answer == 0
    assert row.tenant_id == default_user.tenant_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_new_session_rolls_back_when_first_question_insert_fails(
    db_container,
    default_user,
    monkeypatch: pytest.MonkeyPatch,
):
    async with sessionmanager.session() as count_session, count_session.begin():
        before = await count_session.scalar(
            sa.select(sa.func.count())
            .select_from(Sessions)
            .where(Sessions.user_id == default_user.id)
        )

    async def fail_question_insert(*args, **kwargs):
        raise RuntimeError("placeholder insert failed")

    monkeypatch.setattr(QuestionRepository, "add", fail_question_insert)
    async with db_container() as container:
        session_service = container.session_service()
        with pytest.raises(RuntimeError, match="placeholder insert failed"):
            await session_service.create_session_with_question_placeholder(
                name="must-not-survive",
                question="first question",
            )

    async with sessionmanager.session() as count_session, count_session.begin():
        after = await count_session.scalar(
            sa.select(sa.func.count())
            .select_from(Sessions)
            .where(Sessions.user_id == default_user.id)
        )
    assert after == before


@pytest.mark.integration
@pytest.mark.asyncio
async def test_complete_question_with_answer_updates_existing_row(
    client, db_container, default_user, default_user_token
):
    """Phase 2 (normal completion): the placeholder row is updated in-place, not
    duplicated."""

    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="abort-test", assistant_id=UUID(assistant_id)
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="hi",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )

        image = await container.file_service().save_image_from_bytes(_IMAGE)
        sources = _tool_call_with_a_source().mcp_tool_references
        assert sources
        await session_service.complete_question_with_answer(
            question_id=question_id,
            mcp_tool_references=sources,
            answer="hello back",
            num_tokens_question=5,
            num_tokens_answer=3,
            completion_model=None,
            info_blob_chunks=[],
            generated_files=[image],
            logging_details=None,
            tool_calls=None,
        )

    # The generator may start its backup save if cancellation arrived as
    # the commit was returning. The finished answer must still win.
    await persist_partial_question_answer(
        tenant_id=default_user.tenant_id,
        question_id=question_id,
        answer="hello",
        num_tokens_answer=1,
        generated_files=[image],
        mcp_tool_references=_tool_call_with_a_source().mcp_tool_references,
    )
    row = await _get_question_row(question_id)
    assert row is not None
    assert row.question == "hi"
    assert row.answer == "hello back"
    assert row.answer_status == "complete"
    assert row.num_tokens_question == 5
    assert row.num_tokens_answer == 3

    async with db_container() as container:
        saved = await container.question_repo().get_for_tenant(
            id=question_id, tenant_id=default_user.tenant_id
        )
        assert saved is not None
        assert [file.id for file in saved.generated_files] == [image.id]

    # Only the winning save may attach sources or create a row.
    async with sessionmanager.session() as session, session.begin():
        stored_ids = await session.scalars(
            sa.select(StoredReference.id).where(
                StoredReference.question_id == question_id
            )
        )
        assert list(stored_ids) == [sources[0].id]
        result = await session.execute(
            sa.select(sa.func.count())
            .select_from(Questions)
            .where(Questions.session_id == chat_session.id)
        )
        assert result.scalar_one() == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_persist_partial_question_answer_writes_via_fresh_session(
    client, db_container, default_user, default_user_token
):
    """Phase 2 (abort path): the fire-and-forget helper uses a fresh DB session and
    correctly updates the answer text + token count on the existing placeholder."""

    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="abort-test", assistant_id=UUID(assistant_id)
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="why did it stop?",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )

    # Simulate the streaming generator's `finally`: open a fresh session
    # (sessionmanager.session()) and update with the partial answer.
    await persist_partial_question_answer(
        tenant_id=default_user.tenant_id,
        question_id=question_id,
        answer="partial reply before the user pressed ESC",
        num_tokens_answer=9,
        tool_calls=[
            ToolCallInfo(
                server_name="policy",
                tool_name="read",
                result="Recorded policy",
                upload_free_reference_ids=(),
            ),
            ToolCallInfo(
                server_name="unknown", tool_name="read", result="Unverified result"
            ),
        ],
        completion_model_id=None,
    )

    row = await _get_question_row(question_id)
    assert row is not None
    assert row.question == "why did it stop?"
    assert row.answer == "partial reply before the user pressed ESC"
    assert row.answer_status == "incomplete"
    assert row.num_tokens_answer == 9

    async with db_container() as container:
        repo = QuestionRepository(container.session(), include_user_uploads=False)
        saved = await repo.get_for_tenant(
            id=question_id, tenant_id=default_user.tenant_id
        )
        assert saved is not None
        assert [step.result for step in saved.tool_calls or []] == [
            "Recorded policy",
            None,
        ]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [True, False], ids=["finished", "partial"])
async def test_an_answer_is_saved_without_what_was_deleted_meanwhile(
    client, db_container, default_user, default_user_token, finished
):
    """A crawl or an editor can delete a document while an answer cites it, and
    its owner an image as soon as it has been made."""
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        db = container.session()
        embedding_model = (await db.scalars(sa.select(EmbeddingModels).limit(1))).one()
        collection = CollectionsTable(
            name="Opening hours",
            size=0,
            user_id=default_user.id,
            tenant_id=default_user.tenant_id,
            embedding_model_id=embedding_model.id,
            space_id=UUID(space_id),
        )
        db.add(collection)
        await db.flush()
        document = InfoBlobs(
            title="hours.txt",
            text="Open 8-16",
            size=9,
            source_id=uuid4(),
            version_state=InfoBlobVersionState.ACTIVE.value,
            user_id=default_user.id,
            tenant_id=default_user.tenant_id,
            group_id=collection.id,
            embedding_model_id=embedding_model.id,
        )
        db.add(document)
        await db.flush()
        document_id = document.id
        session_service = container.session_service()
        question_id, _ = await session_service.create_question_placeholder(
            question="When are you open?",
            session=await session_service.create_session(
                name="abort-test", assistant_id=UUID(assistant_id)
            ),
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )
        images = [
            await container.file_service().save_image_from_bytes(_IMAGE)
            for _ in range(2)
        ]
    async with db_container() as container:
        await container.file_service().delete_file(images[0].id)

    step = ToolCallInfo(
        server_name="images",
        tool_name="draw",
        tool_call_id="call-1",
        generated_file_ids=[image.id for image in images],
    )
    deleted_id = uuid4()
    sources = [
        InfoBlobChunkInDBWithScore(
            id=uuid4(),
            text="Open 8-16",
            chunk_no=0,
            info_blob_id=info_blob_id,
            info_blob_title="hours.txt",
            tenant_id=default_user.tenant_id,
            score=0.9,
        )
        for info_blob_id in (deleted_id, document_id)
    ]
    if finished:
        async with db_container() as container:
            linked = await container.session_service().complete_question_with_answer(
                question_id=question_id,
                answer="We are open 8-16",
                num_tokens_question=4,
                num_tokens_answer=6,
                info_blob_chunks=sources,
                generated_files=images,
                tool_calls=[step],
            )
        assert [file.id for file in linked] == [images[1].id]
    else:
        await persist_partial_question_answer(
            tenant_id=default_user.tenant_id,
            question_id=question_id,
            answer="We are open 8-16",
            num_tokens_answer=6,
            info_blob_chunks=sources,
            generated_files=images,
            tool_calls=[step],
        )

    async with db_container() as container:
        saved = await container.question_repo().get_for_tenant(
            id=question_id, tenant_id=default_user.tenant_id
        )
    assert saved is not None
    assert saved.answer == "We are open 8-16"
    assert [source.id for source in saved.info_blobs] == [document_id]
    assert [file.id for file in saved.generated_files] == [images[1].id]
    # The result names an image by its place among these ids, so they all stay.
    assert [call.generated_file_ids for call in saved.tool_calls or []] == [
        step.generated_file_ids
    ]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_frozen_skill_evidence_is_deferred_from_conversation_reads(
    client,
    db_container,
    default_user,
    default_user_token,
):
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)
    binding = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=uuid4(),
        slug="payroll",
        revision_number=3,
        current_revision_number=3,
        display_name="Payroll",
        instructions="Use the payroll handbook.",
        content_digest="a" * 64,
        position=0,
        source=SkillBindingSource.SPACE,
    )
    plan = SkillTurnPlan.create(
        base_instructions="Base",
        resolution=SkillRuntimeResolution(eligible=(binding,), blocked=()),
        policy=SkillRuntimePolicy(
            selective_activation_enabled=False,
            max_attached_skills=100,
            context_share_percent=10,
            max_activations_per_turn=10,
        ),
    )
    runtime = plan.to_activation_runtime(
        selected_model_route="openai/gpt-4o",
        max_input_tokens=128_000,
        supports_tool_calling=True,
    )
    evidence = plan.activation_evidence(
        selected_model_id=uuid4(),
        selected_model_route="openai/gpt-4o",
        snapshot=runtime.snapshot(),
    )

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="abort-evidence-test",
            assistant_id=UUID(assistant_id),
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="What happens if I stop this answer?",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
            skill_activation=evidence,
        )
        await session_service.create_question_placeholder(
            question="A second turn without activation evidence",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )

    async with db_container() as container:
        session = container.session()
        assert session.bind is not None
        sync_engine = session.bind.sync_engine
        conversation_statements: list[str] = []

        def capture_conversation_statement(
            _connection,
            _cursor,
            statement,
            _parameters,
            _context,
            _executemany,
        ) -> None:
            if "from questions" in statement.lower():
                conversation_statements.append(statement)

        sa.event.listen(
            sync_engine,
            "before_cursor_execute",
            capture_conversation_statement,
        )
        try:
            hydrated_session = await container.session_repo().get(chat_session.id)
        finally:
            sa.event.remove(
                sync_engine,
                "before_cursor_execute",
                capture_conversation_statement,
            )

    assert hydrated_session is not None
    assert len(hydrated_session.questions) == 2
    assert all(
        question.skill_activation is None for question in hydrated_session.questions
    )
    assert conversation_statements
    assert all(
        "skill_activation" not in statement for statement in conversation_statements
    )

    async with db_container() as container:
        hydrated = await container.question_repo().get_with_skill_activation(
            id=question_id,
            tenant_id=default_user.tenant_id,
        )
    assert hydrated is not None
    assert hydrated.skill_activation == evidence

    async with db_container() as container:
        cross_tenant = await container.question_repo().get_with_skill_activation(
            id=question_id,
            tenant_id=uuid4(),
        )
    assert cross_tenant is None

    await persist_partial_question_answer(
        tenant_id=default_user.tenant_id,
        question_id=question_id,
        answer="Partial answer",
        num_tokens_answer=3,
        completion_model_id=None,
    )

    async with db_container() as container:
        after_abort = await container.question_repo().get_with_skill_activation(
            id=question_id,
            tenant_id=default_user.tenant_id,
        )
    assert after_abort is not None
    assert after_abort.answer == "Partial answer"
    assert after_abort.skill_activation == evidence


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["placeholder", "answer", "abort"])
async def test_personal_layer_evidence_round_trips_to_turn_diagnostics(
    client,
    db_container,
    default_user,
    default_user_token,
    finish,
):
    """Personal-layer and prepared reference evidence survive final/partial writes."""
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)
    own = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=UUID(space_id),
        slug="svar",
        revision_number=1,
        current_revision_number=1,
        display_name="Svar",
        instructions="Svara kort.",
        content_digest="c" * 64,
        position=0,
        source=SkillBindingSource.SPACE,
    )
    organisation = ()
    personal = (own,)
    identity = ModelToolIdentity("search__query", uuid4(), "query", "web_search")
    if finish != "placeholder":
        helper = replace(
            own,
            skill_id=uuid4(),
            skill_revision_id=uuid4(),
            skill_space_id=uuid4(),
            source=SkillBindingSource.ORGANIZATION,
            instructions="Organisation helper instructions.",
        )
        root = replace(
            helper,
            skill_id=uuid4(),
            skill_revision_id=uuid4(),
            instructions=f"Use [Helper](eneo-skill:{helper.skill_id}@{helper.skill_revision_id}).",
            dependencies=(helper,),
        )
        own = replace(own, instructions="Use [Search](eneo-function:web_search).")
        on_demand = replace(
            own,
            skill_id=uuid4(),
            skill_revision_id=uuid4(),
            position=1,
            instructions=f"Use [Time](eneo-mcp:{uuid4()}).",
            activation_mode=SkillActivationMode.ON_DEMAND,
        )
        organisation = (root,)
        personal = (own, on_demand)
    plan = plan_personal_chat_turn(
        base_instructions="Base",
        organisation=SkillRuntimeResolution(eligible=organisation, blocked=()),
        personal=SkillRuntimeResolution(eligible=personal, blocked=()),
        policy=SkillRuntimePolicy(
            selective_activation_enabled=finish != "placeholder",
            max_attached_skills=100,
            context_share_percent=10,
            max_activations_per_turn=10,
        ),
        holds_permission=True,
        model_route="openai/gpt-4o",
        max_input_tokens=128_000,
        supports_tool_calling=True,
        prompt_files=(),
    )
    runtime = plan.to_activation_runtime(
        selected_model_route="openai/gpt-4o",
        max_input_tokens=128_000,
        supports_tool_calling=True,
    )
    evidence = plan.activation_evidence(
        selected_model_id=uuid4(),
        selected_model_route="openai/gpt-4o",
        snapshot=runtime.snapshot(),
    )
    assert isinstance(
        evidence,
        SkillActivationEvidenceV2
        if finish == "placeholder"
        else SkillActivationEvidenceV3,
    )

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="personal-layer-evidence-test",
            assistant_id=UUID(assistant_id),
        )
        question_id, _ = await session_service.create_question_placeholder(
            question="Hur ska du svara?",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
            skill_activation=evidence,
        )

    if finish != "placeholder":
        runtime.prepare_reference_tools((identity,), rendered_prompt=runtime.prompt)
        candidate = next(
            item
            for item in plan.available
            if item.binding.skill_id == on_demand.skill_id
        )
        runtime.apply_provider_tool_calls(
            calls=(
                ProviderToolCall(
                    call_id="activate",
                    name=SKILL_ACTIVATION_TOOL_NAME,
                    arguments=f'{{"skill_key":"{candidate.activation_key}"}}',
                ),
            ),
            messages=[{"role": "system", "content": runtime.prompt}],
        )
        evidence = plan.activation_evidence(
            selected_model_id=evidence.selected_model_id,
            selected_model_route="openai/gpt-4o",
            snapshot=runtime.snapshot(),
        )
        assert isinstance(evidence, SkillActivationEvidenceV3)
        assert evidence.accepted == (candidate.activation_key,)
        assert [item.skill_revision_id for item in evidence.helpers] == [
            helper.skill_revision_id
        ]
        assert evidence.reference_tools == (identity,)
        assert evidence.references_prepared
        assert "unavailable for this turn" in runtime.prompt
        if finish == "answer":
            async with db_container() as container:
                await container.session_service().complete_question_with_answer(
                    question_id=question_id,
                    answer="Finished answer",
                    num_tokens_question=10,
                    num_tokens_answer=2,
                    info_blob_chunks=[],
                    skill_activation=evidence,
                )
        else:
            await persist_partial_question_answer(
                tenant_id=default_user.tenant_id,
                question_id=question_id,
                answer="Partial answer",
                num_tokens_answer=2,
                skill_activation=evidence,
            )

    async with db_container() as container:
        hydrated = await container.question_repo().get_with_skill_activation(
            id=question_id,
            tenant_id=default_user.tenant_id,
        )
    assert hydrated is not None
    assert hydrated.skill_activation == evidence

    diagnostics = await client.get(
        f"/api/v1/conversations/{chat_session.id}/messages/{question_id}/diagnostics/",
        headers={"Authorization": f"Bearer {default_user_token}"},
    )
    assert diagnostics.status_code == 200, diagnostics.text
    stored = diagnostics.json()["skill_activation"]
    assert stored["version"] == (2 if finish == "placeholder" else 3)
    assert stored["personal_layer"]["status"] == "applied"
    assert [
        reference["skill_id"] for reference in stored["personal_layer"]["references"]
    ] == [str(item.skill_id) for item in personal]
    assert "Svara kort." not in diagnostics.text
    assert "Organisation helper instructions." not in diagnostics.text
    assert stored == evidence.model_dump(mode="json")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_provider_failure_evidence_survives_request_transaction_rollback(
    client,
    db_container,
    default_user,
    default_user_token,
):
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)
    binding = ResolvedSkillBinding(
        skill_id=uuid4(),
        skill_revision_id=uuid4(),
        current_revision_id=uuid4(),
        skill_space_id=uuid4(),
        slug="payroll",
        revision_number=3,
        current_revision_number=3,
        display_name="Payroll",
        instructions="Use the payroll handbook.",
        content_digest="a" * 64,
        position=0,
        source=SkillBindingSource.SPACE,
        activation_mode=SkillActivationMode.ON_DEMAND,
    )
    plan = SkillTurnPlan.create(
        base_instructions="Base",
        resolution=SkillRuntimeResolution(eligible=(binding,), blocked=()),
        policy=SkillRuntimePolicy(
            selective_activation_enabled=True,
            max_attached_skills=100,
            context_share_percent=100,
            max_activations_per_turn=10,
        ),
    )
    runtime = plan.to_activation_runtime(
        selected_model_route="openai/gpt-4o",
        max_input_tokens=128_000,
        supports_tool_calling=True,
    )
    model_id = uuid4()
    initial_snapshot = runtime.snapshot()

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="provider-failure-evidence",
            assistant_id=UUID(assistant_id),
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="Use the payroll procedure",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
            skill_provenance=plan.active_provenance(initial_snapshot),
            skill_activation=plan.activation_evidence(
                selected_model_id=model_id,
                selected_model_route="openai/gpt-4o",
                snapshot=initial_snapshot,
            ),
        )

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
    final_snapshot = runtime.snapshot()

    # Model the request dependency: a provider error unwinds and rolls back the
    # request transaction after the failure handler has persisted final evidence.
    with pytest.raises(RuntimeError, match="provider failed"):
        async with sessionmanager.session() as request_session:
            async with request_session.begin():
                await request_session.execute(
                    sa.select(Questions.id).where(Questions.id == question_id)
                )
                await persist_final_skill_runtime_state(
                    tenant_id=default_user.tenant_id,
                    question_id=question_id,
                    skill_provenance=plan.active_provenance(final_snapshot),
                    skill_activation=plan.activation_evidence(
                        selected_model_id=model_id,
                        selected_model_route="openai/gpt-4o",
                        snapshot=final_snapshot,
                    ),
                )
                raise RuntimeError("provider failed")

    async with db_container() as container:
        persisted = await container.question_repo().get_with_skill_activation(
            id=question_id,
            tenant_id=default_user.tenant_id,
        )

    assert persisted is not None
    assert persisted.skill_activation is not None
    assert persisted.skill_activation.accepted == ("skill-1",)
    assert persisted.skill_activation.activation_rounds == 1
    assert persisted.skill_provenance[0].skill_revision_id == (
        binding.skill_revision_id
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_persist_partial_question_answer_refuses_cross_tenant_write(
    client, db_container, default_user, default_user_token
):
    """Tenancy guard: even if a caller fabricates a question_id, the WHERE-clause
    tenant filter must prevent any update under another tenant's id."""

    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        session_service = container.session_service()
        chat_session = await session_service.create_session(
            name="abort-test", assistant_id=UUID(assistant_id)
        )
        (
            question_id,
            _question_created_at,
        ) = await session_service.create_question_placeholder(
            question="real tenant's question",
            session=chat_session,
            files=None,
            assistant_id=UUID(assistant_id),
            completion_model=None,
        )

    # A different tenant tries to overwrite the real tenant's row via the helper.
    # Must NOT raise (it's best-effort), but must NOT update either.
    foreign_tenant_id = uuid4()
    assert foreign_tenant_id != default_user.tenant_id
    await persist_partial_question_answer(
        tenant_id=foreign_tenant_id,
        question_id=question_id,
        answer="cross-tenant attempt",
        num_tokens_answer=99,
    )

    row = await _get_question_row(question_id)
    assert row is not None
    assert row.answer == "", "cross-tenant write must be filtered out by WHERE clause"
    assert row.num_tokens_answer == 0


_TEXT = Completion(response_type=ResponseType.TEXT, text="Here is the chart. ")
_IMAGE = b"a generated image"
_FAILURE = Completion(
    response_type=ResponseType.ERROR,
    error="The AI provider could not be reached.",
    error_code=503,
    error_reason="provider_unreachable",
    stop=True,
)
# The provider's content filter ends the stream as a finished answer ends it.
_FILTERED = Completion(
    text="",
    stop=True,
    finish_reason="content_filter",
    usage=TokenUsage(prompt_tokens=30, completion_tokens=7),
)
# Eneo stops the turn where it stands, and saves what it had in a transaction of its own.
_LIMIT = ExecutionLimitReached("tool_calls")
_SOURCE = "https://example.test/opening-hours"
# A server can send a character that the database does not take.
_SOURCE_TEXT = "Open\x008-16"
_SOURCE_META = {"title": "Opening\x00hours"}


def _tool_call_with_a_source() -> Completion:
    return Completion(
        response_type=ResponseType.TOOL_CALL,
        mcp_tool_references=[
            McpToolReference(
                id=uuid4(),
                tool_call_id="call-1",
                mcp_tool_name="search",
                uri=_SOURCE,
                mime_type="text/plain",
                content=_SOURCE_TEXT,
                meta=_SOURCE_META,
                order=0,
            )
        ],
    )


def _specialist_step(*, question: str = "", source: str = "") -> Completion:
    return Completion(
        response_type=ResponseType.CONSULTATION,
        consultations=[
            AssistantConsultation(
                id=uuid4(),
                ordinal=1,
                assistant_id=uuid4(),
                assistant_name="Opening hours",
                question=question,
                references=[
                    McpToolReference(
                        id=uuid4(),
                        tool_call_id="call-1",
                        mcp_tool_name="search",
                        uri=_SOURCE,
                        mime_type="text/plain",
                        content=source,
                        meta={},
                        order=0,
                    )
                ],
            )
        ],
    )


def _generated_image() -> Completion:
    # A new one for each answer: the turn writes the stored file to it.
    return Completion(
        response_type=ResponseType.FILES,
        image=GeneratedFile(data=_IMAGE, mime_type="image/png"),
    )


@pytest.fixture
async def answer(
    monkeypatch,
) -> list[Completion | Exception | Callable[[], Awaitable[None]]]:
    """What the model gives for the next question; an exception is raised, and a
    function is what someone else does at that moment."""
    chunks: list[Completion | Exception | Callable[[], Awaitable[None]]] = []

    async def get_response(self: CompletionService, *, model, **kwargs):
        async def stream():
            for chunk in chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                if not isinstance(chunk, Completion):
                    await chunk()
                    continue
                yield replace(chunk)

        return CompletionModelResponse(
            completion=stream(),
            model=model,
            extended_logging=None,
            total_token_count=1,
            usage=None,
        )

    monkeypatch.setattr(CompletionService, "get_response", get_response)
    return chunks


@pytest.fixture
def slow_partial_save(monkeypatch) -> None:
    """Saving what a stopped turn had answered takes a moment."""

    async def save(**answer: Any) -> None:
        await asyncio.sleep(0.2)
        await persist_partial_question_answer(**answer)

    monkeypatch.setattr(session_service, "persist_partial_question_answer", save)


@pytest.fixture
async def assistant_with_specialist(
    client, db_container, default_user_token, completion_model_factory
) -> str:
    space_id = await _create_space(client, default_user_token)
    lead, specialist = [
        await _create_assistant(client, default_user_token, space_id) for _ in range(2)
    ]
    async with db_container() as container:
        db = container.session()
        model = await completion_model_factory(db, f"lead-{uuid4().hex[:8]}")
        model.supports_tool_calling = True
        db.add(
            SpacesCompletionModels(
                space_id=UUID(space_id), completion_model_id=model.id
            )
        )
        db.add(
            AssistantSpecialists(
                assistant_id=UUID(lead), specialist_id=UUID(specialist)
            )
        )
        await db.execute(
            sa.update(Assistants)
            .where(Assistants.id.in_([UUID(lead), UUID(specialist)]))
            .values(completion_model_id=model.id, published=True)
        )
    return lead


async def _ask(
    app: Any, url: str, *, when_told: Callable[[], Awaitable[None]], **request: Any
) -> Response:
    """Ask, and run `when_told` at the moment the client is sent a failure.

    An ordinary test client gets a streamed answer when it is complete, too late to
    see whether the answer had been saved by then."""

    async def watched(scope: Any, receive: Any, send: Any) -> None:
        async def watched_send(message: Any) -> None:
            if b"event: error" in message.get("body", b""):
                await when_told()
            await send(message)

        await app(scope, receive, watched_send)

    async with AsyncClient(
        transport=ASGITransport(app=watched), base_url="http://test.local"
    ) as client:
        return await client.post(url, **request)


async def _assert_image_downloads(
    client: AsyncClient, headers: dict[str, str], file_id: str
) -> None:
    link = await client.post(
        f"/api/v1/files/{file_id}/signed-url/",
        json={"expires_in": 60},
        headers=headers,
    )
    assert link.status_code == 200, link.text
    assert (await client.get(link.json()["url"])).content == _IMAGE


async def _read_last_message(
    client: AsyncClient, assistant_id: str, headers: dict[str, str]
) -> dict[str, Any]:
    [conversation] = (
        await client.get(
            "/api/v1/conversations/",
            params={"assistant_id": assistant_id},
            headers=headers,
        )
    ).json()["items"]
    history = await client.get(
        f"/api/v1/conversations/{conversation['id']}/", headers=headers
    )
    assert history.status_code == 200, history.text
    return history.json()["messages"][-1]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
@pytest.mark.parametrize(
    "endpoint", ["assistant", "assistant-follow-up", "conversation"]
)
@pytest.mark.parametrize(
    ("text", "file", "failure", "status", "code"),
    [
        pytest.param(
            True, True, _FAILURE, 503, "provider_unreachable", id="text-file-failure"
        ),
        pytest.param(
            False, True, _FAILURE, 503, "provider_unreachable", id="file-failure"
        ),
        pytest.param(
            True, False, _FAILURE, 503, "provider_unreachable", id="text-failure"
        ),
        pytest.param(
            True,
            True,
            _FILTERED,
            400,
            "provider_rejected_request",
            id="text-file-filtered",
        ),
        pytest.param(
            False,
            False,
            _FILTERED,
            400,
            "provider_rejected_request",
            id="filtered-before-any-text",
        ),
        pytest.param(
            True, True, _LIMIT, 422, "execution_limit_tool_calls", id="text-file-limit"
        ),
        pytest.param(True, True, None, 200, None, id="success"),
    ],
)
async def test_a_failed_turn_keeps_what_it_had_answered(
    app,
    client,
    default_user_token,
    assistant_with_specialist,
    answer,
    slow_partial_save,
    endpoint,
    stream,
    text,
    file,
    failure,
    status,
    code,
):
    headers = {"Authorization": f"Bearer {default_user_token}"}
    asked = f"/api/v1/assistants/{assistant_with_specialist}/sessions/"
    question = {"question": "Draw the chart.", "stream": stream}
    if endpoint == "assistant-follow-up":
        answer[:] = [_TEXT]
        first = await client.post(asked, json={"question": "Hello"}, headers=headers)
        assert first.status_code == 200, first.text
        asked = f"{asked}{first.json()['session_id']}/"
    elif endpoint == "conversation":
        asked = "/api/v1/conversations/"
        question["assistant_id"] = assistant_with_specialist

    answer[:] = [
        *([_tool_call_with_a_source(), _TEXT] if text else []),
        *([_generated_image()] if file else []),
        *([failure] if failure else []),
    ]
    read: list[dict[str, Any]] = []

    async def read_answer() -> None:
        read.append(
            await _read_last_message(client, assistant_with_specialist, headers)
        )

    response = await _ask(
        app, asked, when_told=read_answer, json=question, headers=headers
    )

    if stream:
        assert response.status_code == 200, response.text
        # A client that is told of a failure may open the conversation at once.
        assert len(read) == (failure is not None)
    else:
        assert response.status_code == status, response.text
        assert response.json().get("code") == code
    if not read:
        await read_answer()
    [message] = read
    assert message["question"] == "Draw the chart."
    assert message["answer"] == (_TEXT.text if text else "")
    assert message["answer_status"] == ("incomplete" if failure else "complete")
    assert [
        (source["uri"], source["content"], source["meta"])
        for source in message["mcp_tool_references"]
    ] == (
        [(_SOURCE, r"Open\u00008-16", {"title": r"Opening\u0000hours"})] if text else []
    )
    assert len(message["generated_files"]) == file
    for stored in message["generated_files"]:
        await _assert_image_downloads(client, headers, stored["id"])


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, _FAILURE], ids=["success", "failure"])
@pytest.mark.parametrize(
    "written",
    [
        pytest.param(
            lambda text: Completion(response_type=ResponseType.TEXT, text=text),
            id="answer",
        ),
        pytest.param(
            lambda text: Completion(
                response_type=ResponseType.REASONING, reasoning_content=text
            ),
            id="reasoning",
        ),
        pytest.param(
            lambda text: _specialist_step(question=text), id="question-to-specialist"
        ),
        pytest.param(
            lambda text: _specialist_step(source=text), id="source-of-specialist"
        ),
    ],
)
async def test_a_character_the_database_refuses_does_not_lose_the_answer(
    client, default_user_token, assistant_with_specialist, answer, written, failure
):
    headers = {"Authorization": f"Bearer {default_user_token}"}
    answer[:] = [written("8\x0016"), _TEXT, *([failure] if failure else [])]

    response = await client.post(
        "/api/v1/conversations/",
        json={
            "question": "When is it open?",
            "assistant_id": assistant_with_specialist,
            "stream": True,
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert ("event: error" in response.text) is (failure is not None)
    message = await _read_last_message(client, assistant_with_specialist, headers)
    assert message["answer"].endswith(_TEXT.text)
    # Shown as it was written, so that no digits or words are joined.
    assert json.dumps(r"8\u000016").strip('"') in json.dumps(message)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_whole_answer_with_a_character_the_database_refuses_is_stored(
    client, db_container, default_user, default_user_token
):
    """Services and helper assistants store the question with its answer at once."""
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)

    async with db_container() as container:
        session = await container.session_service().create_session(
            name="Opening hours", assistant_id=UUID(assistant_id)
        )
        stored = await container.question_repo().add(
            QuestionAdd(
                tenant_id=default_user.tenant_id,
                session_id=session.id,
                question="Open 8\x0016?",
                answer="Yes, 8\x0016.",
                num_tokens_question=1,
                num_tokens_answer=1,
            )
        )

    assert stored is not None
    assert (stored.question, stored.answer) == (r"Open 8\u000016?", r"Yes, 8\u000016.")


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stream", "failure", "another_image"),
    [
        pytest.param(True, None, False, id="stream"),
        pytest.param(True, _FAILURE, False, id="stream-failure"),
        pytest.param(False, None, False, id="json-none-left"),
        pytest.param(False, None, True, id="json-second-survives"),
    ],
)
@pytest.mark.parametrize("endpoint", ["assistant", "conversation"])
async def test_a_client_may_delete_an_image_as_soon_as_it_is_there(
    client,
    default_user_token,
    assistant_with_specialist,
    answer,
    endpoint,
    stream,
    failure,
    another_image,
):
    headers = {"Authorization": f"Bearer {default_user_token}"}

    async def delete_image() -> None:
        listed = await client.get("/api/v1/files/", headers=headers)
        [image] = listed.json()["items"]
        deleted = await client.delete(f"/api/v1/files/{image['id']}/", headers=headers)
        assert deleted.status_code == 204, deleted.text

    answer[:] = [
        _TEXT,
        _generated_image(),
        delete_image,
        *([_generated_image()] if another_image else []),
        *([failure] if failure else []),
    ]
    response = await client.post(
        "/api/v1/conversations/"
        if endpoint == "conversation"
        else f"/api/v1/assistants/{assistant_with_specialist}/sessions/",
        json={
            "question": "Draw the chart.",
            "stream": stream,
            **(
                {"assistant_id": assistant_with_specialist}
                if endpoint == "conversation"
                else {}
            ),
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text
    message = await _read_last_message(client, assistant_with_specialist, headers)
    assert message["answer"] == _TEXT.text
    stored = message["generated_files"]
    assert len(stored) == int(another_image)
    if stream:
        assert ("event: error" in response.text) is (failure is not None)
        return

    # A JSON caller only sees the answer once saving is done. All files it
    # advertises must still be attached when the conversation is opened.
    returned = response.json()["generated_files"]
    assert [file["id"] for file in returned] == [file["id"] for file in stored]
    for file in returned:
        await _assert_image_downloads(client, headers, file["id"])


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [None, _FAILURE, _LIMIT], ids=["success", "failure", "limit"]
)
@pytest.mark.parametrize("endpoint", ["assistant", "conversation"])
async def test_a_conversation_deleted_during_its_answer_takes_the_image_with_it(
    client,
    default_user_token,
    assistant_with_specialist,
    answer,
    endpoint,
    failure,
):
    headers = {"Authorization": f"Bearer {default_user_token}"}

    async def images() -> list[dict[str, Any]]:
        listed = await client.get("/api/v1/files/", headers=headers)
        assert listed.status_code == 200, listed.text
        return listed.json()["items"]

    async def delete_conversation() -> None:
        assert len(await images()) == 1
        [conversation] = (
            await client.get(
                "/api/v1/conversations/",
                params={"assistant_id": assistant_with_specialist},
                headers=headers,
            )
        ).json()["items"]
        deleted = await client.delete(
            f"/api/v1/conversations/{conversation['id']}/", headers=headers
        )
        assert deleted.status_code == 204, deleted.text

    answer[:] = [
        _TEXT,
        _generated_image(),
        delete_conversation,
        *([failure] if failure else []),
    ]
    question = {"question": "Draw the chart."}
    if endpoint == "conversation":
        await client.post(
            "/api/v1/conversations/",
            json={
                **question,
                "assistant_id": assistant_with_specialist,
                "stream": True,
            },
            headers=headers,
        )
    else:
        await client.post(
            f"/api/v1/assistants/{assistant_with_specialist}/sessions/",
            json=question,
            headers=headers,
        )

    assert await images() == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_failed_turn_is_told_once_when_the_first_save_fails(
    app,
    client,
    default_user_token,
    assistant_with_specialist,
    answer,
    slow_partial_save,
    monkeypatch,
):
    async def fail(self: SessionService, **kwargs: Any) -> None:
        raise RuntimeError("The database is gone.")

    monkeypatch.setattr(SessionService, "complete_question_with_answer", fail)
    answer[:] = [_TEXT, _FAILURE]
    headers = {"Authorization": f"Bearer {default_user_token}"}
    read: list[str] = []

    async def read_answer() -> None:
        message = await _read_last_message(client, assistant_with_specialist, headers)
        read.append(message["answer"])

    response = await _ask(
        app,
        f"/api/v1/assistants/{assistant_with_specialist}/sessions/",
        when_told=read_answer,
        json={"question": "Draw the chart.", "stream": True},
        headers=headers,
    )

    assert "provider_unreachable" in response.text
    # Told once, and by then the second try has saved it.
    assert read == [_TEXT.text]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", [False, True], ids=["first", "follow-up"])
@pytest.mark.parametrize(
    ("failure", "code", "reason"),
    [
        (_FAILURE, "provider_unreachable", _FAILURE.error),
        (
            _FILTERED,
            "provider_rejected_request",
            "The AI provider's content filter stopped the answer.",
        ),
    ],
    ids=["unreachable", "filtered"],
)
async def test_an_integration_that_streams_is_told_that_the_answer_broke_off(
    client,
    db_container,
    default_user_token,
    completion_model_factory,
    answer,
    follow_up,
    failure,
    code,
    reason,
):
    """The older endpoints' own audience: an API key and an ordinary assistant."""
    space_id = await _create_space(client, default_user_token)
    assistant_id = await _create_assistant(client, default_user_token, space_id)
    async with db_container() as container:
        db = container.session()
        model = await completion_model_factory(db, f"model-{uuid4().hex[:8]}")
        db.add(
            SpacesCompletionModels(
                space_id=UUID(space_id), completion_model_id=model.id
            )
        )
        await db.execute(
            sa.update(Assistants)
            .where(Assistants.id == UUID(assistant_id))
            .values(completion_model_id=model.id, published=True)
        )
    created = await client.post(
        "/api/v1/api-keys",
        json={
            "name": "Integration",
            "key_type": "sk_",
            "permission": "write",
            "scope_type": "assistant",
            "scope_id": assistant_id,
        },
        headers={"Authorization": f"Bearer {default_user_token}"},
    )
    assert created.status_code == 201, created.text
    headers = {"X-API-Key": created.json()["secret"]}
    asked = f"/api/v1/assistants/{assistant_id}/sessions/"
    if follow_up:
        answer[:] = [_TEXT]
        first = await client.post(
            asked, json={"question": "Hello", "stream": True}, headers=headers
        )
        assert first.status_code == 200, first.text
        event = first.text.split("data: ", 1)[1].splitlines()[0]
        asked = f"{asked}{json.loads(event)['session_id']}/"

    answer[:] = [_TEXT, failure]
    response = await client.post(
        asked, json={"question": "Summarise.", "stream": True}, headers=headers
    )

    assert response.status_code == 200, response.text
    [text, error] = [
        event for event in response.text.replace("\r\n", "\n").split("\n\n") if event
    ]
    assert _TEXT.text in text
    assert error.startswith("event: error\n")
    told = json.loads(error.split("data: ", 1)[1])
    assert (told["code"], told["error"]) == (code, reason)
