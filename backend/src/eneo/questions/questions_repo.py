from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from uuid import UUID

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.orm import selectinload, undefer

from eneo.completion_models.domain.ambient_context import StatedContext
from eneo.data_retention.derivations import copy_session_valid, readable_sessions
from eneo.database.database import AsyncSession
from eneo.database.repositories.base import BaseRepositoryDelegate
from eneo.database.tables.files_table import Files
from eneo.database.tables.info_blobs_table import InfoBlobs
from eneo.database.tables.logging_table import logging_table
from eneo.database.tables.mcp_tool_references_table import (
    McpToolReference as McpToolReferencesTable,
)
from eneo.database.tables.questions_table import (
    InfoBlobReferences,
    Questions,
    QuestionsFiles,
)
from eneo.database.tables.sessions_table import Sessions
from eneo.database.tables.users_table import Users
from eneo.files.file_content_loader import FileContentLoader
from eneo.files.file_models import File
from eneo.files.unused_file_cleanup import delete_unused_root_files
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.info_blobs.info_blob_repo import InfoBlobRepository
from eneo.libs.json_text import escape_null_characters
from eneo.logging.logging import LoggingDetails
from eneo.questions.question import (
    AnswerStatus,
    ConsultationInfo,
    Question,
    QuestionAdd,
)
from eneo.questions.question_file_projection import attach_question_files
from eneo.sessions.sessions_repo import reportable_session
from eneo.skills.domain.skill import (
    SkillActivationEvidence,
    SkillExecutionReference,
)

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import McpToolReference
    from eneo.questions.question import ToolCallInfo


_SKILL_PROVENANCE_ADAPTER = TypeAdapter(tuple[SkillExecutionReference, ...])
_SKILL_ACTIVATION_ADAPTER: TypeAdapter[SkillActivationEvidence] = TypeAdapter(
    SkillActivationEvidence
)


class StoredSkillActivation(NamedTuple):
    evidence: SkillActivationEvidence | None


class QuestionSessionPartner(NamedTuple):
    assistant_id: UUID | None
    group_chat_id: UUID | None


class QuestionRepository:
    """Stores questions with their answers.

    Models and tools write most of that text. PostgreSQL refuses a NUL
    character, and the whole answer with it, so each write of a question or its
    sources goes through `escape_null_characters`.
    """

    def __init__(
        self,
        session: AsyncSession,
        file_content_loader: FileContentLoader | None = None,
        *,
        include_user_uploads: bool,
    ) -> None:
        super().__init__()
        self.delegate: BaseRepositoryDelegate[Question] = BaseRepositoryDelegate(
            session,
            Questions,
            Question,
            with_options=self._get_options(),
        )
        self.session = session
        self.file_content_loader = file_content_loader
        # The principal's ``files`` read grant; see ``attach_question_files``.
        self.include_user_uploads = include_user_uploads

    async def update_consultations(
        self,
        *,
        question_id: UUID,
        tenant_id: UUID,
        consultations: Sequence[ConsultationInfo],
    ) -> None:
        """Record specialist progress without replacing the parent answer."""
        await self.session.execute(
            sa.update(Questions)
            .where(Questions.id == question_id, Questions.tenant_id == tenant_id)
            .values(
                consultations=escape_null_characters(
                    [item.storage_record() for item in consultations]
                )
            )
        )

    async def set_stated_context(
        self,
        *,
        question_id: UUID,
        tenant_id: UUID,
        stated_context: StatedContext,
    ) -> None:
        """Keep what the turn told the model about the present."""
        await self.session.execute(
            sa.update(Questions)
            .where(Questions.id == question_id, Questions.tenant_id == tenant_id)
            .values(stated_context=dict(stated_context))
        )

    async def _hydrate_questions(
        self,
        questions: list[Question],
    ) -> list[Question]:
        info_blobs = [
            info_blob for question in questions for info_blob in question.info_blobs
        ]
        await InfoBlobRepository(self.session).hydrate_original_availability(info_blobs)
        await attach_question_files(
            questions,
            loader=self.file_content_loader,
            include_user_uploads=self.include_user_uploads,
        )
        return questions

    async def _hydrate_readable(self, questions: list[Question]) -> list[Question]:
        """``_hydrate_questions`` for content reads: details, files and
        references load in later statements, so only the questions whose
        conversation is still readable afterwards are returned (see
        ``readable_sessions``). Questions outside a conversation stay."""
        hydrated = await self._hydrate_questions(questions)
        readable = await readable_sessions(
            self.session,
            {question.session_id for question in hydrated if question.session_id},
        )
        return [
            question
            for question in hydrated
            if question.session_id is None or question.session_id in readable
        ]

    def _get_options(self):
        return [
            selectinload(Questions.completion_model),
            selectinload(Questions.info_blob_references)
            .selectinload(InfoBlobReferences.info_blob)
            .selectinload(InfoBlobs.group),
            selectinload(Questions.logging_details),
            selectinload(Questions.assistant),
            selectinload(Questions.session),
            selectinload(Questions.questions_files).selectinload(QuestionsFiles.file),
            selectinload(Questions.info_blob_references)
            .selectinload(InfoBlobReferences.info_blob)
            .selectinload(InfoBlobs.website),
            selectinload(Questions.mcp_tool_references),
        ]

    def _add_options(
        self, stmt: sa.Select[tuple[Any]] | sa.Insert | sa.Update
    ) -> sa.Select[tuple[Any]] | sa.Insert | sa.Update:
        for option in self._get_options():
            stmt = stmt.options(option)

        return stmt

    async def _get_info_blob_record(self, id: str):
        stmt = (
            sa.select(InfoBlobs)
            .where(InfoBlobs.id == id)
            .options(selectinload(InfoBlobs.group))
        )

        return await self.session.scalar(stmt)

    async def _still_there(
        self, table: type[InfoBlobs] | type[Files], ids: Iterable[UUID]
    ) -> set[UUID]:
        """What an answer can refer to, held until the answer is saved.

        A document or an image that was deleted while the answer was written has
        to be left out, or its foreign key would refuse the whole answer.
        """
        return set(
            await self.session.scalars(
                sa.select(table.id)
                .where(table.id.in_(ids))
                .order_by(table.id)
                .with_for_update(read=True, key_share=True)
            )
        )

    async def _add_references(
        self, question_id: int, chunks: list[InfoBlobChunkInDBWithScore]
    ) -> list[InfoBlobReferences]:
        """Store the sources of an answer that are still there."""
        if not chunks:
            return []
        kept = await self._still_there(
            InfoBlobs, [chunk.info_blob_id for chunk in chunks]
        )
        chunks = [chunk for chunk in chunks if chunk.info_blob_id in kept]
        if not chunks:
            return []

        stmt = (
            sa.insert(InfoBlobReferences)
            .values(
                [
                    dict(
                        question_id=question_id,
                        info_blob_id=chunk.info_blob_id,
                        similarity_score=chunk.score,
                        order=i,
                    )
                    for i, chunk in enumerate(chunks)
                ]
            )
            .returning(InfoBlobReferences)
        )

        return list((await self.session.scalars(stmt)).all())

    async def add_generated_file(self, *, question_id: UUID, file: File) -> None:
        """Attach a file to a turn's answer after the turn was persisted.

        Used for a version a user saved of a document that turn made: it
        joins the turn's generated files, so the conversation, its export and
        the model's history treat it like the version it was made from.
        """
        await self._add_files(
            question_id=question_id, files=[file], file_type="assistant"
        )

    async def remove_generated_file(self, *, question_id: UUID, file_id: UUID) -> None:
        """Take a file out of a turn's answer: a reader's version that a newer
        save of theirs replaces."""
        await self.session.execute(
            sa.delete(QuestionsFiles).where(
                QuestionsFiles.question_id == question_id,
                QuestionsFiles.file_id == file_id,
                QuestionsFiles.type == "assistant",
            )
        )

    async def _add_made_files(
        self, question_id: UUID, files: Sequence[File]
    ) -> tuple[File, ...]:
        """Attach the files a turn made that are still there.

        The step that made them keeps the ids of the others too: its result
        names each file by its place among them.
        """
        kept = await self._still_there(Files, [file.id for file in files])
        linked = tuple(file for file in files if file.id in kept)
        if linked:
            await self._add_files(
                question_id=question_id, files=linked, file_type="assistant"
            )
        return linked

    async def _drop_made_files(self, files: Sequence[File] | None) -> None:
        """Delete the files a turn made for a question that has been removed.

        Its conversation takes along only the files that it links to, and these
        were not linked yet.
        """
        if files:
            await delete_unused_root_files(self.session, [file.id for file in files])

    async def _add_files(
        self, question_id: UUID, files: Sequence[File], file_type: str = "user"
    ):
        stmt = sa.insert(QuestionsFiles).values(
            [
                dict(question_id=question_id, file_id=file.id, type=file_type)
                for file in files
            ]
        )

        await self.session.execute(stmt)

    async def _add_mcp_tool_references(
        self, mcp_tool_references: list["McpToolReference"], question_id: UUID
    ):
        stmt = sa.insert(McpToolReferencesTable).values(
            [
                escape_null_characters(
                    dict(
                        id=ref.id,
                        question_id=question_id,
                        tool_call_id=ref.tool_call_id,
                        mcp_tool_name=ref.mcp_tool_name,
                        uri=ref.uri,
                        mime_type=ref.mime_type,
                        content=ref.content,
                        meta=ref.meta,
                        order=ref.order,
                    )
                )
                for ref in mcp_tool_references
            ]
        )

        await self.session.execute(stmt)

    async def get(self, id: UUID) -> Question | None:
        question = await self.delegate.get(id)
        if question is None:
            return None
        return (await self._hydrate_questions([question]))[0]

    async def get_for_tenant(self, *, id: UUID, tenant_id: UUID) -> Question | None:
        question = await self.delegate.get_model_from_query(
            sa.select(Questions).where(
                Questions.id == id,
                Questions.tenant_id == tenant_id,
                copy_session_valid(Questions.session_id.expression),
            )
        )
        if question is None:
            return None
        readable = await self._hydrate_readable([question])
        return readable[0] if readable else None

    async def in_removed_copy(self, *, id: UUID, tenant_id: UUID) -> bool:
        """Whether this question is in a copy whose source was removed: why
        ``get_for_tenant`` misses it. A fact for callers that already
        authorized the reader."""
        return bool(
            await self.session.scalar(
                sa.select(~copy_session_valid(Questions.session_id.expression)).where(
                    Questions.id == id, Questions.tenant_id == tenant_id
                )
            )
        )

    async def get_session_partner(
        self,
        *,
        id: UUID,
        tenant_id: UUID,
    ) -> QuestionSessionPartner | None:
        result = await self.session.execute(
            sa.select(Sessions.assistant_id, Sessions.group_chat_id)
            .select_from(Questions)
            .join(Sessions, Sessions.id == Questions.session_id)
            .where(
                Questions.id == id,
                Questions.tenant_id == tenant_id,
                Sessions.test_draft_specialists.is_(False),
            )
        )
        row = result.one_or_none()
        if row is None:
            return None
        assistant_id, group_chat_id = row
        return QuestionSessionPartner(
            assistant_id=assistant_id,
            group_chat_id=group_chat_id,
        )

    async def get_with_skill_activation(
        self,
        *,
        id: UUID,
        tenant_id: UUID,
    ) -> Question | None:
        """Load hidden Skill evidence through an explicit tenant-scoped read."""
        stmt = (
            sa.select(Questions)
            .where(Questions.id == id)
            .where(Questions.tenant_id == tenant_id)
            .where(copy_session_valid(Questions.session_id.expression))
            .options(undefer(Questions.skill_activation_data))
        )
        question = await self.delegate.get_model_from_query(stmt)
        if question is None:
            return None
        readable = await self._hydrate_readable([question])
        return readable[0] if readable else None

    async def get_skill_activation_evidence(
        self,
        *,
        id: UUID,
        session_id: UUID,
        tenant_id: UUID,
    ) -> StoredSkillActivation | None:
        """Read one turn's typed evidence without hydrating message bodies."""
        stmt = (
            sa.select(Questions.skill_activation_data)
            .where(Questions.id == id)
            .where(Questions.session_id == session_id)
            .where(Questions.tenant_id == tenant_id)
        )
        row = (await self.session.execute(stmt)).one_or_none()
        if row is None:
            return None

        raw_evidence = row.skill_activation_data
        return StoredSkillActivation(
            evidence=(
                _SKILL_ACTIVATION_ADAPTER.validate_python(raw_evidence)
                if raw_evidence is not None
                else None
            )
        )

    async def update_with_answer(
        self,
        *,
        question_id: UUID,
        tenant_id: UUID,
        answer: str,
        answer_status: AnswerStatus = "complete",
        num_tokens_question: int | None = None,
        num_tokens_answer: int | None = None,
        context_prompt_tokens: int | None = None,
        context_completion_tokens: int | None = None,
        skill_context_tokens: int | None = None,
        completion_model_id: UUID | None = None,
        tool_calls: list["ToolCallInfo"] | None = None,
        consultations: list[ConsultationInfo] | None = None,
        reasoning: str | None = None,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore] | None = None,
        generated_files: list[File] | None = None,
        logging_details: LoggingDetails | None = None,
        history_revision: int | None = None,
        mcp_tool_references: list["McpToolReference"] | None = None,
        skill_provenance: Sequence[SkillExecutionReference] | None = None,
        skill_activation: SkillActivationEvidence | None = None,
    ) -> tuple[File, ...] | None:
        """Update an existing placeholder Question row with the final or partial answer.

        Used both for normal stream completion (full answer + token counts + late-bound rows)
        and for partial persistence on abort (just the answer text + estimated token counts).

        tenant_id is required in the WHERE clause to defend against cross-tenant writes if a
        caller ever supplies a stale question_id.

        Return the files linked by this write, in generation order. An empty
        tuple is a saved answer without files. None means the question was
        removed or already finished, so only unreferenced files were discarded.
        A log is stored only with its question. `history_revision`
        is the conversation's revision when the answer's history was read: if
        it changed, a turn the answer was generated from was removed, and the
        log is stored with its request body cleared.
        """
        if logging_details is not None:
            if history_revision is None:
                raise ValueError("A logged answer needs the revision of its history")
            # Locked before the question, in the order a conversation's DELETE
            # takes them; retention, which holds its question first, does not
            # wait for it. A removal in the conversation raises the revision:
            # it waits for this transaction and then clears the log stored
            # here, or this one waits for it and stores the log cleared.
            revision = await self.session.scalar(
                sa.select(Sessions.history_revision)
                .join(Questions, Questions.session_id == Sessions.id)
                .where(Questions.id == question_id)
                .where(Questions.tenant_id == tenant_id)
                .with_for_update(read=True, of=Sessions)
            )
            if revision is None:
                await self._drop_made_files(generated_files)
                return None
            if revision != history_revision:
                logging_details = LoggingDetails(model_kwargs={})

        update_values: dict[str, Any] = {
            "answer": answer,
            "answer_status": answer_status,
        }
        if num_tokens_question is not None:
            update_values["num_tokens_question"] = num_tokens_question
        if num_tokens_answer is not None:
            update_values["num_tokens_answer"] = num_tokens_answer
        if context_prompt_tokens is not None:
            update_values["context_prompt_tokens"] = context_prompt_tokens
        if context_completion_tokens is not None:
            update_values["context_completion_tokens"] = context_completion_tokens
        if skill_context_tokens is not None:
            update_values["skill_context_tokens"] = skill_context_tokens
        if completion_model_id is not None:
            update_values["completion_model_id"] = completion_model_id
        if tool_calls is not None:
            # JSON mode: the column is JSONB and the records carry UUIDs.
            update_values["tool_calls"] = [tc.storage_record() for tc in tool_calls]
        if consultations is not None:
            update_values["consultations"] = [
                item.storage_record() for item in consultations
            ]
        if reasoning is not None:
            update_values["reasoning"] = reasoning
        update_values.update(
            self._serialize_skill_runtime_state(
                skill_provenance=skill_provenance,
                skill_activation=skill_activation,
            )
        )

        update_stmt = (
            sa.update(Questions)
            .where(Questions.id == question_id)
            .where(Questions.tenant_id == tenant_id)
            # A cancellation during commit can start a backup save even
            # though the original write reached the database.
            .where(Questions.answer_status.is_(None))
            .values(**escape_null_characters(update_values))
            .returning(Questions.id)
        )
        if (await self.session.execute(update_stmt)).one_or_none() is None:
            await self._drop_made_files(generated_files)
            return None

        if logging_details is not None:
            log_stmt = (  # pyright: ignore[reportUnknownVariableType]  # logging_table is imperatively mapped
                sa.insert(logging_table)
                .values(**logging_details.model_dump())
                .returning(logging_table)
            )
            log_result = await self.session.execute(log_stmt)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
            logging_row = log_result.scalar_one()  # pyright: ignore[reportUnknownVariableType]
            logging_details_id = logging_row.id  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            await self.session.execute(
                sa.update(Questions)
                .where(Questions.id == question_id)
                .values(logging_details_id=logging_details_id)
            )

        if info_blob_chunks:
            await self._add_references(
                question_id=question_id,  # type: ignore[arg-type]  # helper annotated as int but ID is UUID
                chunks=info_blob_chunks,
            )
        linked_files: tuple[File, ...] = ()
        if generated_files:
            linked_files = await self._add_made_files(
                question_id=question_id, files=generated_files
            )
        if mcp_tool_references:
            await self._add_mcp_tool_references(
                mcp_tool_references=mcp_tool_references,
                question_id=question_id,
            )
        return linked_files

    @staticmethod
    def _serialize_skill_runtime_state(
        *,
        skill_provenance: Sequence[SkillExecutionReference] | None,
        skill_activation: SkillActivationEvidence | None,
    ) -> dict[str, object]:
        values: dict[str, object] = {}
        if skill_provenance is not None:
            values["skill_provenance"] = cast(
                "list[dict[str, object]]",
                _SKILL_PROVENANCE_ADAPTER.dump_python(
                    tuple(skill_provenance),
                    mode="json",
                ),
            )
        if skill_activation is not None:
            values["skill_activation_data"] = skill_activation.model_dump(mode="json")
        return values

    async def update_skill_runtime_state(
        self,
        *,
        question_id: UUID,
        tenant_id: UUID,
        skill_provenance: Sequence[SkillExecutionReference],
        skill_activation: SkillActivationEvidence,
    ) -> None:
        """Persist final Skill state when provider work fails before an answer."""

        update_stmt = (
            sa.update(Questions)
            .where(Questions.id == question_id)
            .where(Questions.tenant_id == tenant_id)
            .values(
                **self._serialize_skill_runtime_state(
                    skill_provenance=skill_provenance,
                    skill_activation=skill_activation,
                )
            )
        )
        await self.session.execute(update_stmt)

    async def add(
        self,
        question: QuestionAdd,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore] | None = None,
        files: list[File] | None = None,
        generated_files: list[File] | None = None,
        mcp_tool_references: list["McpToolReference"] | None = None,
    ):
        question_values = question.model_dump(
            exclude={
                "info_blobs",
                "logging_details",
                "skill_provenance",
                "skill_activation",
            }
        )
        if question.skill_provenance:
            question_values["skill_provenance"] = question.model_dump(
                mode="json", include={"skill_provenance"}
            )["skill_provenance"]
        else:
            question_values["skill_provenance"] = None
        if question.tool_calls is not None:
            # JSONB column; the records carry UUIDs.
            question_values["tool_calls"] = [
                tc.storage_record() for tc in question.tool_calls
            ]
        if question.consultations is not None:
            question_values["consultations"] = [
                item.storage_record() for item in question.consultations
            ]
        question_values["skill_activation_data"] = (
            question.skill_activation.model_dump(mode="json")
            if question.skill_activation is not None
            else None
        )
        stmt = (
            sa.insert(Questions)
            .values(**escape_null_characters(question_values))
            .returning(Questions)
        )

        stmt = self._add_options(stmt)

        question_record = await self.session.scalar(stmt)

        question_record.info_blob_references = await self._add_references(
            question_id=question_record.id, chunks=info_blob_chunks or []
        )

        if files:
            await self._add_files(
                question_id=question_record.id, files=files, file_type="user"
            )

        if generated_files:
            await self._add_made_files(
                question_id=question_record.id, files=generated_files
            )

        if mcp_tool_references:
            await self._add_mcp_tool_references(
                mcp_tool_references=mcp_tool_references,
                question_id=question_record.id,
            )

        if question.logging_details is not None:
            stmt = (  # pyright: ignore[reportUnknownVariableType]  # logging_table type is dynamically created and not fully typed
                sa.insert(logging_table)
                .values(**question.logging_details.model_dump())
                .returning(logging_table)
            )
            result = await self.session.execute(stmt)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]  # logging_table dynamic type
            logging_details = result.scalar_one()  # pyright: ignore[reportUnknownVariableType]  # dynamic table scalar
            question_record.logging_details = logging_details

        return await self.get(question_record.id)

    async def get_by_service(self, service_id: UUID):
        stmt = (
            sa.select(Questions)
            .where(Questions.service_id == service_id)
            .where(reportable_session(Questions.session_id))
            .order_by(Questions.created_at)
        )

        questions = await self.delegate.get_models_from_query(stmt)
        return await self._hydrate_questions(questions)

    async def get_by_tenant(
        self, tenant_id: UUID, start_date: datetime, end_date: datetime
    ):
        stmt = (
            sa.select(Questions)
            .where(Questions.session_id.is_not(None))
            .join(Sessions)
            .join(Users)
            .where(Users.tenant_id == tenant_id)
            .where(reportable_session(Sessions.id))
            .where(copy_session_valid(Sessions.id.expression))
            .filter(Questions.created_at >= start_date)
            .filter(Questions.created_at <= end_date)
            .order_by(Questions.created_at)
        )

        questions = await self.delegate.get_models_from_query(stmt)
        return await self._hydrate_readable(questions)
