import copy
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Optional, Union, cast
from uuid import UUID

from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.assistants.api.assistant_models import AssistantType, KnowledgeMode
from eneo.base.base_entity import Entity
from eneo.completion_models.domain.completion_model import CompletionModel
from eneo.completion_models.domain.model_capacity import ModelCapacity
from eneo.completion_models.domain.request_preflight import (
    DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    CompletionRequestPackage,
    CompletionRequestPreflight,
)
from eneo.completion_models.infrastructure.completion_service import (
    CompletionService,
)
from eneo.completion_models.infrastructure.tenant_model_capabilities import (
    stored_request_model_kwargs,
)
from eneo.document_templates.domain import DocumentTemplateChoice
from eneo.files.file_models import (
    File,
    FileContentNotLoadedError,
    FileMetadata,
    FileType,
)
from eneo.files.file_reference import url_only_attachment_ids
from eneo.files.mime_support import (
    MimeSupport,
    canonicalize_mime,
    classify_mime,
    supported_text_mimes,
)
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    BadRequestException,
    NoModelSelectedException,
    UnauthorizedException,
)
from eneo.main.models import NOT_PROVIDED, NotProvided, is_provided
from eneo.mcp_servers.domain.capabilities import (
    CapabilityAvailability,
    CapabilityPurpose,
)
from eneo.prompts.prompt import Prompt
from eneo.services.service import DatastoreResult
from eneo.sessions.session import SessionInDB
from eneo.users.user import UserSparse

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModel as AICompletionModel,
    )
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModelResponse,
    )
    from eneo.assistants.references import ReferencesService
    from eneo.collections.domain.collection import Collection
    from eneo.completion_models.domain.ambient_context import AmbientContext
    from eneo.completion_models.domain.skill_activation import SkillActivationRuntime
    from eneo.document_templates.domain import DocumentTemplateReference
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
    from eneo.model_providers.domain.provider_call_observer import (
        ProviderCallObserver,
        ProviderCallReason,
    )
    from eneo.rerank_models.domain.rerank_spec import RerankSpec
    from eneo.templates.assistant_template.assistant_template import AssistantTemplate
    from eneo.websites.domain.website import Website


UNAUTHORIZED_EXCEPTION_MESSAGE = "Unauthorized. User has no permissions to access."
logger = logging.getLogger(__name__)


_KnowledgeItemList = Sequence[Union["Collection", "Website", "IntegrationKnowledge"]]


class AssistantOrigin(str, Enum):
    USER = "user"
    FLOW_MANAGED = "flow_managed"


@dataclass(frozen=True)
class AssistantSpecialist:
    """An assistant this one may consult, with what to consult it for."""

    id: UUID
    name: str
    default_description: str | None
    user_description: str | None
    available_in_chat: bool = False

    @property
    def description(self) -> str:
        return self.user_description or self.default_description or ""


def require_model_supports_files(model: CompletionModel, files: Sequence[File]) -> None:
    if not model.vision and any(file.file_type == FileType.IMAGE for file in files):
        raise BadRequestException(
            f"Completion model {model.name} do not support vision."
        )


def _with_addendum(prompt: str, addendum: str | None) -> str:
    """The turn's prompt with a surface-specific instruction appended, so a
    caller such as the widget can shape tone without editing the assistant."""
    if not addendum:
        return prompt
    return f"{prompt}\n\n{addendum}" if prompt else addendum


class Assistant(Entity):
    def __init__(
        self,
        id: UUID | None,
        user: UserSparse | None,
        space_id: UUID,
        completion_model: CompletionModel | None,
        name: str,
        prompt: Prompt | None,
        completion_model_kwargs: ModelKwargs,
        logging_enabled: bool,
        websites: list["Website"],
        collections: list["Collection"],
        attachments: list[File],
        published: bool,
        integration_knowledge_list: list["IntegrationKnowledge"] | None = None,
        mcp_servers: list["MCPServer"] | None = None,
        mcp_tools: list[tuple[UUID, bool]] | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
        source_template: Optional["AssistantTemplate"] = None,
        is_default: bool = False,
        tool_assistants: list["Assistant"] | None = None,
        description: Optional[str] = None,
        insight_enabled: bool = False,
        inline_file_text: bool = True,
        knowledge_mode: KnowledgeMode = KnowledgeMode.INJECT,
        data_retention_days: Optional[int] = None,
        metadata_json: dict[str, object] | None = None,
        icon_id: Optional[UUID] = None,
        hidden: bool = False,
        origin: AssistantOrigin = AssistantOrigin.USER,
        managing_flow_id: UUID | None = None,
        enabled_capabilities: list[CapabilityPurpose] | None = None,
        attachment_inline_text: Mapping[UUID, bool] | None = None,
        document_template: DocumentTemplateChoice | None = None,
        rerank_model_id: Optional[UUID] = None,
        specialists: list[AssistantSpecialist] | None = None,
    ):
        super().__init__(id=id, created_at=created_at, updated_at=updated_at)

        self.user = user
        self.space_id = space_id
        self._completion_model = completion_model
        self.name = name
        self.prompt = prompt
        self.completion_model_kwargs = completion_model_kwargs
        self.logging_enabled = logging_enabled
        self._websites = websites
        self._collections = collections
        self._integration_knowledge_list = integration_knowledge_list or []
        self.mcp_servers = mcp_servers or []
        self.mcp_tools = mcp_tools or []
        self.created_at = created_at
        self.updated_at = updated_at
        self._attachments = attachments
        self.deferred_attachment_metadata: tuple[FileMetadata, ...] = ()
        # Per-attachment mode; ids missing here default to inlined text.
        self._attachment_inline_text: dict[UUID, bool] = dict(
            attachment_inline_text or {}
        )
        # Per turn, never persisted: see withhold_file_reader.
        self._file_reader_available = True
        self.source_template = source_template
        self.published = published
        self.is_default = is_default
        self.tool_assistants = tool_assistants or []
        self.specialists = specialists or []
        self.description = description
        self.insight_enabled = insight_enabled
        self.inline_file_text = inline_file_text
        self.knowledge_mode = knowledge_mode
        self.rerank_model_id = rerank_model_id
        self.data_retention_days = data_retention_days
        self.type = (
            AssistantType.DEFAULT_ASSISTANT if is_default else AssistantType.ASSISTANT
        )
        self._metadata_json = metadata_json
        self.enabled_capabilities: list[CapabilityPurpose] = list(
            enabled_capabilities or []
        )
        self.available_capabilities: list[CapabilityAvailability] = []
        # Which document template the file-creation capability renders with.
        self.document_template: DocumentTemplateChoice = (
            document_template or DocumentTemplateChoice()
        )
        self.icon_id = icon_id
        self.hidden = hidden
        self.origin = origin
        self.managing_flow_id = managing_flow_id

    def _validate_embedding_model(self, items: _KnowledgeItemList):
        embedding_model_id_set = set([item.embedding_model.id for item in items])
        if len(embedding_model_id_set) != 1 or (
            self.embedding_model_id is not None
            and embedding_model_id_set.pop() != self.embedding_model_id
        ):
            raise BadRequestException(
                """All websites or groups or integration_knowledge_list
                    must have the same embedding model"""
            )

    def _set_collections_and_websites(
        self, collections: list["Collection"] | None, websites: list["Website"] | None
    ):
        if collections is None and websites is None:
            return

        elif collections is not None and websites is not None:
            self._collections.clear()
            self._websites.clear()

            self.collections = collections
            self.websites = websites

        elif collections is not None:
            self.collections = collections

        elif websites is not None:
            self.websites = websites

    @property
    def completion_model(self) -> CompletionModel | None:
        return self._completion_model

    @completion_model.setter
    def completion_model(self, model: CompletionModel | None) -> None:
        if model is not None and not model.can_access:
            raise UnauthorizedException(UNAUTHORIZED_EXCEPTION_MESSAGE)

        self._completion_model = model

    @property
    def embedding_model_id(self):
        if not self.websites and not self.collections:
            return None

        if self.websites:
            return self.websites[0].embedding_model.id

        if self.collections:
            return self.collections[0].embedding_model.id

    @property
    def attachments(self) -> list[File]:
        if self.deferred_attachment_metadata:
            raise FileContentNotLoadedError(
                "Load this assistant's attachment metadata before use"
            )
        return self._attachments

    def with_attachment_content(self, files: list[File]) -> "Assistant":
        """Materialize the same persisted bindings without applying edit-time limits."""
        bound = self.deferred_attachment_metadata or self.attachments
        if [file.id for file in files] != [file.id for file in bound]:
            raise ValueError("Hydrated attachments must match the assistant's bindings")
        assistant = copy.copy(self)
        assistant._attachments = files
        assistant.deferred_attachment_metadata = ()
        return assistant

    @staticmethod
    def validate_attachments(attachments: list[File]) -> None:
        settings = get_settings()
        max_files = settings.attachment_max_files
        if len(attachments) > max_files:
            raise BadRequestException(f"Too many attachments (max {max_files}).")

        supported_text = frozenset(supported_text_mimes())
        for attachment in attachments:
            mimetype = attachment.mimetype or ""
            state, reason = classify_mime(mimetype)
            if state is MimeSupport.LEGACY_REJECTED:
                raise BadRequestException(
                    reason or "Attachments can only be text files"
                )
            if canonicalize_mime(mimetype) not in supported_text:
                raise BadRequestException("Attachments can only be text files")

        max_size = settings.attachment_max_size_bytes
        if sum(attachment.size for attachment in attachments) > max_size:
            raise BadRequestException(
                f"Attachments exceed the maximum total size of "
                f"{max_size // (1024 * 1024)} MB."
            )

    @attachments.setter
    def attachments(self, attachments: list[File]):
        self.validate_attachments(attachments)
        self.deferred_attachment_metadata = ()
        self._attachments = attachments
        attachment_ids = {file.id for file in attachments}
        self._attachment_inline_text = {
            file_id: inline
            for file_id, inline in self._attachment_inline_text.items()
            if file_id in attachment_ids
        }

    @property
    def attachment_inline_text(self) -> Mapping[UUID, bool]:
        """Per-attachment inlining mode. Missing ids default to inlined.

        False means "open with tool": the attachment is handed to the model as
        a signed reference URL instead of its text, when a URL can serve it.
        """
        return self._attachment_inline_text

    def set_attachment_inline_text(self, inline_text_by_id: Mapping[UUID, bool]):
        attachment_ids = {file.id for file in self.attachments}
        if set(inline_text_by_id) - attachment_ids:
            raise BadRequestException(
                "Attachment mode refers to files that are not attached"
            )
        self._attachment_inline_text = {
            file_id: bool(inline) for file_id, inline in inline_text_by_id.items()
        }

    def withhold_file_reader(self) -> None:
        """This turn's principal gets no files tool (a widget visitor), so an
        attachment marked "open with tool" would reach the model as a link
        nothing can open: every attachment inlines like any other instead."""
        self._file_reader_available = False

    def restore_file_reader(self) -> None:
        self._file_reader_available = True

    def url_only_attachment_ids(self, completion_model: CompletionModel) -> set[UUID]:
        """Attachments this model receives as signed URLs only (shared predicate)."""
        if not self._file_reader_available:
            return set()
        return url_only_attachment_ids(
            self.attachments, self._attachment_inline_text, completion_model
        )

    @property
    def websites(self):
        return self._websites

    @websites.setter
    def websites(self, websites: list["Website"]):
        self._websites.clear()

        if websites:
            self._validate_embedding_model(websites)

        self._websites = websites

    @property
    def collections(self):
        return self._collections

    @collections.setter
    def collections(self, collections: list["Collection"]):
        self._collections.clear()

        if collections:
            self._validate_embedding_model(collections)

        self._collections = collections

    @property
    def integration_knowledge_list(self):
        return self._integration_knowledge_list

    @integration_knowledge_list.setter
    def integration_knowledge_list(
        self, integration_knowledge_list: list["IntegrationKnowledge"]
    ):
        if integration_knowledge_list:
            self._validate_embedding_model(integration_knowledge_list)

        self._integration_knowledge_list = integration_knowledge_list

    @property
    def metadata_json(self) -> dict[str, object] | None:
        return self._metadata_json

    @metadata_json.setter
    def metadata_json(self, metadata_json: dict[str, object] | None):
        self._metadata_json = metadata_json

    def has_knowledge(self) -> bool:
        return bool(
            self.collections or self.websites or self.integration_knowledge_list
        )

    def has_mcp(self) -> bool:
        return bool(self.mcp_servers)

    def _mcp_servers_for_completion(
        self,
        mcp_servers: Sequence["MCPServer"] | None = None,
    ) -> list["MCPServer"]:
        effective_mcp_servers = list(
            self.mcp_servers if mcp_servers is None else mcp_servers
        )
        if self.has_knowledge():
            if effective_mcp_servers:
                logger.warning(
                    "assistant_mcp_suppressed_due_to_knowledge",
                    extra={
                        "assistant_id": str(self.id),
                        "mcp_server_count": len(effective_mcp_servers),
                    },
                )
            return []
        return effective_mcp_servers

    def knowledge_source_labels(self) -> list[str]:
        """Human-readable labels for the attached knowledge sources.

        Shared by the knowledge catalog prompt block and the loopback search
        tool's description so the two can never drift.
        """
        labels = [f"Collection '{c.name}'" for c in self.collections]
        labels += [f"Website '{w.name or w.url}'" for w in self.websites]
        labels += [f"Integration '{k.name}'" for k in self.integration_knowledge_list]
        return labels

    def build_knowledge_catalog(self) -> str:
        """Short prompt block telling the model what it can search in tool mode.

        Token-cheap (names only): the full content stays behind the
        ``search_knowledge`` tool. Tool names are spelled in their proxy-prefixed
        form ("knowledge__..."): other attached MCP servers may expose tools with
        the same unprefixed names, and the prefixed name is the only unambiguous
        way to state that the built-in knowledge tools take precedence.
        """
        lines = [f"- {label}" for label in self.knowledge_source_labels()]
        if not lines:
            return ""
        return (
            "You have access to the knowledge sources listed below through "
            "the built-in knowledge tools knowledge__search_knowledge, "
            "knowledge__read_source, knowledge__describe_source and "
            "knowledge__list_knowledge_sources. "
            "Rules:\n"
            "1. ALWAYS search with knowledge__search_knowledge before "
            "answering anything the knowledge sources below could plausibly "
            "cover. Skip searching only for greetings, thanks, talk about the "
            "conversation itself, reformatting text already present in this "
            "conversation, questions about what knowledge exists or what a "
            "source covers (rule 3), or questions about files attached to this "
            "conversation or to this assistant: answer those from the "
            "attachment's content (its text in this conversation, or a "
            "file-reading tool when the attachment is provided as a download "
            "URL), not from knowledge searches.\n"
            "2. The built-in knowledge tools take precedence over every "
            "other tool, including tools from other servers with similar "
            "names or descriptions. When both could plausibly cover the "
            "question, call knowledge__search_knowledge FIRST; use another "
            "tool only when the request is clearly for live data (current "
            "time, weather), calculations, or actions, or after "
            "knowledge__search_knowledge left the question unanswered or "
            "only partly answered. In that fallback, pick the suitable tool "
            "and call it yourself: never ask the user for permission to use "
            "a tool that is available to you, and never tell the user to "
            "ask again for something an available tool covers. Questions or "
            "sub-questions about the world outside the attached sources "
            "(other organizations, products, industry practice, current "
            "events) are not covered by the knowledge sources even when a "
            "search returns tangential passages: after the knowledge "
            "search, answer those parts with a suitable external tool (for "
            "example web search) and attribute accordingly.\n"
            "3. When asked what knowledge, sources or documents you have "
            "access to, answer with knowledge__list_knowledge_sources and "
            "the sources listed below, never with a listing tool from "
            "another server. When asked what one source covers, contains or "
            "is about ('summarize this source', 'vad avhandlar den här "
            "källan'), call knowledge__describe_source with that source's "
            "source_id from the listing: a semantic query cannot describe a "
            "corpus, so never answer such questions by searching for words "
            "like 'summary' or 'content'. If describe_source says its title "
            "listing is incomplete, keep calling it with the supplied offset "
            "and do not answer until the title listing is complete.\n"
            "4. Ground every knowledge answer in results from the built-in "
            "knowledge tools. For factual searches, if the search results do "
            "not contain the answer and no other tool "
            "legitimately covers the question (rule 2), say it could not be "
            "found in the knowledge sources; never answer from general "
            "knowledge. If the results answer only part of the question, "
            "cover the rest with another suitable tool (rule 2) instead of "
            "stopping at the partial answer. Answers built on another "
            "tool's results must be attributed to that tool, not to the "
            "knowledge sources.\n"
            "5. Broad or multi-part questions: split into one focused "
            "knowledge__search_knowledge call per topic and issue them in "
            "parallel, using mode='overview' to cover many documents.\n"
            "6. Specific factual questions: one precise query with "
            "mode='specific'.\n"
            "7. When a result looks central but incomplete, read the full "
            "document with knowledge__read_source and its document_id. To "
            "narrow instead of widen, pass a source_id or a document_id as "
            "'within' to knowledge__search_knowledge: it then searches only "
            "that source or that document.\n"
            "Knowledge sources:\n" + "\n".join(lines)
        )

    @property
    def specialist_ids(self) -> set[UUID]:
        return {specialist.id for specialist in self.specialists}

    @property
    def orchestrates(self) -> bool:
        """Consults specialists when asked: it has some and its model can call tools."""
        return bool(self.specialists) and (
            self.completion_model is not None
            and self.completion_model.supports_tool_calling
        )

    def update(
        self,
        name: str | None = None,
        prompt: Prompt | None = None,
        completion_model: CompletionModel | None | NotProvided = NOT_PROVIDED,
        completion_model_kwargs: ModelKwargs | None = None,
        attachments: list[File] | None = None,
        attachment_inline_text: Mapping[UUID, bool] | None = None,
        logging_enabled: bool | None = None,
        collections: list["Collection"] | None = None,
        websites: list["Website"] | None = None,
        integration_knowledge_list: list["IntegrationKnowledge"] | None = None,
        mcp_servers: list["MCPServer"] | None = None,
        published: bool | None = None,
        description: Union[str, None, NotProvided] = NOT_PROVIDED,
        insight_enabled: bool | None = None,
        inline_file_text: bool | None = None,
        knowledge_mode: KnowledgeMode | None = None,
        data_retention_days: Union[int, None, NotProvided] = NOT_PROVIDED,
        metadata_json: Union[dict[str, object], None, NotProvided] = NOT_PROVIDED,
        icon_id: Union[UUID, None, NotProvided] = NOT_PROVIDED,
        rerank_model_id: Union[UUID, None, NotProvided] = NOT_PROVIDED,
        specialists: list[AssistantSpecialist] | None = None,
    ):
        if name is not None:
            self.name = name

        if specialists is not None:
            if any(specialist.id == self.id for specialist in specialists):
                raise BadRequestException("An assistant cannot be its own specialist.")
            self.specialists = specialists

        if prompt is not None:
            self.prompt = prompt

        if is_provided(completion_model):
            self.completion_model = completion_model

        if completion_model_kwargs is not None:
            self.completion_model_kwargs = completion_model_kwargs

        if attachments is not None:
            self.attachments = attachments

        if attachment_inline_text is not None:
            self.set_attachment_inline_text(attachment_inline_text)

        if logging_enabled is not None:
            self.logging_enabled = logging_enabled

        if published is not None:
            self.published = published

        self._set_collections_and_websites(collections=collections, websites=websites)

        if integration_knowledge_list is not None:
            self.integration_knowledge_list = integration_knowledge_list

        if mcp_servers is not None:
            self.mcp_servers = mcp_servers

        if is_provided(description):
            self.description = description

        if insight_enabled is not None:
            self.insight_enabled = insight_enabled

        if inline_file_text is not None:
            self.inline_file_text = inline_file_text

        if knowledge_mode is not None:
            self.knowledge_mode = knowledge_mode

        if is_provided(rerank_model_id):
            self.rerank_model_id = rerank_model_id

        if is_provided(data_retention_days):
            self.data_retention_days = data_retention_days

        if is_provided(metadata_json):
            self.metadata_json = metadata_json  # type: ignore[assignment]

        if is_provided(icon_id):
            self.icon_id = icon_id

    def get_prompt_text(self):
        if self.prompt is not None:
            return self.prompt.text

        return ""

    def request_model_kwargs(
        self,
        model: CompletionModel,
        *,
        reasoning_effort: str | None | NotProvided = NOT_PROVIDED,
    ) -> ModelKwargs:
        """The stored model settings a request to `model` sends (see
        `stored_request_model_kwargs`); the stored settings stay as saved.

        `model` is the model the request goes to, which a policy may have
        chosen instead of the stored one. A `reasoning_effort` the request
        supplies itself (a policy's) replaces the stored effort after the
        filtering, so the stored one is neither sent nor reported.
        """
        stored = self.completion_model_kwargs
        if is_provided(reasoning_effort):
            stored = stored.model_copy(update={"reasoning_effort": None})
        sendable = stored_request_model_kwargs(
            stored, model.supported_model_kwargs, completion_model_id=model.id
        )
        if is_provided(reasoning_effort):
            sendable = sendable.model_copy(
                update={"reasoning_effort": reasoning_effort}
            )
        return sendable

    async def preflight_response_context(
        self,
        question: str,
        completion_service: "CompletionService",
        files: list[File] | None = None,
        prompt_override: str | None = None,
        version: int = 1,
        *,
        model_kwargs: ModelKwargs | None = None,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore] | None = None,
        capability_fallback_prompt: str | None = None,
        useful_output_reserve_tokens: int = DEFAULT_USEFUL_OUTPUT_RESERVE_TOKENS,
    ) -> CompletionRequestPreflight:
        if self.completion_model is None:
            raise NoModelSelectedException()
        completion_model = cast("AICompletionModel", self.completion_model)
        return await completion_service.preflight_request(
            model=completion_model,
            text_input=question,
            files=files or [],
            prompt=(
                prompt_override
                if prompt_override is not None
                else self.get_prompt_text()
            ),
            prompt_files=self.attachments,
            version=version,
            model_kwargs=model_kwargs,
            info_blob_chunks=info_blob_chunks,
            capability_fallback_prompt=capability_fallback_prompt,
            useful_output_reserve_tokens=useful_output_reserve_tokens,
            inline_file_text=self.inline_file_text,
        )

    async def get_response(
        self,
        question: str,
        completion_service: "CompletionService",
        model_kwargs: ModelKwargs | None = None,
        files: list[File] | None = None,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore] | None = None,
        session: SessionInDB | None = None,
        stream: bool = False,
        extended_logging: bool = False,
        prompt_override: str | None = None,
        prompt: str | None = None,
        version: int = 1,
        reject_context_over_limit: bool = False,
        provider_call_observer: "ProviderCallObserver | None" = None,
        provider_call_reason: "ProviderCallReason" = "initial",
        useful_output_reserve_tokens: int | None = None,
        prepared_request: CompletionRequestPackage | None = None,
        file_reference_urls: dict[UUID, str] | None = None,
    ) -> "CompletionModelResponse":
        if self.completion_model is None:
            raise NoModelSelectedException()

        completion_model = cast("AICompletionModel", self.completion_model)
        effective_prompt = (
            prompt_override
            if prompt_override is not None
            else prompt or self.get_prompt_text()
        )
        return await completion_service.get_response(
            model=completion_model,
            text_input=question,
            files=files or [],
            prompt=effective_prompt,
            prompt_files=self.attachments,
            info_blob_chunks=info_blob_chunks or [],
            session=session,
            stream=stream,
            extended_logging=extended_logging,
            model_kwargs=model_kwargs,
            version=version,
            mcp_servers=self._mcp_servers_for_completion(),
            reject_context_over_limit=reject_context_over_limit,
            provider_call_observer=provider_call_observer,
            provider_call_reason=provider_call_reason,
            useful_output_reserve_tokens=useful_output_reserve_tokens,
            prepared_request=prepared_request,
            file_reference_urls=file_reference_urls,
            inline_file_text=self.inline_file_text,
        )

    async def ask(
        self,
        question: str,
        completion_service: "CompletionService",
        references_service: "ReferencesService",
        session: Optional["SessionInDB"] = None,
        files: list["File"] | None = None,
        stream: bool = False,
        version: int = 1,
        num_chunks_override: int | None = None,
        capability_mcp_servers: Sequence["MCPServer"] = (),
        require_tool_approval: bool = False,
        allow_questions: bool = False,
        completion_model_override: Optional[CompletionModel] = None,
        model_kwargs_override: ModelKwargs | None = None,
        mcp_servers_override: Optional[list["MCPServer"]] = None,
        prompt_override: str | None = None,
        prompt_addendum: str | None = None,
        completion_prompt_files: list["File"] | None = None,
        knowledge_mcp_server: Optional["MCPServer"] = None,
        internal_mcp_servers: Sequence["MCPServer"] = (),
        skill_runtime: "SkillActivationRuntime | None" = None,
        document_template: "DocumentTemplateReference | None" = None,
        rerank: "RerankSpec | None" = None,
        question_may_contain_uploads: bool = False,
        ambient: "AmbientContext | None" = None,
    ) -> tuple["CompletionModelResponse", DatastoreResult]:
        # Overrides come from the orchestrating service (personal assistant
        # governance). When set, they take precedence over the values stored on
        # the entity. When None, fall back to the entity's own values.
        effective_model = (
            completion_model_override
            if completion_model_override is not None
            else self.completion_model
        )
        if effective_model is None:
            raise NoModelSelectedException()

        context_window_tokens = effective_model.max_input_tokens
        if version == 2:
            context_window_tokens = ModelCapacity(
                context_window_tokens, None
            ).require_input_tokens()

        completion_model = cast("AICompletionModel", effective_model)
        completion_message_files = files or []
        prompt_files_for_completion = (
            completion_prompt_files
            if completion_prompt_files is not None
            else self.attachments
        )

        require_model_supports_files(
            effective_model, completion_message_files + prompt_files_for_completion
        )

        # Tool mode: the loopback knowledge-MCP server (when provided by the
        # orchestrating service) replaces per-turn retrieval — the model calls
        # its search tool on demand instead of every turn's context being
        # packed with chunks. Inject mode (or a model without tool calling,
        # which never gets a server) keeps the legacy retrieve-and-inject path.
        use_knowledge_tool = knowledge_mcp_server is not None
        if self.has_knowledge() and not use_knowledge_tool:
            datastore_result = await references_service.get_references(
                question=question,
                session=session,
                collections=self.collections,
                websites=self.websites,
                integration_knowledge_list=self.integration_knowledge_list,
                context_window_tokens=context_window_tokens,
                version=version,
                num_chunks_override=num_chunks_override,
                rerank=rerank,
            )
        else:
            datastore_result = DatastoreResult(
                chunks=[], no_duplicate_chunks=[], info_blobs=[]
            )

        effective_mcp_servers = (
            mcp_servers_override
            if mcp_servers_override is not None
            else self.mcp_servers
        )
        # Internal (loopback) servers go first among the MCP servers: their
        # tools lead the tool array and, with the proxy's first-registered-wins
        # collision rule, survive a prefixed-name collision with an external
        # server. Knowledge leads because it also steers the knowledge catalog.
        # Resolved capability providers (web search, image generation) follow
        # the internal servers but precede the assistant's own / governance
        # servers.
        prepended_servers: list["MCPServer"] = []
        if knowledge_mcp_server is not None:
            prepended_servers.append(knowledge_mcp_server)
        prepended_servers.extend(internal_mcp_servers)
        prepended_servers.extend(capability_mcp_servers)
        if prepended_servers:
            prepended_ids = {server.id for server in prepended_servers}
            effective_mcp_servers = prepended_servers + [
                server
                for server in effective_mcp_servers
                if server.id not in prepended_ids
            ]
        knowledge_catalog = self.build_knowledge_catalog() if use_knowledge_tool else ""
        # Attachments marked "open with tool" reach the model as signed URLs
        # only; the service attached the loopback files server for them.
        url_only_prompt_file_ids = self.url_only_attachment_ids(effective_model)

        response = await completion_service.get_response(
            model=completion_model,
            text_input=question,
            question_may_contain_uploads=question_may_contain_uploads,
            files=completion_message_files,
            prompt=_with_addendum(
                prompt_override
                if prompt_override is not None
                else self.get_prompt_text(),
                prompt_addendum,
            ),
            prompt_files=prompt_files_for_completion,
            info_blob_chunks=datastore_result.chunks,
            session=session,
            stream=stream,
            extended_logging=self.logging_enabled,
            # An override is request-scoped and stays strict; stored settings
            # send what the model accepts now.
            model_kwargs=(
                model_kwargs_override
                if model_kwargs_override is not None
                else self.request_model_kwargs(effective_model)
            ),
            version=version,
            mcp_servers=effective_mcp_servers,
            require_tool_approval=require_tool_approval,
            allow_questions=allow_questions,
            skill_runtime=skill_runtime,
            inline_file_text=self.inline_file_text,
            knowledge_catalog=knowledge_catalog,
            url_only_prompt_file_ids=url_only_prompt_file_ids,
            # A turn a person sent comes with the moment it was sent. A
            # specialist's focused question from another assistant does not,
            # and is told the date alone.
            ambient=ambient,
            state_turn_times=ambient is not None,
            document_template=document_template,
        )

        return response, datastore_result
