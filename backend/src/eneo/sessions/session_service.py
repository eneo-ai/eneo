import asyncio
import logging
from collections.abc import AsyncGenerator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID

from eneo.ai_models.completion_models.completion_model import CompletionModel
from eneo.assistants.assistant_service import AssistantService
from eneo.authentication.auth_models import is_service_api_key, is_widget_visitor
from eneo.completion_models.domain.ambient_context import StatedContext
from eneo.completion_models.infrastructure.context_builder import count_tokens
from eneo.data_retention.derivations import DerivedSourceRemovedError
from eneo.database.database import AsyncSession, sessionmanager
from eneo.files.file_content_loader import FileContentLoader
from eneo.files.file_models import File
from eneo.files.file_service import FileService
from eneo.group_chat.application.group_chat_service import GroupChatService
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.logging.logging import LoggingDetails
from eneo.main.exceptions import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.observability.error_log import log_error
from eneo.questions.question import (
    ConsultationInfo,
    MessageFeedback,
    QuestionAdd,
    ToolCallInfo,
)
from eneo.questions.questions_repo import QuestionRepository
from eneo.sessions.session import (
    SessionAdd,
    SessionFeedback,
    SessionInDB,
    SessionMetadataPublic,
    SessionUpdate,
)
from eneo.sessions.sessions_repo import (
    OwnedChatPartner,
    SessionOwnership,
    SessionRepository,
)
from eneo.skills.domain.skill import (
    SkillActivationEvidence,
    SkillExecutionReference,
)
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors.actor_manager import ActorManager
    from eneo.ai_models.completion_models.completion_model import McpToolReference
    from eneo.spaces.space_repo import SpaceRepository

logger = get_logger(__name__)


def safe_count_tokens(text: str, model_name: str | None) -> int:
    """Best-effort token count. tiktoken can raise on unknown model names — falling back
    to 0 keeps the surrounding persistence path alive when an exotic model is in use."""
    if not model_name:
        return 0
    try:
        return count_tokens(text, model_name)
    except Exception as error:
        log_error(
            logger,
            logging.WARNING,
            "count_tokens failed; falling back to 0",
            error=error,
            extra={"model": model_name},
        )
        return 0


# Keep strong references to background save tasks so the GC can't collect them
# mid-flight. asyncio.create_task returns a weak reference internally; without a
# strong ref a "lucky" GC pass can cancel the task silently — which on this code
# path would be silent data loss on exactly the scenario the PR exists to protect.
_background_save_tasks: set[asyncio.Task[None]] = set()


async def drain_background_saves(timeout: float) -> int:
    """Wait for scheduled saves at shutdown; return how many were pending.

    Partial answers are saved on a task of their own after the request ends.
    The database pool they write through closes after this, so a save that
    is still running then would be lost.
    """
    pending = {task for task in _background_save_tasks if not task.done()}
    if not pending:
        return 0
    logger.info("Waiting for %d background save(s) before shutdown", len(pending))
    try:
        async with asyncio.timeout(timeout):
            await asyncio.wait(pending)
    except TimeoutError:
        logger.error(
            "%d background save(s) did not finish within %.0fs at shutdown",
            sum(1 for task in pending if not task.done()),
            timeout,
        )
    return len(pending)


def schedule_background_save(coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    """Schedule a fire-and-forget background save with GC protection.

    asyncio.create_task internally holds only a weak reference; without the
    module-level set keeping a strong one, the GC can collect the task mid-flight
    and silently drop the persistence write. The add_done_callback hook discards
    the task from the set once it completes.
    """
    task = asyncio.create_task(coro)
    _background_save_tasks.add(task)
    task.add_done_callback(_background_save_tasks.discard)
    return task


async def persist_partial_question_answer(
    *,
    tenant_id: UUID,
    question_id: UUID,
    answer: str,
    num_tokens_answer: int,
    num_tokens_question: int | None = None,
    completion_model_id: UUID | None = None,
    reasoning: str | None = None,
    skill_provenance: Sequence[SkillExecutionReference] | None = None,
    skill_activation: SkillActivationEvidence | None = None,
    generated_files: Sequence[File] | None = None,
    tool_calls: list[ToolCallInfo] | None = None,
    consultations: list[ConsultationInfo] | None = None,
) -> None:
    """Persist the answer text on a previously-created placeholder question using a fresh
    DB session.

    Called from the streaming generator's `finally` on abort. Decoupled from request scope
    so the write survives even when FastAPI tears down the request-scoped AsyncSession.
    Files a tool already produced are linked to the question (with the tool calls that
    reference them), so a failed answer never orphans them: they stay visible, keep
    their access checks and are deleted with the conversation.
    Exceptions are logged and swallowed (except cancellation) — this is best-effort
    cleanup, not a path that should fail the parent task.
    """
    try:
        async with sessionmanager.session() as session, session.begin():
            # Write-only: nothing is read back, so no upload needs to be visible.
            repo = QuestionRepository(session, include_user_uploads=False)
            await repo.update_with_answer(
                question_id=question_id,
                tenant_id=tenant_id,
                answer=answer,
                num_tokens_answer=num_tokens_answer,
                num_tokens_question=num_tokens_question,
                completion_model_id=completion_model_id,
                reasoning=reasoning,
                skill_provenance=skill_provenance,
                skill_activation=skill_activation,
                generated_files=list(generated_files) if generated_files else None,
                tool_calls=tool_calls or None,
                consultations=consultations,
            )
        logger.info(
            "Persisted partial chat answer on stream abort",
            extra={
                "question_id": str(question_id),
                "answer_chars": len(answer),
            },
        )
    except Exception as error:
        log_error(
            logger,
            logging.ERROR,
            "Failed to persist partial chat answer on stream abort",
            error=error,
            extra={"question_id": str(question_id)},
        )


async def persist_final_skill_runtime_state(
    *,
    tenant_id: UUID,
    question_id: UUID,
    skill_provenance: Sequence[SkillExecutionReference],
    skill_activation: SkillActivationEvidence,
) -> None:
    """Commit final Skill evidence independently of a failing request transaction."""

    async with sessionmanager.session() as session, session.begin():
        repo = QuestionRepository(session, include_user_uploads=False)
        await repo.update_skill_runtime_state(
            question_id=question_id,
            tenant_id=tenant_id,
            skill_provenance=skill_provenance,
            skill_activation=skill_activation,
        )
    logger.info(
        "Persisted final Skill activation evidence after completion failure",
        extra={"question_id": str(question_id)},
    )


class _SessionPrincipal(NamedTuple):
    """Whom a request's sessions belong to, as the session columns: exactly
    one of a person, a service principal, or a widget visitor. ``api_key_id``
    is the key a service principal acted through, never an owner."""

    user_id: UUID | None = None
    service_principal_id: UUID | None = None
    api_key_id: UUID | None = None
    widget_id: UUID | None = None
    visitor_id: UUID | None = None


class SessionService:
    def __init__(
        self,
        session_repo: SessionRepository,
        question_repo: QuestionRepository,
        user: UserInDB,
        file_service: FileService | None = None,
        assistant_service: AssistantService | None = None,
        group_chat_service: GroupChatService | None = None,
        file_content_loader_factory: (
            Callable[[AsyncSession], FileContentLoader] | None
        ) = None,
        *,
        space_repo: "SpaceRepository",
        actor_manager: "ActorManager",
        include_user_uploads: bool,
    ):
        super().__init__()
        # The principal's ``files`` read grant, as the injected repositories
        # got it; the repositories built here per transaction follow it.
        self._include_user_uploads = include_user_uploads
        self.space_repo = space_repo
        self.actor_manager = actor_manager
        self.session_repo = session_repo
        self.question_repo = question_repo
        self.user = user
        self.file_service = file_service
        self.assistant_service = assistant_service
        self.group_chat_service = group_chat_service
        self._file_content_loader_factory = file_content_loader_factory

    def _file_content_loader(self, session: AsyncSession) -> FileContentLoader | None:
        if self._file_content_loader_factory is None:
            return None
        return self._file_content_loader_factory(session)

    def _question_repository(self, session: AsyncSession) -> QuestionRepository:
        return QuestionRepository(
            session,
            self._file_content_loader(session),
            include_user_uploads=self._include_user_uploads,
        )

    def _session_repository(self, session: AsyncSession) -> SessionRepository:
        return SessionRepository(
            session,
            self._file_content_loader(session),
            include_user_uploads=self._include_user_uploads,
        )

    @asynccontextmanager
    async def _write_transaction(self) -> AsyncGenerator[None]:
        """Open a short write transaction only when one is not already active."""
        session = self.session_repo.session
        if session.in_transaction():
            yield
            return

        async with session.begin():
            yield

    def _never_persist(self) -> bool:
        if not is_widget_visitor(self.user):
            return False
        widget = self.user.active_widget
        return widget is not None and widget.retention_days == 0

    @asynccontextmanager
    async def _placeholder_transaction(self) -> AsyncGenerator[AsyncSession]:
        """Where a new conversation or question placeholder is written.

        Normally its own committed transaction, so the user's message survives
        a completion failure. A zero-retention widget visitor must leave no
        content behind on any exit, so its placeholders stay in the request
        transaction: rolled back with a failure, deleted after the answer.
        """
        if self._never_persist():
            async with self._write_transaction():
                yield self.session_repo.session
            return
        async with sessionmanager.session() as session, session.begin():
            yield session

    def _principal_columns(self) -> "_SessionPrincipal":
        """The principal of the current request, as the session columns.

        A service key resolves to a synthetic UserInDB whose id is not in the
        users table, so self.user.id cannot be stored as sessions.user_id. Its
        sessions belong to the key's service principal, which stays the same
        when the key is rotated; the key's own id is kept as a trace of which
        key acted. Widget visitors are likewise synthetic and are recorded as
        widget + visitor id.

        Exactly one principal (user, service principal, or widget+visitor) is
        non-None.
        """
        if is_widget_visitor(self.user):
            widget = self.user.active_widget
            assert widget is not None  # guaranteed by is_widget_visitor
            return _SessionPrincipal(
                widget_id=widget.widget_id, visitor_id=widget.visitor_id
            )
        if is_service_api_key(self.user):
            key = self.user.active_api_key
            assert key is not None  # guaranteed by is_service_api_key
            if key.service_principal_id is None:
                raise UnauthorizedException("Service key owner identity is unavailable")
            return _SessionPrincipal(
                service_principal_id=key.service_principal_id, api_key_id=key.id
            )
        return _SessionPrincipal(user_id=self.user.id)

    def _is_owner(self, session: SessionInDB | SessionOwnership) -> bool:
        """Match the session's principal against the current request's principal.

        Every branch requires a non-None match; we never treat NULL == NULL
        as a match (defends against the synthetic-user/no-user trap where two
        unrelated NULL fields would otherwise compare equal).
        """
        principal = self._principal_columns()
        if principal.widget_id is not None:
            return (
                session.widget_id == principal.widget_id
                and session.visitor_id == principal.visitor_id
            )
        if principal.user_id is not None:
            return session.user_id == principal.user_id
        if principal.service_principal_id is not None:
            return session.service_principal_id == principal.service_principal_id
        return False

    async def can_read_draft_tests(self, assistant_id: UUID | None) -> bool:
        if (
            assistant_id is None
            or self.user.active_widget is not None
            or self.user.active_api_key is not None
        ):
            return False
        space_id = await self.space_repo.get_space_id_for_resource(
            "assistant", assistant_id
        )
        if space_id is None:
            return False
        facts = await self.space_repo.get_space_access_facts(space_id)
        return self.actor_manager.get_space_actor(facts).can_test_draft_specialists()

    async def _check_owned(
        self,
        owner: SessionOwnership | None,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionOwnership:
        if owner is None:
            raise NotFoundException("Session not found")

        if not self._is_owner(owner):
            raise UnauthorizedException("Session belongs to other principal")

        # Handle cross-endpoint access attempt
        if assistant_id is not None and owner.group_chat_id is not None:
            raise BadRequestException(
                "Cannot access a group chat session through the assistant endpoint. "
                "Use the conversation endpoints instead."
            )

        # Verify the session belongs to the specified assistant/group chat
        if (
            assistant_id is not None
            and owner.assistant_id is not None
            and owner.assistant_id != assistant_id
        ):
            raise NotFoundException("Session belongs to another assistant")
        if group_chat_id is not None and owner.group_chat_id != group_chat_id:
            raise NotFoundException("Session belongs to another group chat")

        if owner.test_draft_specialists and not await self.can_read_draft_tests(
            owner.assistant_id
        ):
            raise NotFoundException("Session not found")
        return owner

    async def _check_exists_and_belongs_to_user(
        self,
        session: SessionInDB | None,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionInDB:
        await self._check_owned(
            None
            if session is None
            else SessionOwnership(
                user_id=session.user_id,
                service_principal_id=session.service_principal_id,
                api_key_id=session.api_key_id,
                widget_id=session.widget_id,
                visitor_id=session.visitor_id,
                assistant_id=session.assistant.id if session.assistant else None,
                group_chat_id=session.group_chat_id,
                test_draft_specialists=session.test_draft_specialists,
            ),
            assistant_id=assistant_id,
            group_chat_id=group_chat_id,
        )
        assert session is not None
        return session

    async def get_session_by_uuid(
        self,
        id: UUID,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionInDB:
        session = await self.session_repo.get(id=id)

        return await self._check_exists_and_belongs_to_user(
            session, assistant_id=assistant_id, group_chat_id=group_chat_id
        )

    async def refuse_removed_copy(self, id: UUID) -> None:
        """Raise DerivedSourceRemovedError when ``get_session_by_uuid`` missed
        this session because it is a copy whose source was removed.

        Call only after the caller's ownership and current partner access were
        checked on the session's facts, so nobody else learns that it exists.
        """
        if await self.session_repo.is_removed_copy(id):
            raise DerivedSourceRemovedError()

    async def get_session_ownership(
        self,
        id: UUID,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionOwnership:
        """``get_session_by_uuid`` for callers that need only the owner and chat
        partner: the same refusals, without reading the turns."""
        return await self._check_owned(
            await self.session_repo.get_ownership(id),
            assistant_id=assistant_id,
            group_chat_id=group_chat_id,
        )

    async def get_tool_call_result(
        self,
        session: SessionInDB,
        tool_call_id: str,
    ) -> ToolCallInfo | None:
        """The stored record of one visible tool call, with its result."""
        root_matches: list[ToolCallInfo] = []
        for question in session.questions or []:
            for consultation in question.consultations or []:
                for step in consultation.tool_calls:
                    if str(step.step_id) == tool_call_id:
                        return step
            root_matches.extend(
                step
                for step in question.tool_calls or []
                if step.tool_call_id == tool_call_id
            )
        # Repeated provider IDs can identify the same activation. Distinct
        # records have no unambiguous root result.
        if root_matches:
            first, *remaining = root_matches
            if not remaining or (
                first.result is not None and all(step == first for step in remaining)
            ):
                return first
        return None

    async def get_sessions_by_assistant(
        self,
        assistant_id: UUID,
        limit: int | None = None,
        cursor: datetime | None = None,
        previous: bool = False,
        name_filter: str | None = None,
    ) -> tuple[list[SessionMetadataPublic], int]:
        principal = self._principal_columns()
        return await self.session_repo.get_metadata_by_assistant(
            include_draft_tests=await self.can_read_draft_tests(assistant_id),
            assistant_id=assistant_id,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
            widget_id=principal.widget_id,
            visitor_id=principal.visitor_id,
            limit=limit,
            cursor=cursor,
            previous=previous,
            name_filter=name_filter,
        )

    async def update_session(
        self, session_update: SessionUpdate, *, title_from_turns_at: int | None = None
    ) -> SessionInDB:
        await self.get_session_ownership(session_update.id)
        session = await self.session_repo.update(
            session_update, title_from_turns_at=title_from_turns_at
        )
        if session is None and title_from_turns_at is not None:
            # A turn the title was made from was removed meanwhile: the title
            # is dropped and the conversation keeps the name it has.
            return await self.get_session_by_uuid(session_update.id)
        return await self._check_exists_and_belongs_to_user(session)

    async def delete(
        self,
        id: UUID,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionInDB | None:
        await self.get_session_ownership(
            id, assistant_id=assistant_id, group_chat_id=group_chat_id
        )
        return await self.session_repo.delete(id)

    async def create_session(
        self,
        name: str,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
    ) -> SessionInDB:
        """Create the conversation identity in a short committed transaction.

        Completion setup may create durable child state (e.g. staged MCP tool
        definitions) before the request transaction ends. Committing the
        parent row here makes those child writes independently durable and
        prevents a later request rollback from orphaning them.
        """
        session_add = self._build_session_add(
            name=name,
            assistant_id=assistant_id,
            group_chat_id=group_chat_id,
        )
        async with self._placeholder_transaction() as session:
            return await self._session_repository(session).add(session_add)

    def _build_session_add(
        self,
        *,
        name: str,
        assistant_id: UUID | None,
        group_chat_id: UUID | None,
        test_draft_specialists: bool = False,
    ) -> SessionAdd:
        principal = self._principal_columns()
        return SessionAdd(
            name=name,
            test_draft_specialists=test_draft_specialists,
            widget_retention_days=self.user.active_widget.retention_days
            if self.user.active_widget is not None
            else None,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
            api_key_id=principal.api_key_id,
            widget_id=principal.widget_id,
            visitor_id=principal.visitor_id,
            assistant_id=assistant_id,
            group_chat_id=group_chat_id,
        )

    def _build_question_placeholder(
        self,
        *,
        question: str,
        session_id: UUID,
        assistant_id: UUID | None,
        completion_model: CompletionModel | None,
        skill_provenance: Sequence[SkillExecutionReference] | None = None,
        skill_activation: SkillActivationEvidence | None = None,
    ) -> QuestionAdd:
        completion_model_id = completion_model.id if completion_model else None
        completion_model_name = completion_model.name if completion_model else None
        return QuestionAdd(
            tenant_id=self.user.tenant_id,
            question=question,
            answer="",
            num_tokens_question=safe_count_tokens(question, completion_model_name),
            num_tokens_answer=0,
            completion_model_id=completion_model_id,
            session_id=session_id,
            logging_details=None,
            assistant_id=assistant_id,
            tool_calls=None,
            skill_provenance=list(skill_provenance) if skill_provenance else None,
            skill_activation=skill_activation,
        )

    @staticmethod
    async def _insert_question_placeholder(
        repo: QuestionRepository,
        question_add: QuestionAdd,
        files: Sequence[File] | None,
    ) -> tuple[UUID, datetime | None]:
        question_record = await repo.add(
            question_add,
            info_blob_chunks=[],
            files=list(files or []),
            generated_files=[],
        )
        assert question_record is not None, (
            "question_repo.add must return the newly inserted row"
        )
        return question_record.id, question_record.created_at

    async def create_session_with_question_placeholder(
        self,
        *,
        name: str,
        question: str,
        files: Sequence[File] | None = None,
        session_assistant_id: UUID | None = None,
        test_draft_specialists: bool = False,
        question_assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
        completion_model: CompletionModel | None = None,
        skill_provenance: Sequence[SkillExecutionReference] | None = None,
        skill_activation: SkillActivationEvidence | None = None,
    ) -> tuple[SessionInDB, UUID, datetime | None]:
        """Commit a new conversation and its first user message atomically."""
        session_add = self._build_session_add(
            name=name,
            assistant_id=session_assistant_id,
            group_chat_id=group_chat_id,
            test_draft_specialists=test_draft_specialists,
        )
        async with self._placeholder_transaction() as db_session:
            session_record = await self._session_repository(db_session).add(session_add)
            question_add = self._build_question_placeholder(
                question=question,
                session_id=session_record.id,
                assistant_id=question_assistant_id,
                completion_model=completion_model,
                skill_provenance=skill_provenance,
                skill_activation=skill_activation,
            )
            question_id, question_created_at = await self._insert_question_placeholder(
                self._question_repository(db_session), question_add, files
            )
        return session_record, question_id, question_created_at

    async def create_question_placeholder(
        self,
        *,
        question: str,
        session: SessionInDB,
        files: Sequence[File] | None = None,
        assistant_id: UUID | None = None,
        completion_model: CompletionModel | None = None,
        skill_provenance: Sequence[SkillExecutionReference] | None = None,
        skill_activation: SkillActivationEvidence | None = None,
    ) -> tuple[UUID, datetime | None]:
        """Persist a placeholder Question row with the user's message and an empty answer.

        Returns the new question's id and persisted creation time so the caller
        can complete the row when the LLM
        stream finishes (normally or via abort). This guarantees the user's message is
        durably stored before any LLM token streams out.

        The placeholder uses its own short transaction, so it remains in the DB
        if later context construction, MCP discovery, or model preparation fails.
        The conversation lists endpoint will surface the row with ``answer=""``;
        that is intentional because the row records what the user asked.

        `num_tokens_question` is seeded with `count_tokens(question, model_name)` so
        analytics don't undercount aborted requests. The normal-completion path later
        overwrites it with the provider-reported prompt token count.
        """
        question_add = self._build_question_placeholder(
            question=question,
            session_id=session.id,
            assistant_id=assistant_id,
            completion_model=completion_model,
            skill_provenance=skill_provenance,
            skill_activation=skill_activation,
        )

        async with self._placeholder_transaction() as db_session:
            return await self._insert_question_placeholder(
                self._question_repository(db_session), question_add, files
            )

    async def record_stated_context(
        self, question_id: UUID, stated_context: StatedContext
    ) -> None:
        """Keep what a turn told the model about the present with its question.

        Written where the placeholder was, so it is kept or dropped with it.
        """
        async with self._placeholder_transaction() as db_session:
            await self._question_repository(db_session).set_stated_context(
                question_id=question_id,
                tenant_id=self.user.tenant_id,
                stated_context=stated_context,
            )

    async def record_consultations(
        self, question_id: UUID, consultations: Sequence[ConsultationInfo]
    ) -> None:
        async with self._write_transaction():
            await self.question_repo.update_consultations(
                question_id=question_id,
                tenant_id=self.user.tenant_id,
                consultations=consultations,
            )

    async def complete_question_with_answer(
        self,
        *,
        question_id: UUID,
        answer: str,
        num_tokens_question: int,
        num_tokens_answer: int,
        context_prompt_tokens: int | None = None,
        context_completion_tokens: int | None = None,
        skill_context_tokens: int | None = None,
        completion_model: CompletionModel | None = None,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore],
        generated_files: Sequence[File] | None = None,
        logging_details: LoggingDetails | None = None,
        history_revision: int | None = None,
        tool_calls: list[ToolCallInfo] | None = None,
        consultations: list[ConsultationInfo] | None = None,
        mcp_tool_references: list["McpToolReference"] | None = None,
        reasoning: str | None = None,
        skill_provenance: Sequence[SkillExecutionReference] | None = None,
        skill_activation: SkillActivationEvidence | None = None,
    ) -> None:
        """Update a placeholder Question row with the final assistant answer.

        A log needs `history_revision`, the conversation's revision when the
        answer's history was read. A question removed meanwhile stays removed:
        nothing is stored for it.
        """
        completion_model_id = completion_model.id if completion_model else None
        async with self._write_transaction():
            await self.question_repo.update_with_answer(
                question_id=question_id,
                tenant_id=self.user.tenant_id,
                answer=answer,
                num_tokens_question=num_tokens_question,
                num_tokens_answer=num_tokens_answer,
                context_prompt_tokens=context_prompt_tokens,
                context_completion_tokens=context_completion_tokens,
                skill_context_tokens=skill_context_tokens,
                completion_model_id=completion_model_id,
                tool_calls=tool_calls,
                consultations=consultations,
                reasoning=reasoning,
                info_blob_chunks=info_blob_chunks,
                generated_files=list(generated_files) if generated_files else None,
                logging_details=logging_details,
                history_revision=history_revision,
                mcp_tool_references=mcp_tool_references,
                skill_provenance=skill_provenance,
                skill_activation=skill_activation,
            )

    async def leave_feedback(
        self,
        session_id: UUID,
        feedback: SessionFeedback,
        assistant_id: UUID | None = None,
        group_chat_id: UUID | None = None,
        keep_existing_text: bool = False,
    ) -> SessionInDB:
        await self.get_session_ownership(
            session_id, assistant_id=assistant_id, group_chat_id=group_chat_id
        )
        session = await self.session_repo.add_feedback(
            feedback=feedback,
            id=session_id,
            keep_existing_text=keep_existing_text,
        )
        if session is None:
            raise NotFoundException("Session not found")
        return session

    async def get_message_partner(
        self, *, session_id: UUID, message_id: UUID
    ) -> OwnedChatPartner:
        """The assistant or group chat behind a message in the principal's conversation.

        Raises NotFoundException alike for a message outside the session, a
        conversation of another principal and one without a chat partner, so
        callers learn nothing about conversations that are not theirs.
        """
        principal = self._principal_columns()
        partner = await self.session_repo.get_owned_message_partner(
            session_id=session_id,
            message_id=message_id,
            tenant_id=self.user.tenant_id,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
        )
        if partner is None or (
            partner.test_draft_specialists
            and not await self.can_read_draft_tests(partner.assistant_id)
        ):
            raise NotFoundException("Message not found.")
        return partner

    async def set_message_feedback(
        self, *, session_id: UUID, message_id: UUID, feedback: MessageFeedback
    ) -> MessageFeedback:
        """Rate an answer in the principal's conversation, replacing an earlier rating.

        Separate from the conversation-level feedback (``leave_feedback``):
        neither overwrites the other.
        """
        principal = self._principal_columns()
        stored = await self.session_repo.set_message_feedback(
            session_id=session_id,
            message_id=message_id,
            tenant_id=self.user.tenant_id,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
            api_key_id=principal.api_key_id,
            feedback=feedback,
        )
        if stored is None:
            raise NotFoundException("Message not found.")
        return stored

    async def clear_message_feedback(
        self, *, session_id: UUID, message_id: UUID
    ) -> None:
        """Remove the rating of an answer in the principal's conversation.

        Idempotent, and scoped to the principal's own messages; resolve the
        message with ``get_message_partner`` first to report one that is not
        theirs.
        """
        principal = self._principal_columns()
        await self.session_repo.delete_message_feedback(
            session_id=session_id,
            message_id=message_id,
            tenant_id=self.user.tenant_id,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
        )

    async def get_sessions_by_group_chat(
        self,
        group_chat_id: UUID,
        limit: int | None = None,
        cursor: datetime | None = None,
        previous: bool = False,
        name_filter: str | None = None,
    ) -> tuple[list[SessionMetadataPublic], int]:
        principal = self._principal_columns()
        return await self.session_repo.get_metadata_by_group_chat(
            group_chat_id=group_chat_id,
            user_id=principal.user_id,
            service_principal_id=principal.service_principal_id,
            widget_id=principal.widget_id,
            visitor_id=principal.visitor_id,
            limit=limit,
            cursor=cursor,
            previous=previous,
            name_filter=name_filter,
        )
