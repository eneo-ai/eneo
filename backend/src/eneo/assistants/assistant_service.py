import asyncio
import copy
import re
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator, Callable, Collection, Sequence
from collections.abc import Set as AbstractSet
from contextlib import aclosing, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Optional, TypeVar, cast
from uuid import UUID, uuid4

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    GeneratedFile,
    McpToolReference,
    ModelKwargs,
    ResponseType,
    TokenUsage,
    ToolCallMetadata,
    function_definition_to_tool,
)
from eneo.assistants.api.assistant_models import AssistantResponse
from eneo.assistants.assistant import (
    Assistant,
    AssistantOrigin,
    AssistantSpecialist,
    require_model_supports_files,
)
from eneo.assistants.assistant_factory import AssistantFactory
from eneo.assistants.assistant_repo import (
    AssistantRepository,
    PersonalDefaultValidationInput,
)
from eneo.assistants.assistant_update import (
    AssistantUpdate,
    AssistantUpdateCaller,
    AssistantUpdateCommand,
)
from eneo.assistants.delegation import (
    AssistantCandidate,
    AssistantDelegation,
    AssistantDelegationPlan,
    ConsultationRequest,
    current_assistant_delegation,
)
from eneo.assistants.reference_tags import (
    InlineReferenceScanner,
    extract_inline_reference_ids,
)
from eneo.authentication.api_key_scope_revoker import ApiKeyScopeRevoker
from eneo.authentication.auth_models import ApiKeyScopeType, ApiKeyStateReasonCode
from eneo.authentication.auth_service import AuthService
from eneo.completion_models.domain.ambient_context import AmbientContext
from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimitReached,
    current_execution_budget,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)
from eneo.completion_models.infrastructure.context_builder import (
    count_tokens,
    history_may_contain_uploads,
)
from eneo.completion_models.infrastructure.tenant_model_capabilities import (
    validate_model_kwargs_update,
)
from eneo.files.attachment_budget import (
    assert_prompt_and_files_fit_context,
    attachment_token_ceiling,
)
from eneo.files.file_models import File, FileType, FileWithoutContent
from eneo.files.file_reference import (
    inline_file_text_for_model,
    inlined_attachments,
    url_only_file_ids,
)
from eneo.files.file_service import FileService, require_requested_files
from eneo.files.generated_documents import GeneratedDocumentRejected
from eneo.governance_policy.domain.policy_resolver import (
    select_effective_completion_model,
    select_effective_inline_file_text,
    select_effective_reasoning_effort,
)
from eneo.help_assistants.application.ask_guard import assert_not_helper_assistant
from eneo.help_assistants.infrastructure.help_assistant_assignment_history_repo import (  # noqa: E501
    HelpAssistantAssignmentHistoryRepo,
)
from eneo.help_assistants.infrastructure.org_space_assistant_role_repo import (
    OrgSpaceAssistantRoleRepo,
)
from eneo.icons.icon_repo import IconRepository
from eneo.internal_mcp import (
    build_files_mcp_server,
    build_knowledge_mcp_server,
    resolve_internal_mcp_availability,
)
from eneo.internal_mcp.builtin_tools import with_live_builtin_tools
from eneo.main.config import get_settings
from eneo.main.exceptions import (
    BadRequestException,
    FileTooLargeException,
    KnowledgeModelUnavailableException,
    ModelNotAvailableException,
    NoModelSelectedException,
    NotFoundException,
    SecurityClassificationMismatchException,
    UnauthorizedException,
)
from eneo.main.logging import get_logger
from eneo.main.models import (
    NOT_PROVIDED,
    NotProvided,
    ResourcePermission,
    is_provided,
)
from eneo.main.stream_lifecycle import (
    OwnedAsyncGenerator,
    aclose_if_possible,
    finalizing,
)
from eneo.mcp_servers.application.bundled_tools import with_live_bundled_tools
from eneo.mcp_servers.application.capability_resolver import (
    general_servers_for_space,
    resolve_capability_servers,
)
from eneo.mcp_servers.domain.capabilities import (
    CapabilityPurpose,
)
from eneo.mcp_servers.domain.entities.mcp_server import (
    GENERAL_PURPOSE,
    allowed_capability_purposes,
    duplicate_capability_purposes,
    is_builtin_provider,
    is_bundled_server,
    is_capability_purpose,
)
from eneo.object_content.content import ObjectContentError
from eneo.prompts.prompt import Prompt
from eneo.prompts.prompt_service import PromptService
from eneo.questions.question import (
    ConsultationInfo,
    ToolAssistant,
    ToolCallInfo,
    UseTools,
)
from eneo.roles.permissions import (
    Permission,
    validate_permission,
    validate_permissions,
)
from eneo.services.service import DatastoreResult
from eneo.services.service_repo import ServiceRepository
from eneo.skills.domain.personal_chat_skill_layers import (
    PersonalSkillLayerSave,
    assert_personal_skill_layer_save,
)
from eneo.skills.domain.skill import (
    AssistantPinAdvanceIncompatibleReason,
    AssistantSkillConfigurationProjection,
    AssistantSkillRuntimeProjection,
    PersonalChatPinOverride,
    PersonalSkillLayerDecision,
    ResolvedSkillBinding,
    SkillActivationEvidence,
    SkillActivationFallbackReason,
    SkillActivationMode,
    SkillActivationRejectionReason,
    SkillActivationUnavailableException,
    SkillAttachmentLimitError,
    SkillBindingProjection,
    SkillBindingRevisionConflictError,
    SkillBindingSource,
    SkillComposition,
    SkillExecutionReference,
    SkillRuntimePolicy,
    SkillRuntimeResolution,
    SkillTurnEffectiveMode,
    SkillTurnPlan,
    validate_skill_binding_group,
)
from eneo.skills.infrastructure.skill_repo_impl import (
    acquire_personal_default_fit_lock,
)
from eneo.spaces.api.space_models import WizardType
from eneo.spaces.space_repo import AssistantMCPServerProjection
from eneo.spaces.space_service import SpaceService
from eneo.templates.assistant_template.assistant_template_service import (
    AssistantTemplateService,
)
from eneo.tokens.token_utils import (
    log_token_count_drift,
    measure_provider_input_reserve,
)
from eneo.users.user import UserInDB, UserState
from eneo.users.user_repo import UsersRepository
from eneo.widgets.application.widget_authentication_service import (
    WidgetAuthenticationService,
)
from eneo.widgets.application.widget_question_tokens import (
    WidgetQuestionTokens,
    current_widget_question_tokens,
)
from eneo.widgets.domain.exceptions import WidgetPublicError
from eneo.widgets.domain.visitor import VISITOR_CAPABILITY_PURPOSES
from eneo.workflows.step_repo import StepRepository

logger = get_logger(__name__)

# Preparing a specialist can fail for reasons that are that member's problem,
# not the group's: hidden from the caller, deleted, no model, a model or
# embedding model not enabled in the space, a classification mismatch, or a
# configuration the preparation step rejects outright.
_UNAVAILABLE_CANDIDATE: tuple[type[Exception], ...] = (
    UnauthorizedException,
    NotFoundException,
    NoModelSelectedException,
    ModelNotAvailableException,
    KnowledgeModelUnavailableException,
    SecurityClassificationMismatchException,
    BadRequestException,
    ObjectContentError,
)

_IMAGE_EXTENSIONS = {
    "image/jpeg": "jpeg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _extension_for_mime(mime_type: str) -> str:
    return _IMAGE_EXTENSIONS.get(mime_type.lower().split(";", 1)[0].strip(), "png")


def _stored_tool_steps(steps: list[ToolCallMetadata]) -> list[ToolCallInfo]:
    return [ToolCallInfo.model_validate(step, from_attributes=True) for step in steps]


def _attach_generated_file_ids(
    tool_calls: list[ToolCallInfo], ids_by_call: dict[str, list[UUID]]
) -> None:
    """Record on each tool call which generated files it produced.

    Image chunks arrive before the tool-call metadata that references them
    (and approval entries may pre-exist), so the link is applied once every
    chunk is in rather than at either event.
    """
    if not ids_by_call:
        return
    occurrences = Counter(call.tool_call_id for call in tool_calls)
    for tool_call in tool_calls:
        if occurrences[tool_call.tool_call_id] > 1:
            continue  # The output stays on the question; its producing step is ambiguous.
        ids = ids_by_call.get(tool_call.tool_call_id or "")
        if ids:
            tool_call.generated_file_ids = list(ids)


# Personal defaults are validated tenant-wide; pages keep a fleet-sized
# tenant from being resident in memory all at once.
_PERSONAL_DEFAULT_VALIDATION_PAGE_SIZE = 100

_ON_DEMAND_REJECTION_DEFAULT = (
    "On-demand Skills cannot be enabled for this configuration"
)
_ON_DEMAND_REJECTION_MESSAGES: dict[SkillActivationFallbackReason, str] = {
    SkillActivationFallbackReason.SELECTIVE_ACTIVATION_DISABLED: (
        "On-demand Skills are disabled by the organisation runtime policy"
    ),
    SkillActivationFallbackReason.MODEL_LACKS_TOOL_CALLING: (
        "The selected completion model does not support on-demand Skills"
    ),
    SkillActivationFallbackReason.CATALOG_BUDGET_EXCEEDED: (
        "The on-demand Skill catalogue exceeds the configured context allowance"
    ),
    SkillActivationFallbackReason.TOKEN_MEASUREMENT_UNAVAILABLE: (
        "The selected completion model cannot measure the Skill catalogue exactly"
    ),
}
_PERSONAL_CHAT_SAFE_FALLBACK_REASONS = frozenset(
    {
        SkillActivationFallbackReason.MODEL_LACKS_TOOL_CALLING,
        SkillActivationFallbackReason.CATALOG_BUDGET_EXCEEDED,
        SkillActivationFallbackReason.TOKEN_MEASUREMENT_UNAVAILABLE,
    }
)
# Personal Chat can inherit a model that its policy editor did not choose. Those
# model limitations degrade to Always-only; the tenant's off switch must not.
_ON_DEMAND_CANDIDATE_REJECTION_MESSAGES: dict[
    SkillActivationRejectionReason,
    str,
] = {
    SkillActivationRejectionReason.CONTEXT_LIMIT_EXCEEDED: (
        "exceeds the configured context allowance"
    ),
    SkillActivationRejectionReason.TOKEN_MEASUREMENT_UNAVAILABLE: (
        "cannot be measured exactly by the selected completion model"
    ),
    SkillActivationRejectionReason.MODEL_CONTEXT_LIMIT_EXCEEDED: (
        "does not fit the selected completion model context"
    ),
}


if TYPE_CHECKING:
    from eneo.actors import ActorManager
    from eneo.actors.actors.space_actor import PublishableResource, SpaceActor
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModel as AICompletionModel,
    )
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModelPublic,
        CompletionModelResponse,
    )
    from eneo.assistants.references import ReferencesService
    from eneo.audit.application.audit_service import AuditService
    from eneo.completion_models.application import CompletionModelCRUDService
    from eneo.completion_models.domain.completion_model import CompletionModel
    from eneo.completion_models.domain.skill_activation import (
        SkillActivationRuntime,
    )
    from eneo.completion_models.infrastructure.adapters.base_adapter import (
        CompletionModelAdapter,
    )
    from eneo.completion_models.infrastructure.completion_service import (
        CompletionService,
    )
    from eneo.document_templates.domain import DocumentTemplateReference
    from eneo.files.file_models import File
    from eneo.flows.application.flow_authoring_chat import AuthoringChatBinding
    from eneo.governance_policy.application.effective_config_service import (
        EffectiveConfigService,
    )
    from eneo.governance_policy.domain.policy_resolver import EffectiveConfig
    from eneo.integration.domain.repositories.integration_knowledge_repo import (
        IntegrationKnowledgeRepository,
    )
    from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
    from eneo.rerank_models.application.rerank_service import RerankService
    from eneo.rerank_models.domain.rerank_spec import RerankSpec
    from eneo.sessions.session import SessionInDB
    from eneo.sessions.session_service import SessionService
    from eneo.skills.application.skill_service import SkillService
    from eneo.spaces.api.space_models import TemplateCreate
    from eneo.spaces.space import Space
    from eneo.spaces.space_repo import SpaceRepository

logger = get_logger(__name__)


@dataclass(frozen=True)
class AssistantCompletionFileInputs:
    completion_message_files: list[File]
    completion_prompt_files: list[File]


@dataclass(frozen=True)
class _PreparedAssistantTurn:
    """Request-local authorization and configuration, before history writes.

    Only AssistantService creates and consumes this value. It is neither a
    persisted authorization grant nor safe to reuse in a later request.
    """

    active_assistant: "Assistant"
    assistant_to_ask: "Assistant"
    space: "Space"
    files: "list[File]"
    cleaned_question: "str"
    effective_completion_model: "CompletionModel"
    completion_model_override: "CompletionModel | None"
    model_kwargs_override: "ModelKwargs | None"
    mcp_servers_override: "list[MCPServer]"
    capability_mcp_servers: "list[MCPServer]"
    prompt_override: "str | None"
    skill_plan: "SkillTurnPlan"
    skill_runtime: "SkillActivationRuntime"
    skill_composition: SkillComposition
    skill_activation: SkillActivationEvidence
    model_route: str
    initial_skill_context_tokens: int
    is_personal_default: bool
    # The flow a hidden assistant's chat edits; its turns get the flows tools,
    # the changing ones only while the chat is in edit mode.
    authoring_chat: "AuthoringChatBinding | None" = None
    flow_sketch_enabled: bool = False
    specialist_of_id: UUID | None = None
    widget_prompt_tokens: int = 0

    def provider_policy(self) -> tuple[object, ...]:
        return (
            self.effective_completion_model.id,
            self.effective_completion_model.provider_id,
            self.model_route,
            self.assistant_to_ask.updated_at,
            self.prompt_override,
            self.skill_plan,
            self.model_kwargs_override,
            tuple(
                (
                    server.id,
                    server.is_enabled,
                    server.http_url,
                    server.http_auth_type,
                    server.security_classification,
                    tuple(
                        (
                            tool.name,
                            tool.is_enabled_by_default,
                            tool.requires_approval,
                            tool.removed_from_remote,
                        )
                        for tool in server.tools
                    ),
                )
                for server in [
                    *self.mcp_servers_override,
                    *self.capability_mcp_servers,
                ]
            ),
        )


@dataclass(frozen=True)
class _ResolvedDelegation:
    """The specialists bound for one question and their expected policies."""

    plan: AssistantDelegationPlan
    policies: dict[UUID, tuple[object, ...]]
    unavailable_candidates: int


@dataclass(frozen=True)
class _AssistantTurnResources:
    knowledge: "MCPServer | None"
    files: "MCPServer | None"
    document_template: "DocumentTemplateReference | None"
    rerank: "RerankSpec | None"
    mcp_servers: "list[MCPServer]"
    capabilities: "list[MCPServer]"
    # The loopback flows tools of a flow authoring chat.
    flows: "MCPServer | None" = None


@dataclass(frozen=True)
class NonStreamingAnswer:
    """A complete answer, with the files its tools made, for a non-streaming ask."""

    text: str
    generated_files: tuple[File, ...] = ()


@dataclass(frozen=True)
class AssistantPreflightTarget:
    space: "Space"
    assistant: Assistant
    effective_config: "EffectiveConfig | None"


@dataclass(frozen=True)
class AssistantPreflightBaseline:
    prompt_tokens: int
    skill_context_tokens: int
    attachments: list[File]


@dataclass(frozen=True)
class HelpAssistantTurn:
    """A help assistant and the general MCP servers its space lets it call now."""

    assistant: Assistant
    mcp_servers: list["MCPServer"]


AT_TAG_PATTERN = r"<eneo-at-tag: @[^>]+>"


def clean_eneo_tag(input_string: str) -> str:
    return re.sub(AT_TAG_PATTERN, "", input_string)


def _reject_direct_flow_managed_assistant_mutation(
    assistant: Assistant, *, action: str
) -> None:
    if assistant.origin != AssistantOrigin.FLOW_MANAGED:
        return

    raise BadRequestException(
        "Flow-managed assistants must be modified through flow endpoints.",
        code="flow_managed_assistant",
        context={
            "assistant_id": str(assistant.id),
            "flow_id": (
                str(assistant.managing_flow_id)
                if assistant.managing_flow_id is not None
                else None
            ),
            "action": action,
        },
    )


def _injected_blob_reference_id(blob_id: UUID) -> UUID:
    # The reference row needs its own primary key because the same blob can be
    # cited by many questions, but the specialist cites the blob's own 8-char
    # prefix, so the reference keeps it.
    return UUID(hex=blob_id.hex[:8] + uuid4().hex[8:])


TReference = TypeVar("TReference")


def get_references(
    response_string: str,
    info_blobs: Sequence[TReference],
    version: int = 1,
    get_id_func: Callable[[TReference], object] | None = None,
) -> list[TReference]:
    if version == 1:
        return list(info_blobs)

    # Preserve order, remove duplicates
    info_blob_ids = extract_inline_reference_ids(response_string)

    if get_id_func is None:

        def _default_get_id_func(blob: object) -> object:
            return getattr(blob, "id", getattr(blob, "info_blob_id", None))

        get_id_func = _default_get_id_func

    def _get_blob(blob_id: str):
        return next(
            (blob for blob in info_blobs if str(get_id_func(blob))[:8] == blob_id), None
        )

    blobs = [_get_blob(blob_id) for blob_id in info_blob_ids]

    return [blob for blob in blobs if blob is not None]


def is_display_only_mime(mime_type: str | None) -> bool:
    """Display-only references never carry a ``source_id`` line, so they can
    never be cited: image thumbnails."""
    return (mime_type or "").startswith("image/")


def filter_mcp_tool_references(
    response_string: str,
    references: Sequence[McpToolReference],
    version: int = 1,
) -> list[McpToolReference]:
    """Keep only the MCP references the answer cites inline, mirroring the
    legacy info-blob path.

    Display-only references (image thumbnails, MCP App views) never receive a
    ``source_id`` line (see ``_build_tool_result_with_references``) so they
    cannot be cited; they are always kept so their rendering survives
    filtering.
    """
    if version == 1:
        return list(references)

    display_only = [ref for ref in references if is_display_only_mime(ref.mime_type)]
    citeable = [ref for ref in references if not is_display_only_mime(ref.mime_type)]
    cited = get_references(
        response_string=response_string,
        info_blobs=citeable,
        version=version,
        get_id_func=lambda ref: ref.id,
    )
    return cited + display_only


def _organisation_binding_projections(
    effective_config: "EffectiveConfig | None",
) -> tuple[SkillBindingProjection, ...]:
    """The personal chat policy's Skills, in run order, blocked ones flagged."""
    if effective_config is None:
        return ()
    resolution = effective_config.governance_skill_resolution
    return tuple(
        sorted(
            (
                *(
                    SkillBindingProjection(binding=binding, execution_blocked=False)
                    for binding in resolution.eligible
                ),
                *(
                    SkillBindingProjection(binding=binding, execution_blocked=True)
                    for binding in resolution.blocked
                ),
            ),
            key=lambda projection: projection.binding.position,
        )
    )


class AssistantService:
    def __init__(
        self,
        repo: AssistantRepository,
        space_repo: "SpaceRepository",
        user: UserInDB,
        service_repo: ServiceRepository,
        step_repo: StepRepository,
        completion_model_crud_service: "CompletionModelCRUDService",
        space_service: SpaceService,
        factory: AssistantFactory,
        prompt_service: PromptService,
        file_service: FileService,
        assistant_template_service: AssistantTemplateService,
        session_service: "SessionService",
        actor_manager: "ActorManager",
        integration_knowledge_repo: "IntegrationKnowledgeRepository",
        completion_service: "CompletionService",
        references_service: "ReferencesService",
        icon_repo: IconRepository,
        org_space_assistant_role_repo: OrgSpaceAssistantRoleRepo,
        help_assistant_assignment_history_repo: HelpAssistantAssignmentHistoryRepo,
        auth_service: AuthService,
        skill_service: "SkillService",
        api_key_scope_revoker: ApiKeyScopeRevoker,
        effective_config_service: "EffectiveConfigService | None" = None,
        rerank_service: "RerankService | None" = None,
        widget_authentication: WidgetAuthenticationService | None = None,
    ):
        super().__init__()
        self.repo = repo
        self.space_repo = space_repo
        self.factory = factory
        self.user = user
        self.service_repo = service_repo
        self.step_repo = step_repo
        self.completion_model_crud_service = completion_model_crud_service
        self.space_service = space_service
        self.prompt_service = prompt_service
        self.file_service = file_service
        self.assistant_template_service = assistant_template_service
        self.session_service = session_service
        self.actor_manager = actor_manager
        self.integration_knowledge_repo = integration_knowledge_repo
        self.completion_service = completion_service
        self.references_service = references_service
        self.icon_repo = icon_repo
        self.org_space_assistant_role_repo = org_space_assistant_role_repo
        self.help_assistant_assignment_history_repo = (
            help_assistant_assignment_history_repo
        )
        self.auth_service = auth_service
        self.widget_authentication = widget_authentication
        self.skill_service = skill_service
        self.api_key_scope_revoker = api_key_scope_revoker
        self.effective_config_service = effective_config_service
        self.rerank_service = rerank_service

    async def _with_builtin_provider_token(
        self, server: "MCPServer", *, assistant_id: UUID
    ) -> "MCPServer":
        """Authenticate a built-in capability provider for this completion.

        A built-in provider stores no credentials: its endpoint is Eneo's own
        loopback server, which reads the provider row named by the token. The
        token is minted per completion on a copy, so the persisted entity
        never carries it. The copy also carries the loopback server's live
        tool definitions: the persisted rows are an admin-time snapshot that
        goes stale with every deploy. External providers pass through
        untouched.
        """
        if not is_builtin_provider(server.http_auth_type):
            return server
        token = self.auth_service.create_scoped_mcp_token(
            self.user,
            assistant_id=assistant_id,
            mcp_server_id=server.id,
            derived_from=self.user.credential,
        )
        authenticated = copy.copy(server)
        authenticated.http_auth_config_schema = {"token": token}
        authenticated.tools = await with_live_builtin_tools(server)
        return authenticated

    def _allowed_capability_purposes(self) -> set[str]:
        # A widget visitor holds no permissions: the assistant's own
        # configuration decides, less what a visitor cannot run.
        if self.user.active_widget is not None:
            return set(VISITOR_CAPABILITY_PURPOSES)
        return allowed_capability_purposes(self.user.permissions)

    @staticmethod
    def _requested_capabilities(
        *,
        assistant: Assistant,
        space: "Space",
        effective_config: "EffectiveConfig | None",
    ) -> set[CapabilityPurpose]:
        """The capability purposes a turn of this assistant asks providers for.

        The assistant's own selection, limited to what its space allows; a
        governance policy that enforces tools replaces both.
        """
        if effective_config is not None and effective_config.mcp_enforced:
            return set(effective_config.enabled_capabilities)
        requested = set(assistant.enabled_capabilities)
        if not space.is_personal():
            requested &= set(space.enabled_capabilities)
        return requested

    @property
    def _catalog_audit(self) -> "AuditService | None":
        """Where a bundled server's catalog is recorded when a turn brings it up to date."""
        return getattr(getattr(self, "completion_service", None), "audit_service", None)

    async def attachment_files(self, assistant_id: UUID) -> "list[File]":
        """The files attached to the assistant itself, as its turns are given them."""
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        return list(space.get_assistant(assistant_id=assistant_id).attachments)

    async def _servers_a_turn_reaches(
        self, assistant_id: UUID
    ) -> "tuple[Assistant, list[MCPServer]]":
        """The assistant and the servers one of its turns would be given now.

        Its own servers that the space still has and that meet the space's
        security classification, and the provider serving this user for each
        capability the assistant has.
        """
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant
        )
        attached: "Sequence[MCPServer]" = (
            effective_config.available_mcp_servers
            if effective_config is not None and effective_config.mcp_enforced
            else assistant.mcp_servers
        )
        in_space = self._space_membership(space, effective_config)
        servers = general_servers_for_space(
            attached, space.security_classification, in_space=in_space
        )
        requested_capabilities = self._requested_capabilities(
            assistant=assistant, space=space, effective_config=effective_config
        )
        if requested_capabilities:
            resolution = await resolve_capability_servers(
                self.repo.session,
                self.user.tenant_id,
                attached,
                requested_capabilities=sorted(requested_capabilities),
                # No model takes part in a call made outside a turn.
                supports_tool_calling=True,
                user_group_ids=self.user.user_groups_ids,
                allowed_purposes=allowed_capability_purposes(self.user.permissions),
                space_security_classification=space.security_classification,
                in_space=in_space,
            )
            servers = [*resolution.capability_servers, *resolution.general_servers]
        return assistant, [server for server in servers if server.is_enabled]

    async def mcp_server_for_view(
        self, *, assistant_id: UUID, mcp_server_id: UUID
    ) -> "MCPServer | None":
        """The server as a turn of this assistant would reach it now, or None.

        A tool's view may call tools on its own server, and only while the
        user's turns could: the server must still be among the assistant's
        servers (or be the provider serving the user for a capability the
        assistant has), within the space's security classification, and it is
        returned with the same tool enablement a turn would see.
        """
        assistant, servers = await self._servers_a_turn_reaches(assistant_id)
        server = next(
            (server for server in servers if server.id == mcp_server_id), None
        )
        if server is None:
            return None
        server = await self._with_builtin_provider_token(
            server, assistant_id=assistant.id
        )
        return await with_live_bundled_tools(server, self._catalog_audit)

    async def capability_server(
        self, *, assistant_id: UUID, purpose: str
    ) -> "MCPServer | None":
        """The provider serving this user for a capability of the assistant, or None.

        Resolved as for a turn, so it is the provider the assistant's own
        calls would reach: none when the assistant lacks the capability, the
        user may not use it, or no provider is active.
        """
        assistant, servers = await self._servers_a_turn_reaches(assistant_id)
        server = next((server for server in servers if server.purpose == purpose), None)
        if server is None:
            return None
        server = await self._with_builtin_provider_token(
            server, assistant_id=assistant.id
        )
        return await with_live_bundled_tools(server, self._catalog_audit)

    async def _save_generated_image(self, image: "GeneratedFile") -> "File | None":
        """Persist a tool-produced image or document as a generated file.

        Returns None for a document the file store refuses (wrong format,
        active content, too large): the answer continues without it.
        """
        if self.user.active_widget is not None:
            # A widget visitor owns no files: the file is dropped (the model
            # only ever saw its placeholder).
            logger.info(
                "Dropped a tool-generated image for a widget visitor",
                extra={
                    "widget_id": str(self.user.active_widget.widget_id),
                    "mcp_tool_name": image.mcp_tool_name,
                },
            )
            return None
        if image.filename is not None:
            # A document or spreadsheet the proxy admitted from a provider of
            # that purpose; the file store checks its format before keeping it.
            try:
                return await self.file_service.save_generated_document(
                    image.data, name=image.filename, mimetype=image.mime_type
                )
            except (GeneratedDocumentRejected, FileTooLargeException) as exc:
                logger.warning(
                    "Rejected a generated document from %s: %s",
                    image.mcp_tool_name,
                    exc,
                )
                return None
        extension = _extension_for_mime(image.mime_type)
        return await self.file_service.save_image_from_bytes(
            image.data,
            name=f"generated_image.{extension}",
            mimetype=image.mime_type,
        )

    def validate_space_assistant(
        self,
        space: "Space",
        assistant: Assistant,
        completion_model_changing: bool = True,
        knowledge_changing: bool = True,
    ):
        # validate completion model only if it was actually updated
        if completion_model_changing and assistant.completion_model is not None:
            if not space.is_completion_model_in_space(assistant.completion_model.id):
                raise BadRequestException("Completion model is not in space.")

        # validate groups and websites only if knowledge is changing
        if knowledge_changing:
            for group in assistant.collections:
                if not space.is_group_in_space(group.id):
                    raise BadRequestException("Group is not in space.")

            for website in assistant.websites:
                if not space.is_website_in_space(website.id):
                    raise BadRequestException("Website is not in space.")

        for integration_knowledge in assistant.integration_knowledge_list:
            if not space.is_integration_knowledge_in_space(
                integration_knowledge_id=integration_knowledge.id
            ):
                raise BadRequestException("Invalid integration knowledge")

    @staticmethod
    def _space_membership(
        space: "Space", effective_config: "EffectiveConfig | None"
    ) -> Callable[[UUID], bool]:
        """Which servers the space lets an assistant call, as at save.

        The policy grants its servers to the personal assistant directly;
        for every other assistant the space's own list decides.
        """
        if effective_config is not None and effective_config.mcp_enforced:
            return lambda _server_id: True
        return space.is_mcp_server_in_space

    async def _resolve_effective_config(
        self, *, space: "Space", assistant: Assistant
    ) -> "EffectiveConfig | None":
        if (
            self.effective_config_service is None
            or not assistant.is_default
            or not space.is_personal()
        ):
            return None
        return await self.effective_config_service.resolve_for(
            assistant, space_is_personal=space.is_personal()
        )

    @staticmethod
    def _governed_base_instructions(
        assistant: Assistant, effective_config: "EffectiveConfig | None"
    ) -> str:
        if (
            effective_config is not None
            and effective_config.prompt_enforced
            and effective_config.enforced_prompt_text
        ):
            return effective_config.enforced_prompt_text
        return assistant.get_prompt_text()

    async def _direct_skill_resolution(
        self, assistant: Assistant
    ) -> SkillRuntimeResolution:
        assistant_id = cast(UUID | None, assistant.id)
        if assistant_id is None:
            return SkillRuntimeResolution(eligible=(), blocked=())
        return await self.skill_service.resolve_assistant_bindings_for_runtime(
            assistant_id=assistant_id
        )

    async def _create_skill_turn_plan(
        self,
        *,
        assistant: Assistant,
        effective_config: "EffectiveConfig | None",
        space_is_personal: bool,
        base_instructions_override: str | None = None,
        model: "CompletionModel | None" = None,
        prompt_files: Sequence[File] | None = None,
    ) -> SkillTurnPlan:
        """The turn's Skill plan; the personal chat adds its own layer.

        The personal chat runs the organisation layer (the personal chat
        policy) and then the person's own Skills, when the layer assessment
        admits them. Without a model nothing can be measured, and no turn can
        run, so the plan then covers the organisation layer alone.
        """
        base_instructions = (
            base_instructions_override
            if base_instructions_override is not None
            else self._governed_base_instructions(
                assistant,
                effective_config,
            )
        )
        if not (space_is_personal and assistant.is_default):
            return await self.skill_service.create_turn_plan(
                base_instructions=base_instructions,
                resolution=await self._direct_skill_resolution(assistant),
            )
        organisation = (
            effective_config.governance_skill_resolution
            if effective_config is not None
            else SkillRuntimeResolution(eligible=(), blocked=())
        )
        personal = await self._direct_skill_resolution(assistant)
        # Fail closed if anything stored other than the person's own
        # personal-space Skills; only those may form the own layer.
        if any(
            binding.source is SkillBindingSource.ORGANIZATION
            or binding.skill_space_id != assistant.space_id
            for binding in (*personal.eligible, *personal.blocked)
        ):
            raise BadRequestException(
                "Personal default Assistant has invalid direct Skill bindings"
            )
        if model is None:
            return await self.skill_service.create_turn_plan(
                base_instructions=base_instructions,
                resolution=organisation,
            )
        if prompt_files is None:
            # Only the own layer's assessment reads attachments, so a turn
            # without own Skills skips loading them.
            prompt_files = (
                await self._persistent_prompt_files(assistant, model)
                if personal.eligible or personal.blocked
                else ()
            )
        return await self.skill_service.create_personal_chat_turn_plan(
            base_instructions=base_instructions,
            organisation=organisation,
            personal=personal,
            model_route=model.get_model_route(),
            max_input_tokens=model.max_input_tokens,
            supports_tool_calling=model.supports_tool_calling,
            prompt_files=prompt_files,
        )

    async def _personal_layer_decision(
        self, *, space: "Space", assistant: Assistant
    ) -> PersonalSkillLayerDecision | None:
        """The personal chat's own-Skill decision for its stored state."""
        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant
        )
        model = self._context_model(assistant, effective_config=effective_config)
        if model is None:
            return None
        plan = await self._create_skill_turn_plan(
            assistant=assistant,
            effective_config=effective_config,
            space_is_personal=True,
            model=model,
        )
        return plan.personal_layer

    async def _persistent_prompt_files(
        self, assistant: Assistant, model: "CompletionModel"
    ) -> list[File]:
        """Persistent attachments exactly as a request inlines them for ``model``.

        Attachments marked "open with tool" are sent as signed URLs and cost
        nothing; the same predicate decides what ask() inlines.
        """
        url_only_attachments = assistant.url_only_attachment_ids(model)
        return inlined_attachments(
            await self._completion_prompt_files_for_model(
                persistent_attachments=assistant.attachments,
                completion_model=model,
                url_only_ids=url_only_attachments,
            ),
            url_only_attachments,
        )

    async def _ensure_governance_policy_allows_update(
        self,
        *,
        space: "Space",
        assistant: Assistant,
        completion_model_id: UUID | None,
        mcp_server_ids: list[UUID] | None,
        prompt_changing: bool = False,
        effective_config: "EffectiveConfig | None | NotProvided" = NOT_PROVIDED,
    ) -> None:
        # Nothing to validate → skip resolving the policy (and its DB round-trip).
        if (
            completion_model_id is None
            and mcp_server_ids is None
            and not prompt_changing
        ):
            return

        # _resolve_effective_config owns the is_default / personal-space / no-service
        # short-circuits and returns None when the policy does not apply. Callers
        # that already resolved it pass it in to avoid a second round-trip.
        if isinstance(effective_config, NotProvided):
            effective_config = await self._resolve_effective_config(
                space=space, assistant=assistant
            )
        if effective_config is None:
            return

        if prompt_changing and effective_config.prompt_enforced:
            raise BadRequestException(
                "Prompt is locked by personal assistant governance policy",
            )

        if completion_model_id is not None and effective_config.models_enforced:
            current_model_id = (
                assistant.completion_model.id
                if assistant.completion_model is not None
                else None
            )
            if completion_model_id != current_model_id:
                allowed_ids = {m.id for m in effective_config.available_models}
                if completion_model_id not in allowed_ids:
                    raise BadRequestException(
                        "Model not allowed by personal assistant governance policy",
                    )

        if mcp_server_ids is not None and effective_config.mcp_enforced:
            allowed_ids = {s.id for s in effective_config.available_mcp_servers}
            # Grandfather servers already attached: only newly-added servers
            # must satisfy the policy, mirroring the completion-model rule
            # above. This lets an admin tighten the whitelist without blocking
            # re-saves of assistants that still reference a now-disallowed
            # server.
            current_ids = {s.id for s in assistant.mcp_servers}
            disallowed = (set(mcp_server_ids) - current_ids) - allowed_ids
            if disallowed:
                raise BadRequestException(
                    "MCP servers not allowed by personal assistant governance policy",
                )

    async def _ensure_governance_policy_allows_mcp_server(
        self, *, space: "Space", assistant: Assistant, mcp_server_id: UUID
    ) -> None:
        await self._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=None,
            mcp_server_ids=[mcp_server_id],
        )

    async def create_assistant(
        self,
        name: str,
        space_id: UUID,
        template_data: Optional["TemplateCreate"] = None,
        hidden: bool = False,
        origin: AssistantOrigin = AssistantOrigin.USER,
        managing_flow_id: UUID | None = None,
        enabled_capabilities: list[CapabilityPurpose] | None = None,
    ) -> tuple[Assistant, list[ResourcePermission]]:
        space = await self.space_service.get_space(space_id)
        actor = self.actor_manager.get_space_actor_from_space(space)

        if not actor.can_create_assistants():
            raise UnauthorizedException(
                "User does not have permission to create assistants in this space"
            )

        completion_model = await self.get_completion_model(space=space)
        assert space.id is not None

        if enabled_capabilities:
            from eneo.mcp_servers.application.capability_resolver import (
                validate_capability_additions,
            )

            if set(enabled_capabilities) - set(space.enabled_capabilities):
                raise BadRequestException("Capability is not enabled in this space")
            await validate_capability_additions(
                self.repo.session,
                self.user.tenant_id,
                enabled_capabilities,
                [],
                space.security_classification,
            )

        if not template_data:
            assistant = self.factory.create_assistant(
                name=name,
                user=self.user,
                space_id=space.id,
                completion_model=completion_model,
                hidden=hidden,
                origin=origin,
                managing_flow_id=managing_flow_id,
            )

            assistant.enabled_capabilities = sorted(set(enabled_capabilities or []))
            await self._add_assistant_to_space(space, assistant)
            # A flow-managed assistant is hidden, and a space load builds a
            # hidden assistant only when it names it.
            refreshed_space = await self.space_repo.one(
                id=space.id, hidden_assistant_ids={assistant.id}
            )
            assistant = refreshed_space.get_assistant(assistant.id)

        else:
            assistant = await self._create_from_template(
                space=space,
                template_data=template_data,
                completion_model=completion_model,
                name=name,
                enabled_capabilities=enabled_capabilities,
            )

        # TODO: Review how we get the permissions to the presentation layer
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions  # type: ignore[return-value]

    async def copy_flow_managed_assistant(
        self, *, assistant_id: UUID
    ) -> tuple[Assistant, list[ResourcePermission]]:
        """A new assistant of the same flow with the settings ``assistant_id``
        has now: prompt, model and its settings, knowledge, attachments and
        their modes, retention and logging. A copy changes no setting, so it
        takes none of their own permissions, only the right to create
        assistants in the space."""

        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        source = space.get_assistant(assistant_id=assistant_id)
        if source.origin != AssistantOrigin.FLOW_MANAGED:
            raise NotFoundException("Assistant is not flow-managed.")
        actor = self.actor_manager.get_space_actor_from_space(space)
        if not actor.can_create_assistants():
            raise UnauthorizedException(
                "User does not have permission to create assistants in this space"
            )
        assert space.id is not None
        prompt = None
        if source.prompt is not None:
            prompt = await self.prompt_service.create_prompt(
                source.prompt.text,
                source.prompt.description,
                owner_user_id=(
                    source.user.id if source.user is not None else self.user.id
                ),
            )
        copy = self.factory.create_assistant(
            name=source.name,
            user=self.user,
            space_id=space.id,
            prompt=prompt,
            completion_model=source.completion_model,
            completion_model_kwargs=source.completion_model_kwargs,
            logging_enabled=source.logging_enabled,
            attachments=list(source.attachments),
            attachment_inline_text=dict(source.attachment_inline_text),
            collections=list(source.collections),
            integration_knowledge_list=list(source.integration_knowledge_list),
            insight_enabled=source.insight_enabled,
            data_retention_days=source.data_retention_days,
            metadata_json=source.metadata_json,
            description=source.description,
            hidden=True,
            origin=AssistantOrigin.FLOW_MANAGED,
            managing_flow_id=source.managing_flow_id,
        )
        copy.websites = list(source.websites)
        copy.inline_file_text = source.inline_file_text
        copy.knowledge_mode = source.knowledge_mode
        copy.rerank_model_id = source.rerank_model_id
        copy.icon_id = source.icon_id
        copy.enabled_capabilities = list(source.enabled_capabilities)
        await self._add_assistant_to_space(space, copy)
        refreshed_space = await self.space_repo.one(
            id=space.id, hidden_assistant_ids={copy.id}
        )
        copy = refreshed_space.get_assistant(copy.id)
        return copy, actor.get_assistant_permissions(assistant=copy)

    async def _add_assistant_to_space(
        self, space: "Space", assistant: Assistant
    ) -> None:
        assert space.id is not None
        model = assistant.completion_model
        enable_model = model is not None and not space.is_completion_model_in_space(
            model.id
        )
        space.add_assistant(assistant)
        if enable_model and model is not None:
            await self.space_repo.enable_completion_model(space.id, model.id)
        await self.repo.add(assistant)

    async def _create_from_template(
        self,
        space: "Space",
        template_data: "TemplateCreate",
        completion_model: Optional["CompletionModel"],
        name: str | None = None,
        enabled_capabilities: list[CapabilityPurpose] | None = None,
    ):
        template = (
            await self.assistant_template_service.get_consumable_assistant_template(
                assistant_template_id=template_data.id
            )
        )

        if (
            template.completion_model
            and template.completion_model.id
            and space.is_completion_model_available(template.completion_model.id)
        ):
            completion_model = space.get_completion_model(template.completion_model.id)

        # Validate incoming data
        template.validate_assistant_wizard_data(template_data=template_data)
        assert space.id is not None

        attachments = await self.file_service.get_files_by_ids(
            file_ids=template_data.get_ids_by_type(wizard_type=WizardType.attachments)
        )
        # __init__ sets attachments directly, bypassing the setter, so enforce
        # the same persisted attachment contract explicitly on the template path.
        Assistant.validate_attachments(attachments)
        collections = [
            space.get_collection(collection_id=group_id)
            for group_id in template_data.get_ids_by_type(wizard_type=WizardType.groups)
        ]

        prompt = None
        if template.prompt_text:
            prompt = await self.prompt_service.create_prompt(text=template.prompt_text)

        template_kwargs: dict[str, object] = cast(
            dict[str, object], getattr(template, "completion_model_kwargs", {})
        )

        assistant = self.factory.create_assistant(
            name=name or template.name,
            user=self.user,
            space_id=space.id,
            prompt=prompt,
            completion_model=completion_model,
            completion_model_kwargs=ModelKwargs.model_validate(template_kwargs),
            attachments=attachments,
            collections=collections,
            template=template,
            description=template.description,
        )

        assistant.enabled_capabilities = sorted(set(enabled_capabilities or []))

        # Validate before persisting: the factory-built assistant already carries
        # the final model + attachments, so a set that doesn't fit is rejected
        # without leaving an invalid row behind.
        await self._validate_attachments_fit(assistant, space=space)

        await self._add_assistant_to_space(space, assistant)
        refreshed_space = await self.space_service.get_space(space.id)
        assistant = refreshed_space.get_assistant(assistant.id)

        return assistant

    async def _completion_prompt_files_for_model(
        self,
        persistent_attachments: list[File],
        completion_model: Optional["CompletionModel"],
        url_only_ids: Collection[UUID] = (),
    ) -> list[File]:
        """Persistent attachments as the completion layer receives them.

        Vision models also get the rendered page images, except for URL-only
        attachments: those reach the model as a signed URL, so their pages
        must not ride along or they alone defeat the mode. The URL-only TEXT
        files themselves stay in the list; the send path needs them to mint
        their references.
        """
        if (
            completion_model is None
            or not completion_model.vision
            or not persistent_attachments
        ):
            return persistent_attachments

        expanded = await self.file_service.with_derived_images(persistent_attachments)
        if not url_only_ids:
            return expanded
        return [file for file in expanded if file.parent_file_id not in url_only_ids]

    async def _validate_skill_activation_fit(
        self,
        *,
        validation_plan: SkillTurnPlan,
        candidate_skill_ids: frozenset[UUID],
        model: "CompletionModel",
        completion_prompt_files: list[File],
        effective_mcp_servers: list["MCPServer"],
        preflight_adapter: "CompletionModelAdapter | None" = None,
        allow_always_only_fallback: bool = False,
    ) -> None:
        """Validate one model-specific Skill plan using the runtime calculator."""
        runtime = validation_plan.to_activation_runtime(
            selected_model_route=model.get_model_route(),
            max_input_tokens=model.max_input_tokens,
            supports_tool_calling=model.supports_tool_calling,
        )
        snapshot = runtime.snapshot()
        # This exception is intentionally surface-scoped. Ordinary Assistant
        # authors choose the model themselves and still fail closed.
        uses_safe_fallback = bool(
            candidate_skill_ids
            and snapshot.effective_mode is not SkillTurnEffectiveMode.SELECTIVE
            and allow_always_only_fallback
            and snapshot.fallback_reason in _PERSONAL_CHAT_SAFE_FALLBACK_REASONS
        )
        if candidate_skill_ids and (
            snapshot.effective_mode is not SkillTurnEffectiveMode.SELECTIVE
            and not uses_safe_fallback
        ):
            message = (
                _ON_DEMAND_REJECTION_MESSAGES.get(
                    snapshot.fallback_reason,
                    _ON_DEMAND_REJECTION_DEFAULT,
                )
                if snapshot.fallback_reason is not None
                else _ON_DEMAND_REJECTION_DEFAULT
            )
            raise SkillActivationUnavailableException(message)

        validated_candidate_skill_ids: frozenset[UUID] = (
            frozenset() if uses_safe_fallback else candidate_skill_ids
        )
        assessments = runtime.assess_on_demand_candidates(validated_candidate_skill_ids)
        rejected_assessment = next(
            (
                assessment
                for assessment in assessments
                if assessment.rejection_reason is not None
            ),
            None,
        )
        if rejected_assessment is not None:
            rejection_reason = rejected_assessment.rejection_reason
            assert rejection_reason is not None
            raise BadRequestException(
                f'on-demand Skill "{rejected_assessment.display_name}" '
                + _ON_DEMAND_CANDIDATE_REJECTION_MESSAGES.get(
                    rejection_reason,
                    _ON_DEMAND_REJECTION_DEFAULT,
                )
            )

        assert_prompt_and_files_fit_context(
            max_input_tokens=model.max_input_tokens,
            model_name=model.get_model_route(),
            prompt_text=runtime.prompt,
            files=completion_prompt_files,
        )

        if not validated_candidate_skill_ids and not effective_mcp_servers:
            return

        provider_input = (
            await self.completion_service.prepare_skill_activation_preflight(
                model=cast("AICompletionModel", model),
                prompt=runtime.prompt,
                prompt_files=completion_prompt_files,
                mcp_servers=effective_mcp_servers,
                skill_runtime=runtime,
                adapter=preflight_adapter,
            )
        )
        provider_input_token_limit = attachment_token_ceiling(model.max_input_tokens)
        baseline_measurement = measure_provider_input_reserve(
            provider_input.messages,
            provider_input.tools,
            model.get_model_route(),
        )
        if baseline_measurement.tokens > provider_input_token_limit:
            raise BadRequestException(
                "The Assistant prompt, files, and tools exceed the completion "
                "model context window"
            )
        provider_assessments = runtime.assess_provider_payload_candidates(
            validated_candidate_skill_ids,
            messages=provider_input.messages,
            provider_tools=provider_input.tools,
            provider_input_token_limit=provider_input_token_limit,
        )
        rejected_provider_assessment = next(
            (
                assessment
                for assessment in provider_assessments
                if assessment.rejection_reason is not None
            ),
            None,
        )
        if rejected_provider_assessment is not None:
            rejection_reason = rejected_provider_assessment.rejection_reason
            assert rejection_reason is not None
            message = _ON_DEMAND_CANDIDATE_REJECTION_MESSAGES.get(
                rejection_reason,
                _ON_DEMAND_REJECTION_DEFAULT,
            )
            raise BadRequestException(
                f'on-demand Skill "{rejected_provider_assessment.display_name}" '
                f"{message}"
            )

    async def _validate_attachments_fit(
        self,
        assistant: Assistant,
        *,
        space: "Space",
        effective_config: "EffectiveConfig | None | NotProvided" = NOT_PROVIDED,
        on_demand_skill_ids_requiring_validation: frozenset[UUID] = frozenset(),
        validate_all_on_demand_candidates: bool = False,
        mcp_servers_override: list["MCPServer"] | None = None,
        personal_layer_save: PersonalSkillLayerSave | None = None,
    ) -> None:
        """Reject saving when the system prompt + persistent attachments don't
        fit the model's context window with room left to ask a question.

        Validates the model, prompt and file set that ask() will ACTUALLY send,
        so the save can't admit a configuration the request would then reject:
        - Governance: for a governed personal-default assistant, the
          governance-effective model and enforced prompt — not the assistant's
          own — mirroring the resolution in ask().
        - Vision: the persistent attachments expanded with their
          document-derived images.

        Attachments are sent whole (never truncated), so a set that doesn't fit
        can't run — a clear rejection beats silently sending part of a document.
        On-demand candidates are staged one at a time against the provider-visible
        baseline, including the activation transcript and configured MCP schemas.
        Combinations and live per-user MCP narrowing remain turn-time decisions.
        Skipped only when no model is resolved."""
        await self._acquire_personal_default_fit_lock(shared=True)
        # Mirror ask()'s governance resolution so the fit check uses the model
        # and prompt the request will really send, not the assistant's own.
        if isinstance(effective_config, NotProvided):
            effective_config = await self._resolve_effective_config(
                space=space, assistant=assistant
            )
        model = self._context_model(assistant, effective_config=effective_config)
        completion_prompt_files = (
            await self._persistent_prompt_files(assistant, model)
            if model is not None
            else []
        )
        skill_plan = await self._create_skill_turn_plan(
            assistant=assistant,
            effective_config=effective_config,
            space_is_personal=space.is_personal(),
            model=model,
            prompt_files=completion_prompt_files,
        )
        if personal_layer_save is not None:
            assert_personal_skill_layer_save(
                personal_layer_save, skill_plan.personal_layer
            )
        validation_plan = (
            skill_plan.for_full_save_validation()
            if validate_all_on_demand_candidates
            else skill_plan
        )
        candidate_ids = set(on_demand_skill_ids_requiring_validation)
        if validate_all_on_demand_candidates:
            candidate_ids.update(
                binding.binding.skill_id
                for binding in validation_plan.available
                if binding.binding.activation_mode is SkillActivationMode.ON_DEMAND
            )
        candidate_skill_ids = frozenset(candidate_ids)
        if model is None:
            # Without a model the personal layer cannot be assessed, so only
            # removing own Skills (recovery) may proceed.
            if (
                personal_layer_save is not None
                and personal_layer_save.bindings_changed
                and not personal_layer_save.removal_only
            ):
                raise BadRequestException(
                    "Choose a completion model before choosing your own Skills"
                )
            if candidate_skill_ids:
                raise BadRequestException(
                    "Choose a completion model before enabling on-demand Skills"
                )
            return

        if effective_config is not None and effective_config.mcp_enforced:
            effective_mcp_servers = effective_config.available_mcp_servers
        elif mcp_servers_override is not None:
            effective_mcp_servers = mcp_servers_override
        else:
            effective_mcp_servers = assistant.mcp_servers
        if assistant.has_knowledge():
            effective_mcp_servers = []
        requested_capabilities = self._requested_capabilities(
            assistant=assistant, space=space, effective_config=effective_config
        )
        if requested_capabilities:
            resolution = await resolve_capability_servers(
                self.repo.session,
                self.user.tenant_id,
                effective_mcp_servers,
                requested_capabilities=sorted(requested_capabilities),
                supports_tool_calling=model.supports_tool_calling,
                user_group_ids=self.user.user_groups_ids,
                allowed_purposes=self._allowed_capability_purposes(),
                space_security_classification=space.security_classification,
                in_space=self._space_membership(space, effective_config),
            )
            effective_mcp_servers = [
                *resolution.general_servers,
                *resolution.capability_servers,
            ]
        await self._validate_skill_activation_fit(
            validation_plan=validation_plan,
            candidate_skill_ids=candidate_skill_ids,
            model=model,
            completion_prompt_files=completion_prompt_files,
            effective_mcp_servers=effective_mcp_servers,
            allow_always_only_fallback=(assistant.is_default and space.is_personal()),
        )

    async def assert_assistant_fits_candidate_pin(
        self,
        *,
        assistant: Assistant,
        space_is_personal: bool,
        candidate: PersonalChatPinOverride,
        candidate_binding: ResolvedSkillBinding,
        resolution: SkillRuntimeResolution,
        runtime_policy: SkillRuntimePolicy,
        preflight_adapters: dict[UUID, "CompletionModelAdapter"],
        completion_prompt_files: Sequence[File],
    ) -> AssistantPinAdvanceIncompatibleReason | None:
        """Return the stable fleet reason when the candidate cannot be activated."""
        assert not (space_is_personal and assistant.is_default)
        assert candidate_binding.skill_id == candidate.skill_id
        assert candidate_binding.skill_revision_id == candidate.to_revision_id

        current_binding = next(
            (
                binding
                for binding in (*resolution.eligible, *resolution.blocked)
                if binding.skill_id == candidate.skill_id
                and binding.skill_revision_id == candidate.from_revision_id
            ),
            None,
        )
        assert current_binding is not None
        resolved_candidate = replace(
            candidate_binding,
            position=current_binding.position,
            activation_mode=current_binding.activation_mode,
        )
        candidate_resolution = SkillRuntimeResolution(
            eligible=tuple(
                resolved_candidate if binding is current_binding else binding
                for binding in resolution.eligible
            ),
            blocked=tuple(
                resolved_candidate if binding is current_binding else binding
                for binding in resolution.blocked
            ),
        )
        try:
            validate_skill_binding_group(
                (*candidate_resolution.eligible, *candidate_resolution.blocked),
                max_attached_skills=runtime_policy.max_attached_skills,
            )
        except SkillAttachmentLimitError:
            return AssistantPinAdvanceIncompatibleReason.ATTACHMENT_LIMIT
        except SkillBindingRevisionConflictError:
            return AssistantPinAdvanceIncompatibleReason.CONFLICTING_REVISIONS
        validation_plan = SkillTurnPlan.create(
            base_instructions=assistant.get_prompt_text(),
            resolution=candidate_resolution,
            policy=runtime_policy,
        ).for_full_save_validation()
        candidate_skill_ids = frozenset(
            binding.binding.skill_id
            for binding in validation_plan.available
            if binding.binding.activation_mode is SkillActivationMode.ON_DEMAND
        )
        model = assistant.completion_model
        if model is None:
            if candidate_skill_ids:
                return AssistantPinAdvanceIncompatibleReason.ACTIVATION_UNAVAILABLE
            return None
        effective_mcp_servers = (
            [] if assistant.has_knowledge() else assistant.mcp_servers
        )
        try:
            await self._validate_skill_activation_fit(
                validation_plan=validation_plan,
                candidate_skill_ids=candidate_skill_ids,
                model=model,
                completion_prompt_files=inlined_attachments(
                    completion_prompt_files, assistant.url_only_attachment_ids(model)
                ),
                effective_mcp_servers=effective_mcp_servers,
                preflight_adapter=(
                    preflight_adapters[model.id]
                    if candidate_skill_ids or effective_mcp_servers
                    else None
                ),
            )
        except SkillActivationUnavailableException:
            return AssistantPinAdvanceIncompatibleReason.ACTIVATION_UNAVAILABLE
        except BadRequestException:
            return AssistantPinAdvanceIncompatibleReason.CONTEXT_WINDOW
        return None

    @staticmethod
    def _context_model(
        assistant: Assistant,
        *,
        effective_config: "EffectiveConfig | None",
        current_model: "CompletionModel | None | NotProvided" = NOT_PROVIDED,
    ) -> "CompletionModel | None":
        model = (
            assistant.completion_model
            if isinstance(current_model, NotProvided)
            else current_model
        )
        if effective_config is None or not effective_config.models_enforced:
            return model
        resolved_model = select_effective_completion_model(
            current_model=model, effective_config=effective_config
        )
        if resolved_model is None:
            raise BadRequestException(
                "Personal assistant governance policy has no allowed models — "
                "contact admin"
            )
        return resolved_model

    async def _acquire_personal_default_fit_lock(self, *, shared: bool) -> None:
        """Take the tenant fit token in the protocol's lock order.

        Every token request in this service goes through here, so none can
        forget that the runtime-policy row must exist before the token is
        requested (see ``SkillService.ensure_runtime_policy``).
        """
        await self.skill_service.ensure_runtime_policy()
        await acquire_personal_default_fit_lock(
            session=self.repo.session,
            tenant_id=self.user.tenant_id,
            shared=shared,
        )

    async def confirm_personal_default_governance_fit(self) -> None:
        """Validate a staged personal chat policy save against every personal chat.

        The caller already holds the policy row. The fleet walk first runs
        without the fit token, so Assistant saves are not blocked while it runs.
        The exclusive token then drains in-flight Assistant saves and makes new
        ones wait until this transaction commits, so they validate against the
        new policy. The walk repeats, now under the token, only when a personal
        chat or the runtime policy changed meanwhile. Lock order: policy row,
        fit token, then other rows (the same order as pin confirmation).
        """
        snapshot = await self.skill_service.personal_defaults_fit_snapshot(
            lock_runtime_policy=False
        )
        await self.assert_personal_default_governance_context_fit()
        await self._acquire_personal_default_fit_lock(shared=False)
        confirmed = await self.skill_service.personal_defaults_fit_snapshot(
            lock_runtime_policy=True
        )
        if confirmed != snapshot:
            await self.assert_personal_default_governance_context_fit()

    async def assert_personal_default_governance_context_fit(
        self,
        *,
        personal_chat_pin_override: PersonalChatPinOverride | None = None,
    ) -> None:
        """Reject a candidate governance baseline that existing chats cannot run.

        Policy and Skill writes are staged in the request transaction before
        this method runs, so the effective-config read sees the candidate state.
        The policy catalogs are identical for every personal default Assistant;
        resolve them once, then select the actual runtime model per Assistant.
        The scan is intentionally linear because prompts and attachments differ,
        and runs only for admin changes that alter the persistent baseline.
        Disabling governance may still fail closed if the stored baseline that
        becomes effective is itself too large for its model.
        """
        if self.effective_config_service is None:
            raise RuntimeError(
                "EffectiveConfigService is required for governance context preflight"
            )
        effective_config = (
            await self.effective_config_service.resolve_personal_default()
            if personal_chat_pin_override is None
            else await self.effective_config_service.resolve_personal_default(
                personal_chat_pin_override=personal_chat_pin_override
            )
        )
        policy_plan = await self.skill_service.create_turn_plan(
            base_instructions=effective_config.enforced_prompt_text or "",
            resolution=effective_config.governance_skill_resolution,
        )
        if personal_chat_pin_override is not None:
            resolution = effective_config.governance_skill_resolution
            validate_skill_binding_group(
                (*resolution.eligible, *resolution.blocked),
                max_attached_skills=policy_plan.policy.max_attached_skills,
            )
        policy_validation_plan = policy_plan.for_full_save_validation()
        candidate_skill_ids = frozenset(
            frozen.binding.skill_id
            for frozen in policy_validation_plan.available
            if frozen.binding.activation_mode is SkillActivationMode.ON_DEMAND
        )
        requires_allowlist_adapters = bool(
            candidate_skill_ids
            or (
                effective_config.mcp_enforced and effective_config.available_mcp_servers
            )
        )
        preflight_adapters: dict[UUID, CompletionModelAdapter] = {}
        if requires_allowlist_adapters:
            preflight_adapters = (
                await self.completion_service.load_skill_activation_preflight_adapters(
                    [
                        cast("AICompletionModel", model)
                        for model in effective_config.available_models
                    ]
                )
            ).adapters
        if candidate_skill_ids:
            for model in effective_config.available_models:
                await self._validate_skill_activation_fit(
                    validation_plan=policy_validation_plan,
                    candidate_skill_ids=candidate_skill_ids,
                    model=model,
                    completion_prompt_files=[],
                    effective_mcp_servers=(
                        effective_config.available_mcp_servers
                        if effective_config.mcp_enforced
                        else []
                    ),
                    preflight_adapter=preflight_adapters[model.id],
                    allow_always_only_fallback=True,
                )

        # Walk the tenant's personal defaults one bounded page at a time — a
        # fleet-sized tenant must never be resident all at once. The MCP
        # projection is scoped to each page for the same reason.
        page_cursor: tuple[datetime, UUID] | None = None
        while True:
            page = await self.repo.get_personal_defaults_page(
                tenant_id=self.user.tenant_id,
                limit=_PERSONAL_DEFAULT_VALIDATION_PAGE_SIZE,
                after=page_cursor,
            )
            await self._validate_personal_default_page(
                validation_inputs=page.items,
                effective_config=effective_config,
                policy_plan=policy_plan,
                candidate_skill_ids=candidate_skill_ids,
                preflight_adapters=preflight_adapters,
            )
            if page.next_after is None:
                break
            page_cursor = page.next_after

    async def _validate_personal_default_page(
        self,
        *,
        validation_inputs: list[PersonalDefaultValidationInput],
        effective_config: "EffectiveConfig",
        policy_plan: SkillTurnPlan,
        candidate_skill_ids: frozenset[UUID],
        preflight_adapters: dict[UUID, "CompletionModelAdapter"],
    ) -> None:
        """Validate one page of personal defaults against the governed plan."""
        models_by_assistant_id: dict[UUID, CompletionModel] = {}
        for validation_input in validation_inputs:
            assistant = validation_input.assistant
            assert assistant.id is not None
            model = self._context_model(assistant, effective_config=effective_config)
            if model is None:
                continue
            models_by_assistant_id[assistant.id] = model

        projected_mcp_servers: dict[UUID, list[MCPServer]] = {}
        if not effective_config.mcp_enforced:
            mcp_projections = [
                AssistantMCPServerProjection(
                    space_id=validation_input.assistant.space_id,
                    assistant_id=validation_input.assistant.id,
                    mcp_servers=validation_input.configured_mcp_servers,
                )
                for validation_input in validation_inputs
                if validation_input.configured_mcp_servers
                and not validation_input.has_knowledge
            ]
            if mcp_projections:
                projected_mcp_servers = (
                    await self.space_repo.project_assistants_mcp_servers(
                        mcp_projections
                    )
                )

        effective_mcp_servers_by_assistant_id: dict[UUID, list[MCPServer]] = {}
        for validation_input in validation_inputs:
            assistant = validation_input.assistant
            assert assistant.id is not None
            effective_mcp_servers: list[MCPServer] = []
            if not validation_input.has_knowledge:
                if effective_config.mcp_enforced:
                    effective_mcp_servers = effective_config.available_mcp_servers
                elif validation_input.configured_mcp_servers:
                    effective_mcp_servers = projected_mcp_servers.get(assistant.id, [])
            effective_mcp_servers_by_assistant_id[assistant.id] = effective_mcp_servers

        completion_file_projections_by_assistant_id = (
            await self.repo.project_completion_file_metadata_for_validation(
                assistants=[item.assistant for item in validation_inputs],
                models_by_assistant_id=models_by_assistant_id,
                tenant_id=self.user.tenant_id,
            )
        )

        requires_adapter_by_assistant_id: dict[UUID, bool] = {}
        missing_models: dict[UUID, CompletionModel] = {}
        for assistant_id, model in models_by_assistant_id.items():
            requires_adapter = bool(
                candidate_skill_ids
                or effective_mcp_servers_by_assistant_id[assistant_id]
            )
            requires_adapter_by_assistant_id[assistant_id] = requires_adapter
            if requires_adapter and model.id not in preflight_adapters:
                missing_models[model.id] = model
        if missing_models:
            adapter_load = (
                await self.completion_service.load_skill_activation_preflight_adapters(
                    [
                        cast("AICompletionModel", model)
                        for model in missing_models.values()
                    ]
                )
            )
            preflight_adapters.update(adapter_load.adapters)

        for validation_input in validation_inputs:
            assistant = validation_input.assistant
            # Reuse the policy loaded above; the service wrapper would fetch it again.
            assistant_plan = SkillTurnPlan.create(
                base_instructions=self._governed_base_instructions(
                    assistant, effective_config
                ),
                resolution=effective_config.governance_skill_resolution,
                policy=policy_plan.policy,
            )
            assert assistant.id is not None
            model = models_by_assistant_id.get(assistant.id)
            if model is None:
                continue
            completion_prompt_files = inlined_attachments(
                await self.repo.hydrate_completion_files_for_validation(
                    assistant=assistant,
                    derived_image_metadata=completion_file_projections_by_assistant_id[
                        assistant.id
                    ].derived_image_metadata,
                ),
                assistant.url_only_attachment_ids(model),
            )
            effective_mcp_servers = effective_mcp_servers_by_assistant_id[assistant.id]
            preflight_adapter = (
                preflight_adapters[model.id]
                if requires_adapter_by_assistant_id[assistant.id]
                else None
            )
            await self._validate_skill_activation_fit(
                validation_plan=assistant_plan.for_full_save_validation(),
                candidate_skill_ids=candidate_skill_ids,
                model=model,
                completion_prompt_files=completion_prompt_files,
                effective_mcp_servers=effective_mcp_servers,
                preflight_adapter=preflight_adapter,
                allow_always_only_fallback=True,
            )
            del completion_prompt_files

    async def _assert_message_attachments_fit(
        self,
        *,
        assistant: "Assistant",
        model: "CompletionModel",
        prompt_text: str,
        files: list["File"],
        validate_persistent_baseline: bool = False,
    ) -> int:
        """Per-message ask-time guard. Persistent attachments are gated on save,
        but a chat message's own uploads are not — and they are now inlined whole
        on the send and on every later replay. Count the persistent baseline plus
        this message's files (both expanded with derived images, as the request
        sends them) against the same ceiling, so an upload that can't fit is
        rejected up front instead of failing at the provider. A zero-Skill turn
        with no uploads keeps the existing fast path because its baseline was
        validated on save. Skill turns recheck the baseline because bindings can
        change independently of the Assistant. History is budget-evicted
        downstream."""
        if not files and not validate_persistent_baseline:
            return 0
        # URL-only files are sent as a signed URL — no inlined text, no derived
        # images — so they cost ~nothing. Count only the files whose content is
        # actually inlined; otherwise a large stored CSV would be rejected here
        # even though URL-only mode exists precisely to let it through. Uploads
        # follow the assistant-wide toggle, persistent attachments their own
        # per-file mode.
        url_only = url_only_file_ids(files, assistant.inline_file_text)
        countable = [f for f in files if f.id not in url_only]
        url_only_attachments = assistant.url_only_attachment_ids(model)
        persistent_files = inlined_attachments(
            await self._completion_prompt_files_for_model(
                persistent_attachments=assistant.attachments,
                completion_model=model,
                url_only_ids=url_only_attachments,
            ),
            url_only_attachments,
        )
        message_files = (
            await self.file_service.with_derived_images(countable)
            if model.vision and countable
            else countable
        )
        return assert_prompt_and_files_fit_context(
            max_input_tokens=model.max_input_tokens,
            model_name=model.name,
            prompt_text=prompt_text,
            files=persistent_files + message_files,
        )

    async def _with_attachment_content(self, assistant: Assistant) -> Assistant:
        deferred = assistant.deferred_attachment_metadata
        if deferred or any(
            isinstance(file, FileWithoutContent) for file in assistant.attachments
        ):
            files = await self.space_repo.load_assistant_attachments(
                assistant.id, deferred or assistant.attachments
            )
            return assistant.with_attachment_content(files)
        return assistant

    async def widget_prompt_tokens(self, assistant: Assistant) -> int | None:
        """Fixed visitor prompt cost, or None if the model cannot accept it."""
        assistant = await self._with_attachment_content(assistant)
        model = assistant.completion_model
        if model is None:
            return None
        plan = await self._create_skill_turn_plan(
            assistant=assistant,
            effective_config=None,
            space_is_personal=False,
            model=model,
        )
        runtime = plan.to_activation_runtime(
            selected_model_route=model.get_model_route(),
            max_input_tokens=model.max_input_tokens,
            supports_tool_calling=model.supports_tool_calling,
        )
        try:
            return await self._inline_attachments_for_visitor(
                copy.copy(assistant),
                model,
                runtime.prompt,
                validate_persistent_baseline=bool(
                    plan.active_provenance(runtime.snapshot())
                ),
            )
        except BadRequestException:
            return None

    async def _inline_attachments_for_visitor(
        self,
        assistant: "Assistant",
        model: "CompletionModel",
        prompt_text: str,
        *,
        files: list[File] | None = None,
        validate_persistent_baseline: bool = False,
    ) -> int:
        """A visitor never gets the files tool, so an "open with tool"
        attachment would reach the model as a link nothing can open: every
        attachment inlines for the visitor instead. The baseline is then
        checked against the window here, before any conversation row exists;
        a link is no fallback (without tools the completion layer inlines it
        anyway, and with only knowledge tools it stays unreadable), so a turn
        that cannot fit is refused and logged for the administrator. The
        choice is made on the turn's assistant copy and read by every later
        step (fit guard, derived pages, completion input)."""
        files = files or []
        if not assistant.attachments and not validate_persistent_baseline and not files:
            return count_tokens(prompt_text, model.name)
        assistant.withhold_file_reader()
        require_model_supports_files(model, assistant.attachments + files)
        try:
            return await self._assert_message_attachments_fit(
                assistant=assistant,
                model=model,
                prompt_text=prompt_text,
                files=files,
                validate_persistent_baseline=bool(assistant.attachments)
                or validate_persistent_baseline,
            )
        except BadRequestException:
            logger.warning(
                "Widget visitor turn refused: the prompt and attachments "
                "do not fit the model's context window",
                extra={"assistant_id": str(assistant.id)},
            )
            raise

    async def get_completion_model(self, space: "Space") -> Optional["CompletionModel"]:
        """Get a completion model for the space. Returns None if no model is available."""
        model = space.get_default_completion_model()
        if model:
            return model  # type: ignore[return-value]

        if space.completion_models:
            try:
                model = space.get_latest_completion_model()
                if model:
                    return model  # type: ignore[return-value]
            except Exception:
                pass

        # Try to get tenant default model
        return await self.completion_model_crud_service.get_default_completion_model()  # type: ignore[return-value]

    async def create_default_assistant(self, name: str, space: "Space"):
        cm = space.get_default_completion_model()
        assert space.id is not None

        if cm and not space.is_completion_model_in_space(cm.id):
            space.add_completion_model(cm)
            await self.space_repo.enable_completion_model(space.id, cm.id)

        return self.factory.create_assistant(
            name=name,
            user=self.user,
            space_id=space.id,
            completion_model=cm,
            is_default=True,
        )

    async def update_assistant(
        self,
        *,
        assistant_id: UUID,
        update: AssistantUpdateCommand,
        caller: AssistantUpdateCaller = AssistantUpdateCaller.STANDALONE,
        include_hidden: bool = False,
    ) -> tuple[Assistant, list[ResourcePermission]]:
        name = update.name
        prompt = update.prompt
        completion_model_id = update.completion_model_id
        completion_model_kwargs = update.completion_model_kwargs
        logging_enabled = update.logging_enabled
        enabled_capabilities = update.enabled_capabilities
        groups = update.groups
        websites = update.websites
        integration_knowledge_ids = update.integration_knowledge_ids
        mcp_server_ids = update.mcp_server_ids
        mcp_tools = update.mcp_tools
        specialists = update.specialists
        attachments = update.attachments
        description = update.description
        insight_enabled = update.insight_enabled
        inline_file_text = update.inline_file_text
        knowledge_mode = update.knowledge_mode
        data_retention_days = update.data_retention_days
        metadata_json = update.metadata_json
        icon_id = update.icon_id
        rerank_model_id = update.rerank_model_id
        skill_binding_intents = update.skill_binding_intents
        document_template = update.document_template

        if logging_enabled:
            validate_permission(self.user, Permission.ADMIN)

        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        # Partial writes must validate against the latest committed model,
        # prompt and attachments. Take the fit token before the parent row lock,
        # matching governance lock order, and hold both until the request commits.
        await self._acquire_personal_default_fit_lock(shared=True)
        assert space.id is not None
        await self.repo.lock(assistant_id, space.id)
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        # Check if user has permission to toggle insights
        if insight_enabled is not None:
            if not actor.can_toggle_insight():
                raise UnauthorizedException("Only admins can toggle insights")

        if is_provided(data_retention_days) and not actor.can_edit_retention():
            raise UnauthorizedException(
                "Only space admins can change conversation retention",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "update_retention",
                    "auth_layer": "domain_policy",
                },
            )

        assistant = space.get_assistant(assistant_id=assistant_id)
        previous_icon_id = assistant.icon_id
        if caller is AssistantUpdateCaller.STANDALONE:
            _reject_direct_flow_managed_assistant_mutation(assistant, action="update")
        elif (
            caller is AssistantUpdateCaller.FLOW_MANAGED
            and assistant.origin != AssistantOrigin.FLOW_MANAGED
        ):
            raise BadRequestException(
                "Flow-managed update caller requires a flow-managed assistant.",
                code="flow_managed_assistant",
                context={
                    "assistant_id": str(assistant.id),
                    "action": "update",
                },
            )

        # Access to the personal default assistant requires PERSONAL_CHAT.
        # That permission permits model selection and, when policy allows it,
        # reasoning effort. Broader changes require ASSISTANTS below.
        is_personal_default = (
            space.is_personal()
            and space.default_assistant is not None
            and assistant.id == space.default_assistant.id
        )

        can_edit_default = (
            actor.can_edit_default_assistant() if is_personal_default else False
        )
        can_edit_assistants = actor.can_edit_assistants()
        if not (can_edit_default if is_personal_default else can_edit_assistants):
            raise UnauthorizedException(
                "You do not have permission to edit assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "update",
                    "auth_layer": "domain_policy",
                },
            )

        # Personal-chat clients must send only this field. A wider kwargs object
        # deliberately falls back to the protected assistant-settings path.
        reasoning_effort_only_update = (
            completion_model_kwargs is not None
            and completion_model_kwargs.model_fields_set == {"reasoning_effort"}
        )
        protected_completion_model_kwargs = (
            None if reasoning_effort_only_update else completion_model_kwargs
        )
        extended_update_requested = any(
            value is not None
            for value in (
                name,
                prompt,
                protected_completion_model_kwargs,
                logging_enabled,
                groups,
                websites,
                integration_knowledge_ids,
                mcp_server_ids,
                enabled_capabilities,
                mcp_tools,
                specialists,
                attachments,
                insight_enabled,
                inline_file_text,
                knowledge_mode,
                None if is_personal_default else skill_binding_intents,
                document_template,
            )
        ) or any(
            is_provided(value)
            for value in (
                description,
                data_retention_days,
                metadata_json,
                icon_id,
                rerank_model_id,
            )
        )
        if (
            is_personal_default
            and extended_update_requested
            and not can_edit_assistants
        ):
            raise UnauthorizedException(
                "The personal_chat permission only allows changing the "
                "personal assistant's completion model or policy-permitted "
                "reasoning effort.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "update",
                    "auth_layer": "domain_policy",
                },
            )
        await self.icon_repo.ensure_attachable(
            previous_icon_id,
            icon_id,
            tenant_id=self.user.tenant_id,
            user_id=self.user.id,
        )

        # The person's own Skills in the personal chat are authorized by
        # PERSONAL_SKILLS alone; broad Assistant editing never stands in for it.
        if (
            is_personal_default
            and skill_binding_intents is not None
            and Permission.PERSONAL_SKILLS not in self.user.permissions
        ):
            raise UnauthorizedException(
                "Choosing your own Skills for the personal chat needs the "
                "Own Skills permission",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "update",
                    "auth_layer": "domain_policy",
                },
            )
        # The save transition rule compares against the stored personal layer.
        personal_layer_before = (
            await self._personal_layer_decision(space=space, assistant=assistant)
            if is_personal_default
            else None
        )

        update_effective_config: "EffectiveConfig | None | NotProvided" = NOT_PROVIDED
        if is_personal_default and reasoning_effort_only_update:
            update_effective_config = await self._resolve_effective_config(
                space=space, assistant=assistant
            )
            if not can_edit_assistants and (
                update_effective_config is None
                or not update_effective_config.reasoning_effort_user_configurable
            ):
                raise BadRequestException(
                    "Reasoning effort is managed by the personal assistant policy"
                )
        if prompt is not None:
            update_effective_config = await self._resolve_effective_config(
                space=space, assistant=assistant
            )
            await self._ensure_governance_policy_allows_update(
                space=space,
                assistant=assistant,
                completion_model_id=None,
                mcp_server_ids=None,
                prompt_changing=True,
                effective_config=update_effective_config,
            )

        prompt_obj: Prompt | None = None
        if prompt is not None:
            # When the update carries a `prompt` field, persist it — empty
            # text included. An empty string is a deliberate "clear the
            # prompt" action by the user (they emptied the textarea on
            # purpose), not a missing field; the outer ``prompt is not
            # None`` check above already distinguishes "this update does
            # not touch the prompt" from "set the prompt to X". Treating
            # ``""`` as falsy here silently kept the previous prompt and
            # reverted the user's clear-and-save.
            #
            # Attribute the prompt to the assistant's owner, not the
            # caller. Keeps service-key edits FK-safe (synthetic id has
            # no `users` row) and makes admin edits to others'
            # assistants attribute correctly.
            prompt_owner_id = (
                assistant.user.id if assistant.user is not None else self.user.id
            )
            prompt_obj = await self.prompt_service.create_prompt(
                prompt.text,
                prompt.description,
                owner_user_id=prompt_owner_id,
            )

        completion_model = NOT_PROVIDED
        requested_completion_model_id: UUID | None = None
        if is_provided(completion_model_id):
            requested_completion_model_id = completion_model_id
            if completion_model_id is not None:
                if not space.is_completion_model_available(completion_model_id):
                    raise BadRequestException(
                        "The completion model is not enabled in the space."
                    )
                completion_model = space.get_completion_model(completion_model_id)
            else:
                completion_model = None

        if is_provided(rerank_model_id) and rerank_model_id is not None:
            if self.rerank_service is None or not await self.rerank_service.selectable(
                rerank_model_id, space.security_classification
            ):
                raise BadRequestException(
                    "The rerank model is not available in the space."
                )

        if completion_model_kwargs is not None:
            if completion_model is None:
                raise BadRequestException(
                    "Select a completion model before configuring model settings"
                )
            kwargs_model = completion_model
            if (
                is_personal_default
                and reasoning_effort_only_update
                and not isinstance(update_effective_config, NotProvided)
            ):
                kwargs_model = self._context_model(
                    assistant,
                    effective_config=update_effective_config,
                    current_model=completion_model,
                )
            if isinstance(kwargs_model, NotProvided):
                kwargs_model = assistant.completion_model
            if kwargs_model is None:
                raise BadRequestException(
                    "Select a completion model before configuring model settings"
                )
            stored_model = assistant.completion_model
            validate_model_kwargs_update(
                completion_model_kwargs,
                kwargs_model.get_supported_model_kwargs(),
                stored=assistant.completion_model_kwargs
                if stored_model is not None and kwargs_model.id == stored_model.id
                else None,
            )
            if is_personal_default and reasoning_effort_only_update:
                completion_model_kwargs = assistant.completion_model_kwargs.model_copy(
                    update={
                        "reasoning_effort": completion_model_kwargs.reasoning_effort
                    }
                )

        attachment_files = None
        attachment_inline_text = None
        if attachments is not None:
            attachment_files = await self.file_service.get_files_by_ids(
                [file_id for file_id, _ in attachments]
            )
            attachment_inline_text = {
                file_id: inline_text for file_id, inline_text in attachments
            }

        group_entities = None
        if groups is not None:
            group_entities = [
                space.get_collection(collection_id=group_id) for group_id in groups
            ]

        website_entities = None
        if websites is not None:
            website_entities = [
                space.get_website(website_id=website_id) for website_id in websites
            ]

        integration_knowledge_list = None
        if integration_knowledge_ids is not None:
            integration_knowledge_list = [
                space.get_integration_knowledge(
                    integration_knowledge_id=integration_knowledge_id
                )
                for integration_knowledge_id in integration_knowledge_ids
            ]

        # Validate MCP server assignments against tenant + space boundaries.
        mcp_effective_config: "EffectiveConfig | None | NotProvided" = (
            update_effective_config
        )
        if mcp_server_ids is not None:
            import sqlalchemy as sa

            from eneo.database.tables.mcp_server_table import (
                MCPServers as MCPServersTable,
            )

            # Capability servers are markers resolved to the active provider
            # at ask time, so a deactivated one may legitimately stay
            # attached; only general servers must be currently enabled.
            mcp_servers_query = (
                sa.select(MCPServersTable.id, MCPServersTable.purpose)
                .where(MCPServersTable.tenant_id == self.user.tenant_id)
                .where(
                    sa.or_(
                        MCPServersTable.is_enabled == True,  # noqa: E712
                        MCPServersTable.purpose != GENERAL_PURPOSE,
                    )
                )
                .where(MCPServersTable.id.in_(mcp_server_ids))
            )
            mcp_servers_result = await self.repo.session.execute(mcp_servers_query)
            enabled_server_rows = mcp_servers_result.fetchall()
            if any(is_capability_purpose(row[1]) for row in enabled_server_rows):
                raise BadRequestException(
                    "Use enabled_capabilities for functions, not MCP server IDs"
                )
            enabled_server_ids = {row[0] for row in enabled_server_rows}
            duplicate_purposes = duplicate_capability_purposes(
                row[1] for row in enabled_server_rows
            )
            if duplicate_purposes:
                raise BadRequestException(
                    "Only one MCP server per capability can be attached: "
                    + ", ".join(duplicate_purposes)
                )

            missing_tenant_enabled_ids = [
                str(server_id)
                for server_id in mcp_server_ids
                if server_id not in enabled_server_ids
            ]
            if missing_tenant_enabled_ids:
                raise BadRequestException(
                    "MCP server(s) are not enabled for this tenant: "
                    + ", ".join(missing_tenant_enabled_ids)
                )

            # For a personal default assistant under an active MCP policy, the
            # governance whitelist (enforced just below) is the source of truth.
            if isinstance(mcp_effective_config, NotProvided):
                mcp_effective_config = await self._resolve_effective_config(
                    space=space, assistant=assistant
                )
            mcp_governed = (
                mcp_effective_config is not None and mcp_effective_config.mcp_enforced
            )
            if not mcp_governed:
                # Validate space membership against the space read model — the
                # same source the editor/UI uses to offer servers. For a personal
                # space that is every tenant-enabled server (space_factory exposes
                # them all); for a shared space it is the spaces_mcp_servers
                # mapping. Do NOT query spaces_mcp_servers directly: that table
                # holds what a shared space's admin activated, and a personal
                # space has no say there, so the table wrongly rejects servers
                # for a personal space (#500).
                missing_space_ids = [
                    str(server_id)
                    for server_id in mcp_server_ids
                    if not space.is_mcp_server_in_space(server_id)
                ]
                if missing_space_ids:
                    raise BadRequestException(
                        "MCP server(s) are not assigned to this assistant's space: "
                        + ", ".join(missing_space_ids)
                    )

        if is_provided(completion_model) and isinstance(
            mcp_effective_config, NotProvided
        ):
            mcp_effective_config = await self._resolve_effective_config(
                space=space, assistant=assistant
            )

        await self._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=requested_completion_model_id,
            mcp_server_ids=mcp_server_ids,
            prompt_changing=False,
            effective_config=mcp_effective_config,
        )

        mcp_servers_for_validation: list["MCPServer"] | None = None
        if mcp_server_ids is not None or mcp_tools is not None:
            assert space.id is not None
            selected_ids = (
                set(mcp_server_ids)
                if mcp_server_ids is not None
                else {server.id for server in assistant.mcp_servers}
            )
            source_servers = (
                space.mcp_servers
                if mcp_server_ids is not None
                else assistant.mcp_servers
            )
            mcp_servers_for_validation = (
                await self.space_repo.project_assistant_mcp_servers(
                    space_id=space.id,
                    assistant_id=assistant_id,
                    mcp_servers=[
                        server for server in source_servers if server.id in selected_ids
                    ],
                    tool_settings=mcp_tools,
                )
            )

        if enabled_capabilities is not None:
            from eneo.mcp_servers.application.capability_resolver import (
                validate_capability_additions,
            )

            added = set(enabled_capabilities) - set(assistant.enabled_capabilities)
            offered = set(space.enabled_capabilities)
            if (
                update_effective_config is not None
                and not isinstance(update_effective_config, NotProvided)
                and update_effective_config.mcp_enforced
            ):
                offered = set(update_effective_config.enabled_capabilities)
            if added - offered:
                raise BadRequestException(
                    "Capability is not enabled in this space or policy"
                )
            await validate_capability_additions(
                self.repo.session,
                self.user.tenant_id,
                enabled_capabilities,
                assistant.enabled_capabilities,
                space.security_classification,
            )
            assistant.enabled_capabilities = sorted(set(enabled_capabilities))

        if document_template is not None:
            from eneo.document_templates.repo import DocumentTemplateRepository
            from eneo.document_templates.service import DocumentTemplateService

            await DocumentTemplateService(
                self.user, DocumentTemplateRepository(self.repo.session)
            ).validate_choice(document_template)
            assistant.document_template = document_template

        specialist_entities: list[AssistantSpecialist] | None = None
        if specialists is not None:
            specialist_entities = []
            seen: set[UUID] = set()
            for specialist_id, user_description in specialists:
                if specialist_id == assistant.id:
                    raise BadRequestException(
                        "An assistant cannot be its own specialist."
                    )
                if specialist_id in seen:
                    continue
                seen.add(specialist_id)
                # Raises NotFound for an assistant outside this space.
                specialist = space.get_assistant(assistant_id=specialist_id)
                if not actor.can_read_assistant(specialist):
                    raise UnauthorizedException(
                        "You do not have access to that specialist."
                    )
                specialist_entities.append(
                    AssistantSpecialist(
                        id=specialist.id,
                        name=specialist.name,
                        default_description=specialist.description,
                        user_description=user_description or None,
                        available_in_chat=actor.can_consult_specialist(specialist),
                    )
                )

        assistant.update(
            name=name,
            prompt=prompt_obj,
            completion_model=completion_model,
            completion_model_kwargs=completion_model_kwargs,
            attachments=attachment_files,
            attachment_inline_text=attachment_inline_text,
            logging_enabled=logging_enabled,
            collections=group_entities,
            websites=website_entities,
            integration_knowledge_list=integration_knowledge_list,
            specialists=specialist_entities,
            description=description,
            insight_enabled=insight_enabled,
            inline_file_text=inline_file_text,
            knowledge_mode=knowledge_mode,
            data_retention_days=data_retention_days,
            metadata_json=metadata_json,
            icon_id=icon_id,
            rerank_model_id=rerank_model_id,
        )

        knowledge_changing = (
            groups is not None
            or websites is not None
            or integration_knowledge_ids is not None
        )

        # Only validate space references when the relevant fields are actually changing
        self.validate_space_assistant(
            space=space,
            assistant=assistant,
            completion_model_changing=is_provided(completion_model),
            knowledge_changing=knowledge_changing,
        )

        on_demand_skill_ids_requiring_validation: frozenset[UUID] = frozenset()
        removal_only = False
        bindings_changed = False
        if skill_binding_intents is not None:
            replacement = await self.skill_service.replace_assistant_bindings(
                space_id=assistant.space_id,
                assistant_id=assistant_id,
                intents=skill_binding_intents,
            )
            on_demand_skill_ids_requiring_validation = (
                replacement.on_demand_skill_ids_requiring_validation
            )
            removal_only = replacement.removal_only
            bindings_changed = not replacement.unchanged

        # Validate before persisting (the in-memory assistant already reflects the
        # final model + prompt + attachments from update() above), so a save that
        # no longer fits — after switching to a smaller-context model OR enlarging
        # the prompt (which counts toward the ceiling) — is rejected without
        # committing an invalid row.
        if (
            attachments is not None
            or is_provided(completion_model)
            or prompt_obj is not None
            or skill_binding_intents is not None
            or mcp_server_ids is not None
            or mcp_tools is not None
        ):
            await self._validate_attachments_fit(
                assistant,
                space=space,
                effective_config=mcp_effective_config,
                on_demand_skill_ids_requiring_validation=(
                    on_demand_skill_ids_requiring_validation
                ),
                validate_all_on_demand_candidates=(
                    attachments is not None
                    or is_provided(completion_model)
                    or prompt_obj is not None
                    or skill_binding_intents is not None
                    or mcp_server_ids is not None
                    or mcp_tools is not None
                ),
                mcp_servers_override=mcp_servers_for_validation,
                personal_layer_save=(
                    PersonalSkillLayerSave(
                        before=personal_layer_before,
                        bindings_changed=bindings_changed,
                        removal_only=removal_only,
                    )
                    if is_personal_default
                    else None
                ),
            )

        # Persist only what this request changed on this assistant: a whole
        # assistant or space write would undo concurrent edits to the rest.
        await self.repo.apply_update(
            assistant_id,
            assistant.space_id,
            AssistantUpdate(
                name=name if name is not None else NOT_PROVIDED,
                completion_model_id=completion_model_id,
                completion_model_kwargs=completion_model_kwargs
                if completion_model_kwargs is not None
                else NOT_PROVIDED,
                logging_enabled=logging_enabled
                if logging_enabled is not None
                else NOT_PROVIDED,
                collection_ids=groups,
                website_ids=websites,
                integration_knowledge_ids=integration_knowledge_ids,
                mcp_server_ids=mcp_server_ids,
                mcp_tools=mcp_tools,
                specialists=(
                    {
                        specialist.id: specialist.user_description
                        for specialist in specialist_entities
                    }
                    if specialist_entities is not None
                    else None
                ),
                enabled_capabilities=enabled_capabilities,
                attachments=attachments,
                description=description,
                insight_enabled=insight_enabled
                if insight_enabled is not None
                else NOT_PROVIDED,
                inline_file_text=inline_file_text
                if inline_file_text is not None
                else NOT_PROVIDED,
                knowledge_mode=knowledge_mode
                if knowledge_mode is not None
                else NOT_PROVIDED,
                data_retention_days=data_retention_days,
                metadata_json=metadata_json,
                icon_id=icon_id,
                rerank_model_id=rerank_model_id,
                prompt=prompt_obj,
                document_template=document_template,
            ),
        )
        await self.icon_repo.release_replaced(previous_icon_id, icon_id)
        refreshed_space = await self.space_repo.one(
            id=assistant.space_id,
            hidden_assistant_ids={assistant_id} if include_hidden else frozenset(),
        )
        assistant = refreshed_space.get_assistant(assistant_id=assistant_id)

        # TODO: Review how we get the permissions to the presentation layer
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions

    def _authorize_read_assistant(self, space: "Space", assistant: Assistant) -> None:
        """Enforce read authorization for an assistant in a space.

        The personal chat is the personal space's default assistant — it is
        gated by PERSONAL_CHAT (via can_read_default_assistant), not ASSISTANTS,
        so a baseline role can use the chat without managing assistants. Every
        read path (get_assistant, the effective-config serialization, and the
        preflight model resolution) must apply this same carve-out, or the exact
        users this feature targets get a spurious 403.
        """
        actor = self.actor_manager.get_space_actor_from_space(space=space)
        is_personal_default = (
            space.is_personal()
            and space.default_assistant is not None
            and assistant.id == space.default_assistant.id
        )
        self._require_assistant_read(
            actor, assistant, is_personal_default=is_personal_default
        )

    async def authorize_assistant_read(self, assistant_id: UUID) -> None:
        facts, assistant = await self.space_repo.get_assistant_read_facts(assistant_id)
        self._require_assistant_read(
            self.actor_manager.get_space_actor(facts),
            assistant,
            is_personal_default=facts.is_personal() and assistant.is_default,
        )

    @staticmethod
    def _require_assistant_read(
        actor: "SpaceActor",
        assistant: "PublishableResource",
        *,
        is_personal_default: bool,
    ) -> None:
        can_read = (
            actor.can_read_default_assistant()
            if is_personal_default
            else actor.can_read_assistant(assistant=assistant)
        )
        if not can_read:
            raise UnauthorizedException(
                "You do not have permission to read assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

    async def get_assistant(
        self, assistant_id: UUID
    ) -> tuple[Assistant, list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        self._authorize_read_assistant(space=space, assistant=assistant)

        # TODO: Review how we get the permissions to the presentation layer
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions  # type: ignore[return-value]

    async def get_assistant_with_effective_config(
        self, assistant_id: UUID
    ) -> tuple[Assistant, list[ResourcePermission], "EffectiveConfig | None"]:
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        self._authorize_read_assistant(space=space, assistant=assistant)

        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )
        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant
        )

        if assistant.specialists:
            # Project linked metadata for this reader without changing the stored configuration.
            assistant = copy.copy(assistant)
            assistant.specialists = [
                link
                for link in assistant.specialists
                if actor.can_read_assistant(space.get_assistant(assistant_id=link.id))
            ]
        return assistant, permissions, effective_config

    async def get_preflight_target(
        self, assistant_id: UUID
    ) -> AssistantPreflightTarget:
        """The assistant a preflight estimates for, with the same read
        authorization as get_assistant_with_effective_config (including the
        personal-default carve-out) so it can't probe assistants the caller
        cannot access. One read serves the whole estimate: a space read costs
        far more than the token count, and this runs on every typing pause.
        """
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        self._authorize_read_assistant(space=space, assistant=assistant)
        return AssistantPreflightTarget(
            space=space,
            assistant=assistant,
            effective_config=await self._resolve_effective_config(
                space=space, assistant=assistant
            ),
        )

    async def get_preflight_baseline(
        self,
        target: AssistantPreflightTarget,
        *,
        prompt_override: str | None = None,
    ) -> AssistantPreflightBaseline:
        """The always-present cost of an assistant: its system prompt text and
        its persistent attachments, which ride along on every question.

        Preflight uses this so the meter can show the baseline, not just the
        per-message delta.
        """
        space, assistant, effective_config = (
            target.space,
            target.assistant,
            target.effective_config,
        )
        model = self._context_model(assistant, effective_config=effective_config)
        skill_plan = await self._create_skill_turn_plan(
            assistant=assistant,
            effective_config=effective_config,
            space_is_personal=space.is_personal(),
            base_instructions_override=prompt_override,
            model=model,
        )
        prompt_tokens = 0
        skill_context_tokens = 0
        if model is not None:
            runtime = skill_plan.to_activation_runtime(
                selected_model_route=model.get_model_route(),
                max_input_tokens=model.max_input_tokens,
                supports_tool_calling=model.supports_tool_calling,
            )
            skill_context_tokens = runtime.snapshot().measurement.tokens
            messages = (
                [{"role": "system", "content": runtime.prompt}]
                if runtime.prompt
                else []
            )
            tools = (
                [function_definition_to_tool(runtime.tool_definition)]
                if runtime.tool_definition is not None
                else []
            )
            prompt_tokens = measure_provider_input_reserve(
                messages,
                tools,
                model.get_model_route(),
            ).tokens

        # URL-only attachments cost nothing in the prompt; report only what the
        # send path inlines so the meter matches the request.
        inlined = (
            inlined_attachments(
                assistant.attachments, assistant.url_only_attachment_ids(model)
            )
            if model is not None
            else assistant.attachments
        )
        return AssistantPreflightBaseline(
            prompt_tokens=prompt_tokens,
            skill_context_tokens=skill_context_tokens,
            attachments=inlined,
        )

    async def get_skill_configuration(
        self,
        *,
        space_id: UUID,
        assistant_id: UUID,
    ) -> AssistantSkillConfigurationProjection:
        """Return saved Assistant bindings and their exact initial runtime state.

        The binding projection intentionally runs first because it owns both
        Assistant and Skill-read authorization. Runtime resolution then follows
        the same turn-plan path as ask and save validation.
        """
        bindings = await self.skill_service.list_assistant_binding_projections(
            space_id=space_id,
            assistant_id=assistant_id,
        )
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        personal_chat = space.is_personal() and assistant.is_default

        effective_config = await self._resolve_effective_config(
            space=space,
            assistant=assistant,
        )
        # The personal chat also shows the organisation's Skills, which run
        # first and which the person cannot change.
        organisation_bindings = (
            _organisation_binding_projections(effective_config) if personal_chat else ()
        )
        model = self._context_model(assistant, effective_config=effective_config)
        if model is None:
            return AssistantSkillConfigurationProjection(
                bindings=tuple(bindings),
                runtime=None,
                organisation_bindings=organisation_bindings,
            )

        skill_plan = await self._create_skill_turn_plan(
            assistant=assistant,
            effective_config=effective_config,
            space_is_personal=space.is_personal(),
            model=model,
        )
        runtime = skill_plan.to_activation_runtime(
            selected_model_route=model.get_model_route(),
            max_input_tokens=model.max_input_tokens,
            supports_tool_calling=model.supports_tool_calling,
        )
        return AssistantSkillConfigurationProjection(
            bindings=tuple(bindings),
            runtime=AssistantSkillRuntimeProjection(
                effective_model_id=model.id,
                snapshot=runtime.snapshot(),
            ),
            organisation_bindings=organisation_bindings,
            personal_layer=skill_plan.personal_layer,
        )

    async def flow_authoring_chat_owner_id(self, assistant_id: UUID) -> UUID | None:
        """The person whose flow authoring chat ``assistant_id`` answers in, or
        None when it is no flow authoring chat's assistant in the caller's
        tenant."""
        import sqlalchemy as sa

        from eneo.database.tables.flow_authoring_chats_table import (
            FlowAuthoringChats,
        )

        return await self.repo.session.scalar(
            sa.select(FlowAuthoringChats.user_id).where(
                FlowAuthoringChats.assistant_id == assistant_id,
                FlowAuthoringChats.tenant_id == self.user.tenant_id,
            )
        )

    async def is_help_assistant(self, assistant_id: UUID) -> bool:
        """Whether ``assistant_id`` currently fills a Help Assistant role.

        True iff an active row in ``org_space_assistant_roles`` points at it.
        The single-assistant GET endpoint surfaces this so the edit UI can
        explain why logging is permanently disabled on helpers (PRD §6, §9).
        Mirrors the "active" half of the ``assert_not_helper_assistant`` guard.
        """
        return await self.org_space_assistant_role_repo.exists_active_for_assistant(
            assistant_id
        )

    async def help_assistant_ids(self, assistant_ids: Collection[UUID]) -> set[UUID]:
        """Which of ``assistant_ids`` currently fill a Help Assistant role.

        The same rule as ``is_help_assistant``, for several assistants in one
        statement.
        """
        return await self.org_space_assistant_role_repo.active_assistant_ids(
            assistant_ids
        )

    async def get_help_assistant(self, assistant_id: UUID) -> Assistant:
        """Load a Help Assistant by id, bypassing the space-actor read gate.

        Help Assistants live in the org-space, whose only members are the
        tenant admins added by ``SpaceService.ensure_org_admin_members`` —
        regular users are never org-space members and therefore cannot pass
        the ``actor.can_read_assistant()`` check in :meth:`get_assistant`.
        But the Prompt Guide is, by design (PRD §5/§6/§10), usable by *any*
        authenticated user who has ``EDIT`` rights on the *target* assistant:
        their authorization is governed by those target-edit rights plus the
        role's ``is_enabled`` / ``is_visible_to_users`` flags — all enforced
        by the caller — **not** by org-space membership.

        This loads the assistant exactly as :meth:`get_assistant` does, minus
        the org-space read gate. To keep the bypass narrow — only the assistant
        *designated by a help-assistant role* is readable this way, never an
        arbitrary org-space assistant — it first asserts the id currently
        fills, or formerly filled, a help-assistant role. Anything else raises
        :class:`NotFoundException`, so this can neither be used as a generic
        permission-skipping read nor to probe org-space assistants.

        Callers are the availability endpoint and, through
        :meth:`get_help_assistant_for_turn`, :class:`HelperRunService`
        (``run`` / ``continue_turn``), always with an id resolved server-side from
        an active ``OrgSpaceAssistantRole`` or an existing ``HelperRun`` — never
        a client-supplied assistant id. ``continue_turn`` may legitimately load
        a *former* helper (the role was reassigned mid-conversation), which is
        why the assignment-history branch counts.
        """
        space = await self._help_assistant_space(assistant_id)
        return space.get_assistant(assistant_id=assistant_id)

    async def get_help_assistant_for_turn(
        self, assistant_id: UUID
    ) -> HelpAssistantTurn:
        """:meth:`get_help_assistant` plus the servers a turn may call.

        A help assistant's servers pass the same space rule as a chat turn's
        (:func:`general_servers_for_space` with :meth:`_space_membership`), so a
        server a space admin switched off stops at the next helper turn. The
        loaded assistant holds no capability-purpose server (AssistantFactory
        keeps general ones only), so no capability a helper had changes.
        """
        space = await self._help_assistant_space(assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant
        )
        return HelpAssistantTurn(
            assistant=assistant,
            mcp_servers=general_servers_for_space(
                assistant.mcp_servers,
                space.security_classification,
                in_space=self._space_membership(space, effective_config),
            ),
        )

    async def _help_assistant_space(self, assistant_id: UUID) -> "Space":
        is_active_helper = (
            await self.org_space_assistant_role_repo.exists_active_for_assistant(
                assistant_id
            )
        )
        is_former_helper = (
            await self.help_assistant_assignment_history_repo.exists_for_assistant(
                assistant_id
            )
        )
        if not (is_active_helper or is_former_helper):
            raise NotFoundException(
                "Assistant is not a help assistant; refusing privileged read."
            )
        return await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)

    async def get_assistants(
        self,
        name: str | None = None,
        for_tenant: bool = False,
        space_id_filter: UUID | None = None,
        assistant_id_filter: UUID | None = None,
    ) -> list[Assistant]:
        if for_tenant:
            return await self.get_tenant_assistants(name)

        return await self.repo.get_for_user(
            self.user.id,
            search_query=name,
            space_id=space_id_filter,
            assistant_id=assistant_id_filter,
        )

    @validate_permissions(Permission.ADMIN)
    async def get_tenant_assistants(
        self,
        name: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
    ) -> list[Assistant]:
        assistants = await self.repo.get_for_tenant(
            tenant_id=self.user.tenant_id,
            search_query=name,
            start_date=start_date,
            end_date=end_date,
        )
        return assistants

    async def delete_assistant(self, assistant_id: UUID):
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_delete_assistants():
            raise UnauthorizedException(
                "You do not have permission to delete assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "delete",
                    "auth_layer": "domain_policy",
                },
            )

        assistant = space.get_assistant(assistant_id=assistant_id)

        if assistant.is_default:
            raise BadRequestException("The default assistant cannot be deleted")

        try:
            await self._revoke_assistant_api_keys(assistant_id)
        except Exception:
            logger.exception(
                "Failed to revoke API keys for deleted assistant",
                extra={"assistant_id": str(assistant_id)},
            )

        icon_id = await self.repo.delete(assistant_id, space.id)

        # After the delete: a widget created meanwhile holds the assistant row
        # until it commits, so it is archived here too.
        from eneo.widgets.application.widget_target_lifecycle import (
            archive_widgets_of_deleted_assistant,
        )

        await archive_widgets_of_deleted_assistant(
            self.space_repo.session, assistant_id=assistant_id, user=self.user
        )

        if icon_id:
            await self.icon_repo.delete_if_unreferenced(icon_id)

    async def delete_flow_managed_assistants(
        self,
        *,
        flow_id: UUID,
        assistant_ids: AbstractSet[UUID],
    ) -> None:
        """Delete assistants ``flow_id`` manages, with every deletion effect.

        Flow edit access authorizes this, so there is no assistant permission
        check. It is all or nothing: the delete statement itself decides which
        assistants go, so one the flow does not manage, or one a step uses by
        the time the statement runs, refuses the whole call; so does a failed
        key revocation. Either way the savepoint undoes every change. The space
        aggregate never deletes flow-managed rows, so they go in one statement.
        """
        if not assistant_ids:
            return
        async with self.repo.session.begin_nested():
            icon_ids = await self.repo.delete_removable_flow_managed(
                flow_id=flow_id,
                assistant_ids=assistant_ids,
            )
            refused = assistant_ids - icon_ids.keys()
            if refused:
                raise BadRequestException(
                    "Only assistants the flow manages and no step uses can be "
                    "deleted with it.",
                    code="flow_managed_assistant",
                    context={
                        "flow_id": str(flow_id),
                        "assistant_ids": sorted(str(id) for id in refused),
                    },
                )
            for assistant_id in sorted(icon_ids):
                await self._revoke_assistant_api_keys(assistant_id)
            for icon_id in icon_ids.values():
                if icon_id is not None:
                    await self.icon_repo.delete_if_unreferenced(
                        icon_id, tenant_id=self.user.tenant_id
                    )

    async def _revoke_assistant_api_keys(self, assistant_id: UUID) -> None:
        await self.api_key_scope_revoker.revoke_scope(
            scope_type=ApiKeyScopeType.ASSISTANT,
            scope_id=assistant_id,
            reason_code=ApiKeyStateReasonCode.SCOPE_REMOVED,
            reason_text="Assistant deleted",
        )

    async def get_prompts_by_assistant(self, assistant_id: UUID) -> list[Prompt]:
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_read_prompts_of_assistants():
            raise UnauthorizedException(
                "You do not have permission to read prompts for this assistant.",
                code="forbidden_action",
                context={
                    "resource_type": "prompt",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

        return await self.prompt_service.get_prompts_by_assistant(assistant_id)

    async def _handle_response(
        self,
        response: "CompletionModelResponse",
        datastore_result: "DatastoreResult",
        question: str,
        files: Sequence["File"],
        completion_model: "CompletionModel | CompletionModelPublic | None",
        session: "SessionInDB",
        stream: bool,
        assistant_id: UUID,
        question_id: UUID,
        skill_plan: SkillTurnPlan,
        skill_runtime: "SkillActivationRuntime",
        selected_model_route: str,
        initial_skill_context_tokens: int,
        version: int = 1,
        assistant_selector_tokens: int = 0,
    ) -> NonStreamingAnswer | AsyncGenerator[Completion, None]:
        # Capture tenant_id outside the generator so the abort-path background save
        # doesn't depend on self.user being safely accessible during teardown.
        tenant_id = self.user.tenant_id

        def _final_skill_runtime_state() -> tuple[
            tuple[SkillExecutionReference, ...],
            SkillActivationEvidence,
        ]:
            assert completion_model is not None
            snapshot = skill_runtime.snapshot()
            return (
                skill_plan.active_provenance(snapshot),
                skill_plan.activation_evidence(
                    selected_model_id=completion_model.id,
                    selected_model_route=selected_model_route,
                    snapshot=snapshot,
                ),
            )

        if stream:

            async def response_stream() -> AsyncGenerator[Completion, None]:
                reasoning_token_count = 0
                response_string = ""
                reasoning_string = ""
                generated_files: list[File] = []
                generated_file_ids_by_call: dict[str, list[UUID]] = {}
                observed_steps: list[ToolCallMetadata] = []
                mcp_tool_references: list[McpToolReference] = []
                # TOOL_CALL chunks can fire twice in the approval flow. IDs
                # identify exact events without collapsing distinct resources
                # that legitimately share a URI.
                mcp_ref_seen: set[UUID] = set()
                stream_usage: TokenUsage | None = None
                stream_input_token_estimate: int | None = None
                stream_context_input_token_estimate: int | None = None
                stream_output_token_estimate: int | None = None
                stream_context_output_token_estimate: int | None = None
                consultations: dict[UUID, ConsultationInfo] = {}
                # Read once here: the finally below may run in another context
                # when the stream is finalized by the async-generator GC hook.
                owning_delegation = current_assistant_delegation()
                persisted_steps: tuple[object, ...] = ()
                completed = False
                # Version 1 lists every retrieved blob; later versions cite
                # blobs inline, and each text chunk carries those cited so far.
                reference_scanner = (
                    None
                    if version == 1
                    else InlineReferenceScanner(datastore_result.info_blobs)
                )

                try:
                    completion = response.completion
                    if isinstance(completion, str):
                        raise TypeError("Expected streaming completion response")

                    async for chunk in completion:
                        reasoning_token_count = chunk.reasoning_token_count
                        if chunk.usage:
                            stream_usage = chunk.usage
                        if chunk.input_token_estimate is not None:
                            stream_input_token_estimate = chunk.input_token_estimate
                        if chunk.context_input_token_estimate is not None:
                            stream_context_input_token_estimate = (
                                chunk.context_input_token_estimate
                            )
                        if chunk.output_token_estimate is not None:
                            stream_output_token_estimate = chunk.output_token_estimate
                        if chunk.context_output_token_estimate is not None:
                            stream_context_output_token_estimate = (
                                chunk.context_output_token_estimate
                            )

                        if chunk.consultations:
                            for item in chunk.consultations:
                                consultations[item.id] = (
                                    ConsultationInfo.from_execution(item)
                                )
                            progress = tuple(
                                (
                                    item.id,
                                    item.status,
                                    tuple(
                                        (step.step_id, step.result_status)
                                        for step in item.tool_calls
                                    ),
                                )
                                for item in consultations.values()
                            )
                            if progress != persisted_steps:
                                await self.session_service.record_consultations(
                                    question_id, list(consultations.values())
                                )
                                persisted_steps = progress
                            yield chunk

                        if chunk.response_type == ResponseType.TEXT:
                            budget = current_execution_budget()
                            if budget is not None:
                                budget.record_output(chunk.text or "")
                            response_string = f"{response_string}{chunk.text}"
                            chunk.reference_chunks = (
                                list(datastore_result.info_blobs)
                                if reference_scanner is None
                                else reference_scanner.references(response_string)
                            )
                            yield chunk

                        if chunk.response_type == ResponseType.REASONING:
                            budget = current_execution_budget()
                            if budget is not None:
                                budget.record_output(chunk.reasoning_content or "")
                            # Reasoning/thinking text — pass through to SSE and
                            # accumulate separately so it can be persisted on the
                            # question without ever landing in the answer.
                            reasoning_string = (
                                f"{reasoning_string}{chunk.reasoning_content or ''}"
                            )
                            yield chunk

                        if (
                            chunk.response_type == ResponseType.FILES
                            and chunk.image is not None
                        ):
                            image_file = await self._save_generated_image(chunk.image)
                            if image_file is None:
                                continue
                            generated_files.append(image_file)
                            # The image chunk precedes the tool-call chunk that
                            # references it; the ids are attached to the tool
                            # call once the stream has ended.
                            if (
                                chunk.image.tool_call_id
                                and chunk.consultation_id is None
                            ):
                                generated_file_ids_by_call.setdefault(
                                    chunk.image.tool_call_id, []
                                ).append(image_file.id)
                            chunk.generated_file = image_file
                            yield chunk

                        if chunk.response_type == ResponseType.TOOL_CALL_DELTA:
                            # Shown while the call is written; the complete
                            # arguments are persisted from its TOOL_CALL chunk.
                            yield chunk

                        if chunk.response_type in (
                            ResponseType.TOOL_CALL,
                            ResponseType.TOOL_APPROVAL_REQUIRED,
                            ResponseType.TOOL_APPROVAL_TIMEOUT,
                        ):
                            for ref in chunk.mcp_tool_references or ():
                                if ref.id not in mcp_ref_seen:
                                    mcp_ref_seen.add(ref.id)
                                    mcp_tool_references.append(ref)
                            for step in chunk.tool_calls_metadata or ():
                                step.record(observed_steps, chunk.response_type)
                            yield chunk

                        if chunk.response_type == ResponseType.ERROR:
                            # The adapter ends a failed answer with this event
                            # instead of raising; the client needs it to tell
                            # a cut-off answer from a finished one.
                            yield chunk

                    # Get the references for the whole response
                    reference_chunks = get_references(
                        response_string=response_string,
                        info_blobs=datastore_result.no_duplicate_chunks,
                        version=version,
                        get_id_func=lambda chunk: chunk.info_blob_id,
                    )
                    # Prefer actual provider token counts, fall back to litellm estimates
                    if stream_usage and stream_usage.prompt_tokens is not None:
                        num_tokens_question = (
                            stream_usage.prompt_tokens + assistant_selector_tokens
                        )
                        input_source = "provider"
                        assert completion_model is not None
                        # The estimate is of the first request; the usage
                        # totals sum every request a tool-using turn made.
                        log_token_count_drift(
                            model_name=completion_model.name,
                            predicted=response.total_token_count,
                            actual=stream_usage.first_request_prompt_tokens,
                        )
                    else:
                        final_skill_tokens = skill_runtime.snapshot().measurement.tokens
                        base_input_tokens = (
                            stream_input_token_estimate
                            if stream_input_token_estimate is not None
                            else response.total_token_count
                            + max(
                                final_skill_tokens - initial_skill_context_tokens,
                                0,
                            )
                        )
                        num_tokens_question = (
                            base_input_tokens + assistant_selector_tokens
                        )
                        input_source = "litellm"

                    if stream_usage and stream_usage.completion_tokens is not None:
                        num_tokens_answer = stream_usage.completion_tokens
                        output_source = "provider"
                    elif stream_output_token_estimate is not None:
                        num_tokens_answer = stream_output_token_estimate
                        output_source = "litellm"
                    else:
                        assert completion_model is not None
                        num_tokens_answer = (
                            count_tokens(response_string, completion_model.name)
                            + reasoning_token_count
                        )
                        output_source = "litellm"

                    assert completion_model is not None
                    context_prompt_tokens = (
                        stream_usage.context_prompt_tokens
                        if stream_usage
                        and stream_usage.context_prompt_tokens is not None
                        else stream_context_input_token_estimate
                        if stream_context_input_token_estimate is not None
                        else num_tokens_question
                    )
                    context_completion_tokens = (
                        stream_usage.context_completion_tokens
                        if stream_usage
                        and stream_usage.context_completion_tokens is not None
                        else stream_context_output_token_estimate
                        if stream_context_output_token_estimate is not None
                        else count_tokens(response_string, completion_model.name)
                        + reasoning_token_count
                    )

                    logger.info(
                        f"[TokenUsage] assistant={assistant_id} streaming — "
                        f"input={num_tokens_question} ({input_source}), "
                        f"output={num_tokens_answer} ({output_source})"
                    )

                    skill_provenance, skill_activation = _final_skill_runtime_state()
                    tool_calls = _stored_tool_steps(observed_steps)
                    _attach_generated_file_ids(tool_calls, generated_file_ids_by_call)
                    await self.session_service.complete_question_with_answer(
                        question_id=question_id,
                        answer=response_string,
                        num_tokens_question=num_tokens_question,
                        num_tokens_answer=num_tokens_answer,
                        context_prompt_tokens=context_prompt_tokens,
                        context_completion_tokens=context_completion_tokens,
                        skill_context_tokens=skill_activation.skill_context_tokens,
                        completion_model=cast("AICompletionModel", completion_model),
                        info_blob_chunks=reference_chunks,
                        generated_files=generated_files,
                        logging_details=response.extended_logging,
                        history_revision=session.history_revision,
                        tool_calls=tool_calls if tool_calls else None,
                        consultations=list(consultations.values()) or None,
                        mcp_tool_references=filter_mcp_tool_references(
                            response_string=response_string,
                            references=mcp_tool_references,
                            version=version,
                        )
                        or None,
                        reasoning=reasoning_string or None,
                        skill_provenance=skill_provenance,
                        skill_activation=skill_activation,
                    )
                    completed = True

                    # Send token usage event to frontend
                    yield Completion(
                        text="",
                        response_type=ResponseType.TOKEN_USAGE,
                        skill_context_tokens=skill_activation.skill_context_tokens,
                        usage=TokenUsage(
                            prompt_tokens=num_tokens_question
                            + sum(
                                item.input_tokens or 0
                                for item in consultations.values()
                            ),
                            completion_tokens=num_tokens_answer
                            + sum(
                                item.output_tokens or 0
                                for item in consultations.values()
                            ),
                            context_prompt_tokens=context_prompt_tokens,
                            context_completion_tokens=context_completion_tokens,
                        ),
                    )
                finally:
                    # Close nested generators in the owning task before recording
                    # cancellation, including any MCP connection context scopes.
                    # A failure while closing must not skip the persistence below.
                    try:
                        await cast(
                            AsyncGenerator[Completion, None], response.completion
                        ).aclose()
                    except Exception:
                        logger.exception(
                            "Failed to close the completion stream",
                            extra={"question_id": str(question_id)},
                        )
                    active_delegation = owning_delegation
                    if active_delegation is not None and not completed:
                        active_delegation.budget.stopped = True
                        for item in active_delegation.consultations:
                            if item.status in {"running", "awaiting_approval"}:
                                item.status = (
                                    "timeout"
                                    if active_delegation.budget.remaining_seconds <= 0
                                    else "cancelled"
                                )
                            consultations[item.id] = ConsultationInfo.from_execution(
                                item
                            )
                    # Stream did not reach normal completion: client abort, LLM
                    # error, network drop, etc. The placeholder row already captures
                    # the user's question, so nothing streamed means there is
                    # nothing further to persist — skip the redundant UPDATE.
                    # Anything else (partial answer, reasoning, or tool calls
                    # decided before abort) must be saved via a fresh DB session
                    # because the request-scoped AsyncSession may already be torn
                    # down and `await` across GeneratorExit is fragile.
                    # A call is saved when it ran (it has its result) or was
                    # refused (denied or timed out: the person saw the refusal,
                    # its result comes later). A call still pending, awaiting
                    # approval or approved but not yet run is left out, so the
                    # stopped turn does not show it as done or failed. Only calls
                    # the model made save a turn on their own: the always-active
                    # Skill step opens every turn and is saved only with other
                    # content, so a turn stopped before any can still be retried.
                    finished = [
                        tc
                        for tc in _stored_tool_steps(observed_steps)
                        if tc.result is not None or tc.approved is False
                    ]
                    if not completed and (
                        response_string
                        or reasoning_string
                        or generated_files
                        or any(
                            not TenantModelAdapter.is_always_active_skill_step(
                                tc.tool_call_id
                            )
                            for tc in finished
                        )
                        or consultations
                        or skill_runtime.snapshot().changed
                    ):
                        from eneo.sessions.session_service import (
                            persist_partial_question_answer,
                            safe_count_tokens,
                            schedule_background_save,
                        )

                        model_name = (
                            completion_model.name
                            if completion_model is not None
                            else None
                        )
                        partial_tokens_answer = (
                            stream_usage.completion_tokens
                            if stream_usage
                            and stream_usage.completion_tokens is not None
                            else stream_output_token_estimate
                            if stream_output_token_estimate is not None
                            else safe_count_tokens(response_string, model_name)
                            + reasoning_token_count
                        )
                        skill_provenance, skill_activation = (
                            _final_skill_runtime_state()
                        )
                        _attach_generated_file_ids(finished, generated_file_ids_by_call)
                        schedule_background_save(
                            persist_partial_question_answer(
                                tenant_id=tenant_id,
                                question_id=question_id,
                                answer=response_string,
                                num_tokens_answer=partial_tokens_answer,
                                num_tokens_question=(
                                    stream_usage.prompt_tokens
                                    if stream_usage
                                    and stream_usage.prompt_tokens is not None
                                    else stream_input_token_estimate
                                ),
                                reasoning=reasoning_string or None,
                                skill_provenance=skill_provenance,
                                skill_activation=skill_activation,
                                generated_files=list(generated_files),
                                tool_calls=finished or None,
                                consultations=list(consultations.values()) or None,
                            )
                        )
                        logger.info(
                            "Scheduled partial chat answer save on stream abort: "
                            f"assistant={assistant_id} question_id={question_id} "
                            f"answer_chars={len(response_string)}"
                        )

                    # An abort leaves the completion stream suspended; closing
                    # it releases the model request and the tool connections
                    # behind it on this task.
                    with finalizing("completion stream"):
                        await aclose_if_possible(response.completion)

            async def release_unstarted() -> None:
                with finalizing("completion stream"):
                    await aclose_if_possible(response.completion)

            return OwnedAsyncGenerator(response_stream(), release=release_unstarted)
        else:
            reasoning_token_count = 0
            final_answer = ""
            final_reasoning: str | None = None
            generated_files: list[File] = []

            non_streaming_mcp_refs: list[McpToolReference] = []
            non_streaming_tool_calls: list[ToolCallInfo] = []
            if response.completion is not None:
                answer = response.completion
                if isinstance(answer, str):
                    final_answer = answer
                else:
                    reasoning_token_count = getattr(answer, "reasoning_token_count", 0)
                    # A completion can have no visible text. References and stored answers require a string.
                    final_answer = answer.text or ""
                    non_streaming_mcp_refs = (
                        getattr(answer, "mcp_tool_references", None) or []
                    )
                    non_streaming_tool_metadata = cast(
                        list[ToolCallMetadata],
                        getattr(answer, "tool_calls_metadata", None) or [],
                    )
                    non_streaming_tool_calls = [
                        ToolCallInfo.model_validate(tc, from_attributes=True)
                        for tc in non_streaming_tool_metadata
                    ]
                    final_reasoning = getattr(answer, "reasoning_content", None)
                    generated_file_ids_by_call: dict[str, list[UUID]] = {}
                    for image in cast(
                        list[GeneratedFile],
                        getattr(answer, "generated_images", None) or [],
                    ):
                        image_file = await self._save_generated_image(image)
                        if image_file is None:
                            continue
                        generated_files.append(image_file)
                        if image.tool_call_id:
                            generated_file_ids_by_call.setdefault(
                                image.tool_call_id, []
                            ).append(image_file.id)
                    _attach_generated_file_ids(
                        non_streaming_tool_calls, generated_file_ids_by_call
                    )

            non_streaming_mcp_refs = filter_mcp_tool_references(
                response_string=final_answer,
                references=non_streaming_mcp_refs,
                version=version,
            )

            reference_chunks = get_references(
                response_string=final_answer,
                info_blobs=datastore_result.no_duplicate_chunks,
                version=version,
                get_id_func=lambda chunk: chunk.info_blob_id,
            )
            # Prefer actual provider token counts, fall back to litellm estimates
            if response.usage and response.usage.prompt_tokens is not None:
                num_tokens_question = (
                    response.usage.prompt_tokens + assistant_selector_tokens
                )
                input_source = "provider"
            else:
                num_tokens_question = (
                    response.total_token_count + assistant_selector_tokens
                )
                input_source = "litellm"

            if response.usage and response.usage.completion_tokens is not None:
                num_tokens_answer = response.usage.completion_tokens
                output_source = "provider"
            elif (
                output_token_estimate := getattr(
                    response.completion,
                    "output_token_estimate",
                    None,
                )
            ) is not None:
                num_tokens_answer = output_token_estimate
                output_source = "litellm"
            else:
                assert completion_model is not None
                num_tokens_answer = (
                    count_tokens(final_answer, completion_model.name)
                    + reasoning_token_count
                )
                output_source = "litellm"

            assert completion_model is not None
            context_input_token_estimate = getattr(
                response.completion,
                "context_input_token_estimate",
                None,
            )
            context_output_token_estimate = getattr(
                response.completion,
                "context_output_token_estimate",
                None,
            )
            context_prompt_tokens = (
                response.usage.context_prompt_tokens
                if response.usage and response.usage.context_prompt_tokens is not None
                else context_input_token_estimate
                if context_input_token_estimate is not None
                else num_tokens_question
            )
            context_completion_tokens = (
                response.usage.context_completion_tokens
                if response.usage
                and response.usage.context_completion_tokens is not None
                else context_output_token_estimate
                if context_output_token_estimate is not None
                else count_tokens(final_answer, completion_model.name)
                + reasoning_token_count
            )

            logger.info(
                f"[TokenUsage] assistant={assistant_id} non-streaming — "
                f"input={num_tokens_question} ({input_source}), "
                f"output={num_tokens_answer} ({output_source})"
            )

            skill_provenance, skill_activation = _final_skill_runtime_state()
            await self.session_service.complete_question_with_answer(
                question_id=question_id,
                answer=final_answer,
                num_tokens_question=num_tokens_question,
                num_tokens_answer=num_tokens_answer,
                context_prompt_tokens=context_prompt_tokens,
                context_completion_tokens=context_completion_tokens,
                skill_context_tokens=skill_activation.skill_context_tokens,
                generated_files=generated_files,
                completion_model=cast("AICompletionModel", completion_model),
                info_blob_chunks=reference_chunks,
                logging_details=response.extended_logging,
                history_revision=session.history_revision,
                tool_calls=non_streaming_tool_calls or None,
                consultations=[
                    ConsultationInfo.from_execution(item)
                    for item in (
                        response.completion.consultations or []
                        if isinstance(response.completion, Completion)
                        else []
                    )
                ]
                or None,
                mcp_tool_references=non_streaming_mcp_refs or None,
                reasoning=final_reasoning,
                skill_provenance=skill_provenance,
                skill_activation=skill_activation,
            )

            return NonStreamingAnswer(
                text=final_answer, generated_files=tuple(generated_files)
            )

    async def _build_completion_file_inputs(
        self,
        files: list["File"],
        session: "SessionInDB",
        assistant: "Assistant",
        completion_model: Optional["CompletionModel"],
    ) -> AssistantCompletionFileInputs:
        """Build the file lists passed to the completion layer.

        Persistent attachments stay on ``assistant.attachments``. Rendered
        document images are a completion-side concern only: they are added to
        the message and prompt file inputs when the effective model has vision,
        but they are never persisted on the question or assistant.
        """
        if completion_model is None or not completion_model.vision:
            return AssistantCompletionFileInputs(
                completion_message_files=files,
                completion_prompt_files=assistant.attachments,
            )

        completion_prompt_files = await self._completion_prompt_files_for_model(
            persistent_attachments=assistant.attachments,
            completion_model=completion_model,
            url_only_ids=assistant.url_only_attachment_ids(completion_model),
        )

        await self._attach_history_derivatives(
            session=session, inline_file_text=assistant.inline_file_text
        )

        # A URL-only document reaches the model as a signed URL: its extracted
        # text is skipped by the context builder, so its rendered page images
        # must be skipped here too — otherwise the images alone defeat the
        # toggle's purpose of keeping large documents out of the context
        # window. Persistent attachments got the same treatment above via
        # their per-file mode.
        completion_message_files = await self.file_service.with_derived_images(files)
        url_only = url_only_file_ids(files, assistant.inline_file_text)
        if url_only:
            completion_message_files = [
                f for f in completion_message_files if f.parent_file_id not in url_only
            ]

        return AssistantCompletionFileInputs(
            completion_message_files=completion_message_files,
            completion_prompt_files=completion_prompt_files,
        )

    async def _attach_history_derivatives(
        self, session: "SessionInDB", inline_file_text: bool = True
    ) -> None:
        """Re-attach derived images to history messages for replay.

        Derived images are not persisted on questions, so each ask rebuilds
        them in memory from the parent files referenced by the history.
        URL-only parents are skipped: history replay surfaces them as signed
        URLs (their text is skipped too), so their rendered images must not
        ride along either.
        """
        parents = [
            file
            for question in session.questions
            for file in question.files
            if file.file_type == FileType.TEXT
        ]
        parent_ids = {file.id for file in parents} - url_only_file_ids(
            parents, inline_file_text
        )
        if not parent_ids:
            return

        derived = await self.file_service.get_derived_images(
            parent_ids=list(parent_ids)
        )
        if not derived:
            return

        by_parent: dict[UUID, list["File"]] = defaultdict(list)
        for image in derived:
            if image.parent_file_id is not None:
                by_parent[image.parent_file_id].append(image)

        for question in session.questions:
            present = {file.id for file in question.files}
            additions = [
                image
                for file in question.files
                if file.file_type == FileType.TEXT
                for image in by_parent.get(file.id, [])
                if image.id not in present
            ]
            if additions:
                question.files = list(question.files) + additions

    async def _check_assistant_models(self, assistant: "Assistant", space: "Space"):
        if assistant.completion_model is None:
            raise BadRequestException("Assistant has no completion model configured.")

        if not assistant.completion_model.can_access:
            raise UnauthorizedException(
                "Completion model is inaccessible, please contact your administrator"
            )
        elif not space.is_completion_model_in_space(assistant.completion_model.id):
            raise BadRequestException(
                f"Completion Model {assistant.completion_model.nickname} is not in space."
            )

        for item in assistant.collections + assistant.websites:
            if not space.is_embedding_model_in_space(item.embedding_model.id):
                raise BadRequestException(
                    f"Embedding Model {item.embedding_model.name} is not in space."
                )

    async def _space_for_turn(
        self, assistant_id: UUID, tool_assistant_id: UUID | None = None
    ) -> "Space":
        widget = self.user.active_widget
        if widget is not None:
            return await self.space_repo.get_widget_package_space(
                widget.space_id,
                widget.target_id,
                include_specialists=widget.allow_specialists,
            )
        return await self.space_repo.get_space_by_assistant(
            assistant_id=assistant_id, tool_assistant_id=tool_assistant_id
        )

    async def _prepare_turn(
        self,
        question: str,
        assistant_id: UUID,
        file_ids: list[UUID] | None = None,
        tool_assistant_id: UUID | None = None,
        disabled_mcp_server_ids: list[UUID] | None = None,
        disabled_capabilities: list[CapabilityPurpose] | None = None,
        session_id: UUID | None = None,
        specialist_of: AssistantDelegationPlan | None = None,
        space: "Space | None" = None,
        flow_draft_editing_allowed: bool | None = None,
        flow_sketch_enabled: bool = False,
    ) -> _PreparedAssistantTurn:
        """Resolve the ordinary ask policy without creating conversation rows."""
        # PRD §6 "Critical tests #2": defense-in-depth — never run a Help
        # Assistant via the normal ask path. Both ``POST /assistants/{id}/sessions/``
        # and ``POST /assistants/{id}/sessions/{session_id}/`` flow through
        # here, so guarding this method covers both router entry points and
        # short-circuits before any session row is created.
        await assert_not_helper_assistant(
            assistant_id=assistant_id,
            role_repo=self.org_space_assistant_role_repo,
            history_repo=self.help_assistant_assignment_history_repo,
        )
        if tool_assistant_id is not None:
            await assert_not_helper_assistant(
                assistant_id=tool_assistant_id,
                role_repo=self.org_space_assistant_role_repo,
                history_repo=self.help_assistant_assignment_history_repo,
            )

        if space is None:
            space = await self._space_for_turn(assistant_id, tool_assistant_id)
        active_assistant = space.get_assistant(assistant_id=assistant_id)
        authoring_chat = None
        if active_assistant.hidden:
            # A hidden assistant answers only in the flow authoring chat it was
            # made for, continued by the person the chat belongs to.
            if session_id is None or tool_assistant_id is not None:
                raise NotFoundException("Assistant not found.")
            authoring_chat = await self._authoring_chat_binding(
                session_id=session_id, assistant_id=assistant_id
            )
            # A question sent in Ask stays in Ask if another tab switched to
            # Edit. Only the server binding can grant access to editing tools.
            if flow_draft_editing_allowed is False:
                authoring_chat = replace(authoring_chat, editing=False)
        if tool_assistant_id is not None and any(
            assistant.id == tool_assistant_id and assistant.hidden
            for assistant in space.assistants
        ):
            # Nor does a hidden assistant answer as another assistant's tool.
            raise NotFoundException("Assistant not found.")
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        # A consultation is reached through the current parent in this space.
        # A direct ask continues to require access to the target itself.
        access_target = active_assistant
        if specialist_of is not None:
            access_target = space.get_assistant(specialist_of.orchestrator_id)
            if (
                space.id != specialist_of.space_id
                or assistant_id not in access_target.specialist_ids
                or not actor.can_consult_specialist(
                    active_assistant, include_drafts=specialist_of.include_drafts
                )
            ):
                raise UnauthorizedException("Specialist is unavailable.")

        is_personal_default = (
            space.is_personal()
            and space.default_assistant is not None
            and active_assistant.id == space.default_assistant.id
        )
        can_use = (
            actor.can_read_default_assistant()
            if space.is_personal() and access_target is space.default_assistant
            else actor.can_read_assistant(assistant=access_target)
        )
        if not can_use:
            raise UnauthorizedException(
                "You do not have permission to use this assistant.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "ask",
                    "auth_layer": "domain_policy",
                },
            )

        if tool_assistant_id is not None:
            tool_assistant = space.get_assistant(assistant_id=tool_assistant_id)
            if tool_assistant_id not in [
                assistant.id for assistant in active_assistant.tool_assistants
            ]:
                raise BadRequestException()

            assistant_to_ask = tool_assistant
        else:
            assistant_to_ask = active_assistant

        # A package snapshot carries metadata for its siblings' files. Materialize
        # only this authorized specialist while checking its context window.
        if specialist_of is not None or self.user.active_widget is not None:
            assistant_to_ask = await self._with_attachment_content(assistant_to_ask)

        cleaned_question = clean_eneo_tag(question)
        files = await self.file_service.get_files_by_ids(file_ids=file_ids or [])
        require_requested_files(file_ids or [], files)

        # Personal assistant governance runtime enforcement.
        # Resolve before creating a session/question placeholder so invalid
        # policy states fail without leaving empty conversation history behind.
        completion_model_override: "CompletionModel | None" = None
        mcp_servers_override: "list[MCPServer] | None" = None
        prompt_override: str | None = None
        model_kwargs_override: ModelKwargs | None = None
        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant_to_ask
        )
        if effective_config is not None:
            if effective_config.models_enforced:
                # Same resolution preflight uses, so the projected and actual
                # models can't diverge. None here means the whitelist is empty.
                resolved_model = select_effective_completion_model(
                    current_model=assistant_to_ask.completion_model,
                    effective_config=effective_config,
                )
                if resolved_model is None:
                    raise BadRequestException(
                        "Personal assistant governance policy has no allowed models — "
                        "contact admin",
                    )
                # Only override when the policy steered away from the assistant's
                # own (stale) model; otherwise leave it untouched.
                if resolved_model is not assistant_to_ask.completion_model:
                    completion_model_override = resolved_model  # type: ignore[assignment]

            if effective_config.mcp_enforced:
                # GRANT semantics: the policy provides its allowed MCP servers to
                # the personal assistant directly. The user does not attach them
                # on the assistant (the entity's own mcp_servers stay empty), so
                # we hand the policy set straight to the completion call rather
                # than intersecting with assistant_to_ask.mcp_servers.
                mcp_servers_override = list(effective_config.available_mcp_servers)

            if (
                effective_config.prompt_enforced
                and effective_config.enforced_prompt_text
            ):
                prompt_override = effective_config.enforced_prompt_text

            # The file policy replaces the entity's own flag for this request
            # only (nothing below persists the assistant). Every downstream
            # reader — the fit gate, derived-image pruning, the files tool
            # gate and the completion call — takes it from the entity, so one
            # assignment here keeps them all consistent with preflight.
            assistant_to_ask.inline_file_text = select_effective_inline_file_text(
                assistant_to_ask.inline_file_text, effective_config
            )

            if effective_config.reasoning_policy_configured:
                selected_model = (
                    completion_model_override or assistant_to_ask.completion_model
                )
                if selected_model is not None:
                    effective_reasoning_effort = select_effective_reasoning_effort(
                        selected_model=selected_model,
                        stored_effort=(
                            assistant_to_ask.completion_model_kwargs.reasoning_effort
                        ),
                        effective_config=effective_config,
                    )
                    # The stored settings as sent to the selected model, with
                    # the policy's effort.
                    model_kwargs_override = assistant_to_ask.request_model_kwargs(
                        selected_model,
                        reasoning_effort=effective_reasoning_effort,
                    )

        # Space checks run after policy resolution so a personal default
        # assistant with no stored model is judged on the model it will use.
        space.can_ask_assistant(
            assistant=active_assistant,
            completion_model=(
                completion_model_override
                if assistant_to_ask is active_assistant
                else None
            ),
        )
        effective_completion_model = (
            completion_model_override or assistant_to_ask.completion_model
        )
        if effective_completion_model is None:
            raise BadRequestException(
                "No completion model configured for this conversation.",
            )
        # Request-scoped like the policy override above: a model that cannot
        # call tools cannot open a file reference, so inline the text instead.
        assistant_to_ask.inline_file_text = inline_file_text_for_model(
            assistant_to_ask.inline_file_text, effective_completion_model
        )

        skill_plan = await self._create_skill_turn_plan(
            assistant=assistant_to_ask,
            effective_config=effective_config,
            space_is_personal=space.is_personal(),
            model=effective_completion_model,
        )
        model_route = effective_completion_model.get_model_route()
        skill_runtime = skill_plan.to_activation_runtime(
            selected_model_route=model_route,
            max_input_tokens=effective_completion_model.max_input_tokens,
            supports_tool_calling=effective_completion_model.supports_tool_calling,
        )
        initial_skill_snapshot = skill_runtime.snapshot()
        skill_composition = SkillComposition(
            prompt=skill_runtime.prompt,
            provenance=skill_plan.active_provenance(initial_skill_snapshot),
        )
        if skill_runtime.prompt != skill_plan.base_instructions:
            prompt_override = skill_runtime.prompt
        skill_activation = skill_plan.activation_evidence(
            selected_model_id=effective_completion_model.id,
            selected_model_route=model_route,
            snapshot=initial_skill_snapshot,
        )

        # Per-request MCP opt-out from the composer toolbar: narrow whatever set
        # is effective (policy-granted servers above, or the assistant's own) by
        # the servers the user switched off for this message. Narrowing only — it
        # can never enable a server that isn't already active.
        disabled_ids = set(disabled_mcp_server_ids or [])
        if disabled_ids:
            base_mcp_servers = (
                mcp_servers_override
                if mcp_servers_override is not None
                else list(assistant_to_ask.mcp_servers)
            )
            mcp_servers_override = [
                server for server in base_mcp_servers if server.id not in disabled_ids
            ]

        # Resolve stored purposes independently of provider attachments. User group
        # routing, permissions, classification, tool calling and opt-outs are
        # checked for this turn without modifying saved selections.
        capability_base = (
            mcp_servers_override
            if mcp_servers_override is not None
            else list(assistant_to_ask.mcp_servers)
        )
        # Provider IDs never grant a capability, including old attachments
        # after a purpose edit. A general server that the space no longer has,
        # or whose classification has dropped below the space's, is skipped
        # this turn rather than called.
        in_space = self._space_membership(space, effective_config)
        mcp_servers_override = general_servers_for_space(
            capability_base, space.security_classification, in_space=in_space
        )
        capability_mcp_servers: list["MCPServer"] = []
        requested_capabilities = self._requested_capabilities(
            assistant=assistant_to_ask, space=space, effective_config=effective_config
        )
        requested_capabilities -= set(disabled_capabilities or [])
        if requested_capabilities:
            resolution = await resolve_capability_servers(
                self.repo.session,
                self.user.tenant_id,
                capability_base,
                requested_capabilities=sorted(requested_capabilities),
                supports_tool_calling=effective_completion_model.supports_tool_calling,
                user_group_ids=self.user.user_groups_ids,
                allowed_purposes=self._allowed_capability_purposes(),
                space_security_classification=space.security_classification,
                in_space=in_space,
            )
            mcp_servers_override = resolution.general_servers
            capability_mcp_servers = [
                await self._with_builtin_provider_token(
                    server, assistant_id=assistant_to_ask.id
                )
                for server in resolution.capability_servers
                if self.user.active_widget is None
                or not is_builtin_provider(server.http_auth_type)
            ]

        validate_baseline = bool(skill_composition.provenance) or bool(
            effective_config is not None
            and (effective_config.models_enforced or effective_config.prompt_enforced)
        )
        widget_prompt_tokens = 0
        if self.user.active_widget is not None:
            # Use the assistant’s current tools within the organisation’s widget policy.
            mcp_servers_override = self.user.active_widget.reachable_servers(
                mcp_servers_override
            )
            widget_prompt_tokens = await self._inline_attachments_for_visitor(
                assistant_to_ask,
                effective_completion_model,
                skill_composition.prompt,
                files=files,
                validate_persistent_baseline=validate_baseline,
            )
        else:
            await self._assert_message_attachments_fit(
                assistant=assistant_to_ask,
                model=effective_completion_model,
                prompt_text=skill_composition.prompt,
                files=files,
                validate_persistent_baseline=validate_baseline,
            )

        return _PreparedAssistantTurn(
            active_assistant=active_assistant,
            assistant_to_ask=assistant_to_ask,
            space=space,
            files=files,
            cleaned_question=cleaned_question,
            effective_completion_model=effective_completion_model,
            completion_model_override=completion_model_override,
            model_kwargs_override=model_kwargs_override,
            mcp_servers_override=mcp_servers_override,
            capability_mcp_servers=capability_mcp_servers,
            prompt_override=prompt_override,
            skill_plan=skill_plan,
            skill_runtime=skill_runtime,
            skill_composition=skill_composition,
            skill_activation=skill_activation,
            model_route=model_route,
            initial_skill_context_tokens=initial_skill_snapshot.measurement.tokens,
            specialist_of_id=specialist_of.orchestrator_id if specialist_of else None,
            widget_prompt_tokens=widget_prompt_tokens,
            is_personal_default=is_personal_default,
            authoring_chat=authoring_chat,
            flow_sketch_enabled=flow_sketch_enabled,
        )

    async def _authoring_chat_binding(
        self, *, session_id: UUID, assistant_id: UUID
    ) -> "AuthoringChatBinding":
        """Resolve this turn's flow state after the binding's access checks."""
        from dependency_injector import providers

        from eneo.flows.application.flow_authoring_chat import authoring_chat_binding
        from eneo.main.container.container_overrides import override_user
        from eneo.main.container.request_container import request_container

        container = request_container(session=providers.Object(self.repo.session))
        override_user(container=container, user=self.user)
        return await authoring_chat_binding(
            container, session_id=session_id, assistant_id=assistant_id
        )

    async def _prepare_execution_resources(
        self,
        prepared: _PreparedAssistantTurn,
        session: "SessionInDB",
    ) -> _AssistantTurnResources:
        """Resolve local tool scopes and provider settings before execution."""
        assistant_to_ask = prepared.assistant_to_ask
        space = prepared.space
        files = prepared.files
        cleaned_question = prepared.cleaned_question
        effective_completion_model = prepared.effective_completion_model
        mcp_servers_override = prepared.mcp_servers_override
        capability_mcp_servers = prepared.capability_mcp_servers
        is_personal_default = prepared.is_personal_default

        # Internal (loopback) MCP servers are scoped by one short-lived token
        # per completion, minted only when some server actually attaches.
        scoped_token: str | None = None

        # The files server points spreadsheets at the table tools when the
        # file-analysis provider is attached to this turn.
        table_tools_attached = any(
            server.purpose == "file_analysis" for server in capability_mcp_servers
        )

        def mint_scoped_token() -> str:
            nonlocal scoped_token
            if scoped_token is None:
                scoped_token = self.auth_service.create_scoped_mcp_token(
                    self.user,
                    assistant_id=assistant_to_ask.id,
                    # The flows tools find their flow through the chat.
                    session_id=session.id if prepared.authoring_chat else None,
                    table_tools=table_tools_attached,
                    widget_orchestrator_id=prepared.specialist_of_id,
                    derived_from=self.user.credential,
                )
            return scoped_token

        history_files = [
            file
            for _question in session.questions
            for file in [*_question.files, *_question.generated_files]
        ]
        # Persistent attachments marked "open with tool" are URL-only, so the
        # files server must attach for them exactly as for URL-only uploads.
        url_only_attachment_ids = assistant_to_ask.url_only_attachment_ids(
            effective_completion_model
        )
        url_only_attachments = [
            file
            for file in assistant_to_ask.attachments
            if file.id in url_only_attachment_ids
        ]
        referenceable_files = [*files, *history_files, *url_only_attachments]
        internal_mcp = resolve_internal_mcp_availability(
            assistant=assistant_to_ask,
            completion_model=effective_completion_model,
            conversation_files=referenceable_files,
        )

        # Tool-mode knowledge: attach an ephemeral loopback MCP server whose
        # search tool covers this assistant's knowledge. Models without tool
        # calling never get a server and fall back to legacy
        # retrieve-and-inject inside Assistant.ask.
        knowledge_mcp_server = None
        # Preserve the authenticated principal, including a visitor's widget scope.
        if internal_mcp.knowledge:
            knowledge_mcp_server = await build_knowledge_mcp_server(
                token=mint_scoped_token(),
                tenant_id=self.user.tenant_id,
                source_labels=assistant_to_ask.knowledge_source_labels(),
            )

        # A flow authoring chat edits its flow through the loopback flows
        # tools; a model without tool calling only talks about it.
        flows_mcp_server = None
        if (
            prepared.authoring_chat is not None
            and prepared.effective_completion_model.supports_tool_calling
        ):
            from eneo.internal_mcp.flows import build_flows_mcp_server

            flows_mcp_server = await build_flows_mcp_server(
                token=mint_scoped_token(),
                tenant_id=self.user.tenant_id,
                binding=prepared.authoring_chat,
                sketch_enabled=prepared.flow_sketch_enabled,
            )

        # Referenced attachments: whenever signed reference URLs render in the
        # prompt, attach the loopback files server so the model always has at
        # least one tool that can read them (URL-only files depend on it; for
        # inlined files it still pages into text the window truncated).
        # External servers coexist; tool descriptions steer the choice.
        files_mcp_server = None
        # Visitors own no files, so they never get the files tool.
        if internal_mcp.files and self.user.active_widget is None:
            seen_labels: set[str] = set()
            attachment_labels: list[str] = []
            for file in referenceable_files:
                if file.id not in internal_mcp.referenced_file_ids:
                    continue
                if file.name in seen_labels:
                    continue
                seen_labels.add(file.name)
                attachment_labels.append(file.name)
            files_mcp_server = await build_files_mcp_server(
                token=mint_scoped_token(),
                tenant_id=self.user.tenant_id,
                attachment_labels=attachment_labels,
                table_tools=table_tools_attached,
            )
            logger.info(
                "[FILES] assistant=%s files tool attached "
                "(%d referenced attachments, %d url-only)",
                assistant_to_ask.id,
                len(internal_mcp.referenced_file_ids),
                len(internal_mcp.url_only_file_ids),
            )
        logger.info(
            "[RAG] assistant=%s knowledge_mode=%s "
            "collections=%d websites=%d integrations=%d "
            "model_supports_tools=%s -> %s",
            assistant_to_ask.id,
            assistant_to_ask.knowledge_mode.value,
            len(assistant_to_ask.collections),
            len(assistant_to_ask.websites),
            len(assistant_to_ask.integration_knowledge_list),
            effective_completion_model.supports_tool_calling,
            "knowledge tool attached"
            if knowledge_mcp_server is not None
            else (
                "legacy inject retrieval"
                if assistant_to_ask.has_knowledge()
                else "no knowledge"
            ),
        )

        # Servers built into Eneo expose the running runtime's tool catalog,
        # not the snapshot the admin last synced; the admin's per-tool
        # decisions are kept. Other servers pass through untouched.
        if any(
            is_bundled_server(getattr(server, "http_auth_type", None))
            for server in mcp_servers_override
        ):
            mcp_servers_override = [
                await with_live_bundled_tools(server, self._catalog_audit)
                for server in mcp_servers_override
            ]
        capability_mcp_servers = [
            await with_live_bundled_tools(server, self._catalog_audit)
            for server in capability_mcp_servers
        ]
        # The organisation's document template reaches the file-creation
        # provider as a signed link minted for this turn.
        document_template = None
        db_session = getattr(self.repo, "session", None)
        if db_session is not None and any(
            server.purpose == "file_creation" for server in capability_mcp_servers
        ):
            from eneo.document_templates.service import resolve_document_template

            document_template = await resolve_document_template(
                db_session,
                tenant_id=self.user.tenant_id,
                assistant_id=assistant_to_ask.id,
                choice=assistant_to_ask.document_template,
            )

        # The assistant's reranker, checked against the space at ask time. The
        # personal assistant is governed and has no choice yet (#1035, B4).
        rerank = None
        if self.rerank_service is not None and not is_personal_default:
            rerank = await self.rerank_service.spec_for_model(
                assistant_to_ask.rerank_model_id,
                query=cleaned_question,
                security_classification=space.security_classification,
            )

        return _AssistantTurnResources(
            knowledge=knowledge_mcp_server,
            files=files_mcp_server,
            flows=flows_mcp_server,
            document_template=document_template,
            rerank=rerank,
            mcp_servers=mcp_servers_override,
            capabilities=capability_mcp_servers,
        )

    async def _execute_turn(
        self,
        prepared: _PreparedAssistantTurn,
        session: "SessionInDB",
        completion_file_inputs: AssistantCompletionFileInputs,
        *,
        stream: bool,
        version: int,
        require_tool_approval: bool,
        allow_questions: bool = False,
        num_chunks_override: int | None = None,
        prompt_addendum: str | None = None,
        question_may_contain_uploads: bool = False,
        ambient: AmbientContext | None = None,
    ) -> tuple["CompletionModelResponse", "DatastoreResult"]:
        """Execute with short preparation reads when no caller transaction exists."""
        db_session = self.repo.session
        async with nullcontext() if db_session.in_transaction() else db_session.begin():
            resources = await self._prepare_execution_resources(prepared, session)
        response, datastore_result = await prepared.assistant_to_ask.ask(
            question=prepared.cleaned_question,
            question_may_contain_uploads=question_may_contain_uploads,
            completion_service=self.completion_service,
            references_service=self.references_service,
            rerank=resources.rerank,
            session=session,
            files=completion_file_inputs.completion_message_files,
            stream=stream,
            version=version,
            num_chunks_override=num_chunks_override,
            capability_mcp_servers=resources.capabilities,
            document_template=resources.document_template,
            require_tool_approval=require_tool_approval,
            allow_questions=allow_questions,
            completion_model_override=prepared.completion_model_override,
            model_kwargs_override=prepared.model_kwargs_override,
            mcp_servers_override=resources.mcp_servers,
            prompt_override=prepared.prompt_override,
            prompt_addendum=prompt_addendum,
            completion_prompt_files=completion_file_inputs.completion_prompt_files,
            skill_runtime=prepared.skill_runtime,
            knowledge_mcp_server=resources.knowledge,
            internal_mcp_servers=[
                server
                for server in (resources.files, resources.flows)
                if server is not None
            ],
            ambient=ambient,
        )

        return response, datastore_result

    async def _require_delegation_reranker(self, turn: _PreparedAssistantTurn) -> None:
        model_id = turn.assistant_to_ask.rerank_model_id
        if model_id is not None and (
            self.rerank_service is None
            or not await self.rerank_service.selectable(
                model_id, turn.space.security_classification
            )
        ):
            raise UnauthorizedException(
                "The configured reranker is no longer eligible."
            )

    async def _resolve_delegation_candidates(
        self,
        *,
        plan: AssistantDelegationPlan,
        prepared: _PreparedAssistantTurn,
        disabled_mcp_server_ids: list[UUID] | None,
        disabled_capabilities: list[CapabilityPurpose] | None,
    ) -> _ResolvedDelegation:
        """Bind the specialists this caller may consult, before any history write.

        A member the caller cannot use (for example an unpublished assistant
        for a viewer) is left out rather than failing the whole question: its
        name is never offered to the model, and the orchestrator learns only
        that some configured expertise is unavailable.
        """
        if (
            prepared.space.id != plan.space_id
            or prepared.active_assistant.id != plan.orchestrator_id
            or not prepared.effective_completion_model.supports_tool_calling
        ):
            raise BadRequestException("Invalid orchestration configuration.")

        policies = {plan.orchestrator_id: prepared.provider_policy()}
        candidates: list[AssistantCandidate] = []
        unavailable = 0
        question_tokens = current_widget_question_tokens()
        if self.user.active_widget is not None and question_tokens is None:
            question_tokens = WidgetQuestionTokens(
                get_settings().widget_question_token_limit
            )
        for candidate in plan.candidates:
            try:
                child = await self._prepare_turn(
                    question="",
                    assistant_id=candidate.id,
                    space=prepared.space,
                    specialist_of=plan,
                    disabled_mcp_server_ids=disabled_mcp_server_ids,
                    disabled_capabilities=disabled_capabilities,
                )
                if question_tokens is not None and not question_tokens.can_consult(
                    parent_prompt=prepared.widget_prompt_tokens,
                    specialist_prompt=child.widget_prompt_tokens,
                ):
                    unavailable += 1
                    continue
                await self._require_delegation_reranker(child)
            except _UNAVAILABLE_CANDIDATE as exc:
                # A member the caller may not use, or one whose own model,
                # knowledge or classification is not usable right now, is left
                # out; the orchestrator learns only the count. The root's own
                # configuration was already validated above.
                logger.info(
                    "Specialist left out of orchestration: %s",
                    type(exc).__name__,
                    extra={"assistant_id": str(candidate.id)},
                )
                unavailable += 1
                continue
            if child.space.id != plan.space_id:
                raise UnauthorizedException("Specialist is outside this space.")
            policies[candidate.id] = child.provider_policy()
            candidates.append(candidate)
        if not candidates:
            raise BadRequestException(
                "None of this assistant's specialists are available to you.",
                code="no_available_specialists",
            )
        return _ResolvedDelegation(
            plan=replace(plan, candidates=tuple(candidates)),
            policies=policies,
            unavailable_candidates=unavailable,
        )

    async def _authorize_delegation_principal(self, assistant_id: UUID) -> None:
        if self.user.active_widget is not None:
            if self.widget_authentication is None:
                raise UnauthorizedException("Widget authentication is unavailable.")
            try:
                visitor = await self.widget_authentication.revalidate_execution_scope(
                    self.user.active_widget, assistant_id=assistant_id
                )
            except WidgetPublicError as exc:
                raise UnauthorizedException("Widget is no longer available.") from exc
            if (
                visitor.active_widget is None
                or not visitor.active_widget.allow_specialists
                or visitor.active_widget.allow_external_tools
                != self.user.active_widget.allow_external_tools
                or visitor.tenant.security_enabled != self.user.tenant.security_enabled
            ):
                raise UnauthorizedException("The widget policy has changed.")
            return
        current_user = await UsersRepository(
            self.repo.session
        ).get_user_by_id_and_tenant_id(self.user.id, self.user.tenant_id)
        if (
            current_user is None
            or not current_user.is_active
            or current_user.state != UserState.ACTIVE
            or current_user.credential_version != self.user.credential_version
            or current_user.permissions != self.user.permissions
            or current_user.user_groups_ids != self.user.user_groups_ids
            or current_user.tenant.security_enabled != self.user.tenant.security_enabled
        ):
            raise UnauthorizedException("The user session is no longer eligible.")

    async def _create_delegation(
        self,
        *,
        plan: AssistantDelegationPlan,
        prepared: _PreparedAssistantTurn,
        session: "SessionInDB",
        version: int,
        require_tool_approval: bool,
        disabled_mcp_server_ids: list[UUID] | None,
        disabled_capabilities: list[CapabilityPurpose] | None,
        resolved: _ResolvedDelegation | None = None,
        visitor_retrieval_chunks: int | None = None,
    ) -> AssistantDelegation:
        if resolved is None:
            resolved = await self._resolve_delegation_candidates(
                plan=plan,
                prepared=prepared,
                disabled_mcp_server_ids=disabled_mcp_server_ids,
                disabled_capabilities=disabled_capabilities,
            )
        plan = resolved.plan
        policies = resolved.policies

        async def authorize(assistant_id: UUID) -> None:
            if assistant_id not in policies:
                raise UnauthorizedException("Specialist is unavailable.")
            # Widget requests may own an outer transaction for zero retention.
            db = self.repo.session
            async with nullcontext() if db.in_transaction() else db.begin():
                await self._authorize_delegation_principal(assistant_id)
                try:
                    current_space = await self._space_for_turn(assistant_id)
                    orchestrator = current_space.get_assistant(plan.orchestrator_id)
                except NotFoundException as exc:
                    raise UnauthorizedException(
                        "The orchestrating assistant is no longer available."
                    ) from exc
                actor = self.actor_manager.get_space_actor_from_space(current_space)
                is_personal_default = (
                    current_space.is_personal()
                    and current_space.default_assistant is not None
                    and orchestrator.id == current_space.default_assistant.id
                )
                can_use = (
                    actor.can_read_default_assistant()
                    if is_personal_default
                    else actor.can_read_assistant(orchestrator)
                )
                if (
                    current_space.id != plan.space_id
                    or not can_use
                    or (plan.include_drafts and not actor.can_test_draft_specialists())
                    or (
                        assistant_id != plan.orchestrator_id
                        and assistant_id not in orchestrator.specialist_ids
                    )
                ):
                    raise UnauthorizedException(
                        "The assistant's specialists are no longer eligible."
                    )
                fresh = await self._prepare_turn(
                    question="",
                    assistant_id=assistant_id,
                    space=current_space,
                    specialist_of=plan
                    if assistant_id != plan.orchestrator_id
                    else None,
                    disabled_mcp_server_ids=disabled_mcp_server_ids,
                    disabled_capabilities=disabled_capabilities,
                )
                await self._require_delegation_reranker(fresh)
                if (
                    fresh.space.id != plan.space_id
                    or fresh.provider_policy() != policies[assistant_id]
                ):
                    raise UnauthorizedException(
                        "Assistant configuration changed; start a new turn."
                    )

        parent_may_contain_uploads = bool(
            prepared.files
        ) or history_may_contain_uploads(session.questions)

        async def execute(
            request: ConsultationRequest,
        ) -> AsyncGenerator[Completion, None]:
            # The parent owns history and approvals. The specialist receives
            # only its focused question and explicitly delegated attachments.
            child_session = session.model_copy(update={"questions": []})
            db = self.repo.session
            async with nullcontext() if db.in_transaction() else db.begin():
                child = await self._prepare_turn(
                    question=request.question,
                    assistant_id=request.assistant_id,
                    specialist_of=plan,
                    file_ids=request.attachment_ids,
                    disabled_mcp_server_ids=disabled_mcp_server_ids,
                    disabled_capabilities=disabled_capabilities,
                )
                inputs = await self._build_completion_file_inputs(
                    files=child.files,
                    session=child_session,
                    assistant=child.assistant_to_ask,
                    completion_model=child.effective_completion_model,
                )
            yield Completion(execution_model_id=child.effective_completion_model.id)
            result, knowledge = await self._execute_turn(
                child,
                child_session,
                inputs,
                question_may_contain_uploads=parent_may_contain_uploads,
                num_chunks_override=visitor_retrieval_chunks,
                stream=True,
                version=version,
                require_tool_approval=require_tool_approval,
            )
            child_stream = cast(AsyncGenerator[Completion, None], result.completion)
            async with aclosing(child_stream):
                if knowledge.chunks:
                    references = [
                        McpToolReference(
                            id=_injected_blob_reference_id(blob.id),
                            tool_call_id=None,
                            mcp_tool_name=None,
                            uri=f"eneo://info-blob/{blob.id}",
                            mime_type="text/plain",
                            content="\n\n".join(
                                chunk.text
                                for chunk in knowledge.chunks
                                if chunk.info_blob_id == blob.id
                            ),
                            meta={
                                "title": blob.title,
                                "info_blob_id": str(blob.id),
                                **({"url": blob.url} if blob.url else {}),
                            },
                            order=index,
                        )
                        for index, blob in enumerate(knowledge.info_blobs)
                    ]
                    yield Completion(
                        response_type=ResponseType.TOOL_CALL,
                        tool_calls_metadata=[
                            ToolCallMetadata(
                                server_name="knowledge",
                                upload_free_reference_ids=tuple(
                                    ref.id for ref in references
                                ),
                                tool_name="retrieve",
                                # The model-written query already lives on the consultation.
                                # This shareable step contains only configured knowledge.
                                arguments={"mode": "inject"},
                                result_status="succeeded",
                                is_internal=True,
                                result="\n\n".join(
                                    chunk.text for chunk in knowledge.chunks
                                ),
                            )
                        ],
                        mcp_tool_references=references,
                    )
                async for chunk in child_stream:
                    yield chunk

        return AssistantDelegation(
            parent_assistant_id=plan.orchestrator_id,
            candidates=plan.candidates,
            attachment_ids=frozenset(file.id for file in prepared.files),
            budget=ExecutionBudget(),
            execute=execute,
            authorize=authorize,
            unavailable_candidates=resolved.unavailable_candidates,
        )

    async def ask(
        self,
        question: str,
        assistant_id: "UUID",
        group_chat_id: Optional["UUID"] = None,
        session_id: "UUID | None" = None,
        file_ids: list["UUID"] | None = None,
        stream: bool = False,
        tool_assistant_id: Optional["UUID"] = None,
        version: int = 1,
        num_chunks_override: int | None = None,
        prompt_addendum: str | None = None,
        assistant_selector_tokens: int = 0,
        require_tool_approval: bool = False,
        allow_questions: bool = False,
        disabled_mcp_server_ids: list["UUID"] | None = None,
        disabled_capabilities: list[CapabilityPurpose] | None = None,
        delegation_plan: AssistantDelegationPlan | None = None,
        test_draft_specialists: bool = False,
        flow_draft_editing_allowed: bool | None = None,
        flow_sketch_enabled: bool = False,
    ):
        visitor = self.user.active_widget
        if visitor is not None and (
            assistant_id != visitor.target_id
            or tool_assistant_id is not None
            or group_chat_id is not None
            or delegation_plan is not None
        ):
            raise UnauthorizedException(
                "This widget can only ask its target assistant."
            )
        prepared = await self._prepare_turn(
            question=question,
            assistant_id=assistant_id,
            file_ids=file_ids,
            tool_assistant_id=tool_assistant_id,
            disabled_mcp_server_ids=disabled_mcp_server_ids,
            disabled_capabilities=disabled_capabilities,
            session_id=session_id,
            flow_draft_editing_allowed=flow_draft_editing_allowed,
            flow_sketch_enabled=flow_sketch_enabled,
        )
        active_assistant = prepared.active_assistant
        assistant_to_ask = prepared.assistant_to_ask
        files = prepared.files
        effective_completion_model = prepared.effective_completion_model
        skill_plan = prepared.skill_plan
        skill_runtime = prepared.skill_runtime
        skill_composition = prepared.skill_composition
        skill_activation = prepared.skill_activation
        model_route = prepared.model_route

        session: SessionInDB | None = None
        is_new_session = session_id is None
        if not is_new_session:
            assert session_id is not None
            if group_chat_id is not None:
                session = await self.session_service.get_session_by_uuid(
                    id=session_id, group_chat_id=group_chat_id
                )
            else:
                session = await self.session_service.get_session_by_uuid(
                    id=session_id, assistant_id=assistant_id
                )
            test_draft_specialists = session.test_draft_specialists
        if test_draft_specialists:
            actor = self.actor_manager.get_space_actor_from_space(prepared.space)
            if (
                group_chat_id is not None
                or tool_assistant_id is not None
                or not actor.can_test_draft_specialists()
            ):
                raise UnauthorizedException(
                    "Testing draft specialists requires assistant edit access."
                )
            if (
                not assistant_to_ask.specialists
                or not effective_completion_model.supports_tool_calling
            ):
                raise BadRequestException(
                    "Testing draft specialists requires linked specialists and a tool-calling model.",
                    code="draft_test_requires_orchestration",
                )

        if (
            visitor is not None
            and not visitor.allow_specialists
            and assistant_to_ask.specialists
        ):
            logger.info(
                "Answered a widget visitor without consulting specialists",
                extra={
                    "widget_id": str(visitor.widget_id),
                    "assistant_id": str(assistant_to_ask.id),
                    "specialist_count": len(assistant_to_ask.specialists),
                },
            )
        # Existing active widgets gain specialist access at their next activation.
        if (
            delegation_plan is None
            and group_chat_id is None
            and tool_assistant_id is None
            and assistant_to_ask.specialists
            and effective_completion_model.supports_tool_calling
            and (visitor is None or visitor.allow_specialists)
        ):
            assert prepared.space.id is not None
            delegation_plan = AssistantDelegationPlan(
                space_id=prepared.space.id,
                orchestrator_id=assistant_to_ask.id,
                include_drafts=test_draft_specialists,
                candidates=tuple(
                    AssistantCandidate(
                        specialist.id, specialist.name, specialist.description
                    )
                    for specialist in assistant_to_ask.specialists
                ),
            )
        if delegation_plan is not None and self.user.active_api_key is not None:
            raise BadRequestException(
                "Consulting specialists currently requires an interactive user session.",
                code="orchestration_requires_session",
            )

        # Resolve the specialists before any conversation row exists, so an
        # unusable configuration leaves no empty question behind.
        resolved_delegation = (
            await self._resolve_delegation_candidates(
                plan=delegation_plan,
                prepared=prepared,
                disabled_mcp_server_ids=disabled_mcp_server_ids,
                disabled_capabilities=disabled_capabilities,
            )
            if delegation_plan is not None
            else None
        )

        question_id: UUID | None = None
        question_created_at: datetime | None = None
        if is_new_session:
            # Set the name as the question or the filenames
            name = question
            if not name and files:
                name = " ".join(file.name for file in files)
            if group_chat_id is not None:
                (
                    session,
                    question_id,
                    question_created_at,
                ) = await self.session_service.create_session_with_question_placeholder(
                    name=name,
                    question=question,
                    files=files,
                    question_assistant_id=assistant_to_ask.id,
                    group_chat_id=group_chat_id,
                    completion_model=cast(
                        "AICompletionModel", effective_completion_model
                    ),
                    skill_provenance=skill_composition.provenance or None,
                    skill_activation=skill_activation,
                )
            else:
                (
                    session,
                    question_id,
                    question_created_at,
                ) = await self.session_service.create_session_with_question_placeholder(
                    name=name,
                    question=question,
                    files=files,
                    session_assistant_id=active_assistant.id,
                    test_draft_specialists=test_draft_specialists,
                    question_assistant_id=assistant_to_ask.id,
                    completion_model=cast(
                        "AICompletionModel", effective_completion_model
                    ),
                    skill_provenance=skill_composition.provenance or None,
                    skill_activation=skill_activation,
                )

        assert session is not None
        for _question in session.questions:
            _question.question = clean_eneo_tag(_question.question)

        # `files` is what gets persisted on the question. The completion inputs
        # may additionally contain rendered document images that only the model sees.
        completion_file_inputs = await self._build_completion_file_inputs(
            files=files,
            session=session,
            assistant=assistant_to_ask,
            completion_model=effective_completion_model,
        )

        if not is_new_session:
            # Existing conversations need only the new placeholder transaction.
            (
                question_id,
                question_created_at,
            ) = await self.session_service.create_question_placeholder(
                question=question,
                session=session,
                files=files,
                assistant_id=assistant_to_ask.id,
                completion_model=cast("AICompletionModel", effective_completion_model),
                skill_provenance=skill_composition.provenance or None,
                skill_activation=skill_activation,
            )
        assert question_id is not None
        # The present as this turn states it: the moment the question was
        # stored, so what the reader is shown is what the model was told.
        ambient = AmbientContext.at(
            timezone=get_settings().default_timezone, instant=question_created_at
        )
        stated_context = ambient.stated(with_time=True)
        await self.session_service.record_stated_context(question_id, stated_context)

        if delegation_plan is not None:
            if (tokens := current_widget_question_tokens()) is not None:
                tokens.orchestrated = True
            delegation = await self._create_delegation(
                plan=delegation_plan,
                prepared=prepared,
                session=session,
                version=version,
                require_tool_approval=require_tool_approval,
                disabled_mcp_server_ids=disabled_mcp_server_ids,
                disabled_capabilities=disabled_capabilities,
                resolved=resolved_delegation,
                visitor_retrieval_chunks=num_chunks_override if visitor else None,
            )

            async def orchestrated_answer() -> AsyncGenerator[Completion, None]:
                with delegation.bind():
                    try:
                        # Registered so a pause for a user's tool approval
                        # pushes the turn deadline back by the waited time.
                        # Every yield below runs under a pause too: the
                        # deadline must expire inside this execution's own
                        # awaits, where it becomes TimeoutError, never while
                        # the response writer holds control, where it would
                        # only cancel the request.
                        async with asyncio.timeout(
                            delegation.budget.remaining_seconds
                        ) as deadline:
                            with delegation.budget.deadline(deadline):
                                response, datastore_result = await self._execute_turn(
                                    prepared,
                                    session,
                                    completion_file_inputs,
                                    stream=True,
                                    version=version,
                                    require_tool_approval=require_tool_approval,
                                    allow_questions=allow_questions,
                                    num_chunks_override=num_chunks_override,
                                    prompt_addendum=prompt_addendum,
                                    ambient=ambient,
                                )
                                handled = await self._handle_response(
                                    response=response,
                                    datastore_result=datastore_result,
                                    question=question,
                                    files=files,
                                    completion_model=effective_completion_model,
                                    session=session,
                                    stream=True,
                                    assistant_id=assistant_to_ask.id,
                                    question_id=question_id,
                                    skill_plan=skill_plan,
                                    skill_runtime=skill_runtime,
                                    selected_model_route=model_route,
                                    initial_skill_context_tokens=(
                                        prepared.initial_skill_context_tokens
                                    ),
                                    version=version,
                                )
                                if isinstance(handled, NonStreamingAnswer):
                                    raise TypeError(
                                        "Expected a streaming orchestration answer"
                                    )
                                async with aclosing(handled):
                                    async for chunk in handled:
                                        async with delegation.budget.pause():
                                            yield chunk
                    except (TimeoutError, ExecutionLimitReached) as exc:
                        limit = (
                            exc.limit
                            if isinstance(exc, ExecutionLimitReached)
                            else "duration"
                        )
                        yield Completion(
                            response_type=ResponseType.ERROR,
                            error="This turn reached its execution limit. Available results are incomplete.",
                            error_code=422,
                            error_reason=f"execution_limit_{limit}",
                            stop=True,
                        )
                    except UnauthorizedException:
                        yield Completion(
                            response_type=ResponseType.ERROR,
                            error="Access or assistant configuration changed. Start a new turn.",
                            error_code=403,
                            error_reason="assistant_access_changed",
                            stop=True,
                        )
                    except (BadRequestException, NotFoundException) as exc:
                        # The legacy path raises these before the response
                        # starts; here the headers are already sent, so the
                        # refusal travels as the stream's error event.
                        yield Completion(
                            response_type=ResponseType.ERROR,
                            error=str(exc) or "The assistant execution failed.",
                            error_code=(
                                404 if isinstance(exc, NotFoundException) else 400
                            ),
                            error_reason=getattr(exc, "code", None)
                            or "assistant_execution_failed",
                            stop=True,
                        )
                    except Exception:
                        # Anything else (provider setup, MCP connect, a bug)
                        # must still end the stream with an error event rather
                        # than a dropped connection without persistence.
                        logger.exception(
                            "Orchestrated turn failed before or during execution",
                            extra={"question_id": str(question_id)},
                        )
                        yield Completion(
                            response_type=ResponseType.ERROR,
                            error="The assistant execution failed.",
                            error_code=500,
                            error_reason="assistant_execution_failed",
                            stop=True,
                        )

            # Execution starts when consumed, after the request's preparation
            # transaction has committed. Non-streaming HTTP clients drain this
            # same execution before serialization.
            return AssistantResponse(
                created_at=question_created_at,
                stated_context=stated_context,
                question=question,
                files=files,
                session=session,
                answer=orchestrated_answer(),
                info_blobs=[],
                completion_model=effective_completion_model,
                tools=UseTools(
                    assistants=[
                        ToolAssistant(
                            id=assistant_to_ask.id, handle=assistant_to_ask.name
                        )
                    ]
                ),
                description=assistant_to_ask.description,
                question_id=question_id,
            )

        try:
            response, datastore_result = await self._execute_turn(
                prepared,
                session,
                completion_file_inputs,
                stream=stream,
                version=version,
                require_tool_approval=require_tool_approval,
                allow_questions=allow_questions,
                num_chunks_override=num_chunks_override,
                prompt_addendum=prompt_addendum,
                ambient=ambient,
            )
        except Exception:
            failed_snapshot = skill_runtime.snapshot()
            if failed_snapshot.changed:
                try:
                    from eneo.sessions.session_service import (
                        persist_final_skill_runtime_state,
                    )

                    await persist_final_skill_runtime_state(
                        tenant_id=self.user.tenant_id,
                        question_id=question_id,
                        skill_provenance=skill_plan.active_provenance(failed_snapshot),
                        skill_activation=skill_plan.activation_evidence(
                            selected_model_id=effective_completion_model.id,
                            selected_model_route=model_route,
                            snapshot=failed_snapshot,
                        ),
                    )
                except Exception:
                    logger.exception(
                        "Could not persist final Skill activation evidence after "
                        "completion failure"
                    )
            raise

        # TODO: Separate the response based on stream true or false

        handled = await self._handle_response(
            response=response,
            datastore_result=datastore_result,
            question=question,
            files=files,
            completion_model=effective_completion_model,
            session=session,
            stream=stream,
            assistant_id=assistant_to_ask.id,
            question_id=question_id,
            skill_plan=skill_plan,
            skill_runtime=skill_runtime,
            selected_model_route=model_route,
            initial_skill_context_tokens=prepared.initial_skill_context_tokens,
            version=version,
            assistant_selector_tokens=assistant_selector_tokens,
        )

        mcp_tool_references: list[McpToolReference] = []
        generated_files: list[File] = []
        answer: str | AsyncGenerator[Completion, None]
        if isinstance(handled, NonStreamingAnswer):
            answer = handled.text
            generated_files = list(handled.generated_files)
            info_blob_references = datastore_result.info_blobs
            if isinstance(response.completion, Completion):
                mcp_tool_references = filter_mcp_tool_references(
                    response_string=answer,
                    references=response.completion.mcp_tool_references or [],
                    version=version,
                )
        else:
            answer = handled
            info_blob_references = datastore_result.info_blobs

        final_response = AssistantResponse(
            created_at=question_created_at,
            stated_context=stated_context,
            question=question,
            files=files,
            generated_files=generated_files,
            session=session,
            answer=answer,
            info_blobs=info_blob_references,
            completion_model=effective_completion_model,
            tools=UseTools(
                assistants=[
                    ToolAssistant(id=assistant_to_ask.id, handle=assistant_to_ask.name)
                ]
            ),
            description=assistant_to_ask.description,
            question_id=question_id,
            mcp_tool_references=mcp_tool_references,
        )

        return final_response

    async def publish_assistant(
        self, assistant_id: "UUID", publish: bool
    ) -> tuple[Assistant, list[ResourcePermission]]:
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_publish_assistants():
            raise UnauthorizedException(
                "Publishing assistants is not allowed for your current space role.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "publish",
                    "auth_layer": "domain_policy",
                },
            )

        _reject_direct_flow_managed_assistant_mutation(assistant, action="publish")

        # Validate and return what is stored now, not the copy loaded for the
        # permission check: an edit may have been committed in between.
        authorized_space_id = space.id
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        if publish:
            await self._validate_attachments_fit(assistant, space=space)

        await self.repo.apply_update(
            assistant_id, authorized_space_id, AssistantUpdate(published=publish)
        )
        assistant.update(published=publish)

        # TODO: Review how we get the permissions to the presentation layer
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions

    async def get_assistant_mcp_servers(self, assistant_id: UUID):
        """Get all MCP servers associated with an assistant."""
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_read_assistant(assistant=assistant):
            raise UnauthorizedException(
                "You do not have permission to read assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "read",
                    "auth_layer": "domain_policy",
                },
            )

        return assistant.mcp_servers

    async def add_mcp_to_assistant(
        self,
        assistant_id: UUID,
        mcp_server_id: UUID,
    ) -> tuple[Assistant, list[ResourcePermission]]:
        """Add an MCP server to an assistant."""
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        # Incremental additions share the update path's fit/row lock order.
        # Reload after waiting so combined tool schemas are validated together.
        await self._acquire_personal_default_fit_lock(shared=True)
        await self.repo.lock(assistant_id, space.id)
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_edit_assistants():
            raise UnauthorizedException(
                "You do not have permission to edit assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "edit_mcp",
                    "auth_layer": "domain_policy",
                },
            )

        _reject_direct_flow_managed_assistant_mutation(
            assistant, action="add_mcp_server"
        )

        # Get existing associations from the database
        import sqlalchemy as sa

        from eneo.database.tables.assistant_table import AssistantMCPServers
        from eneo.database.tables.mcp_server_table import (
            MCPServers as MCPServersTable,
        )

        # Validate tenant ownership + enablement
        mcp_server_query = sa.select(MCPServersTable).where(
            MCPServersTable.id == mcp_server_id,
            MCPServersTable.tenant_id == self.user.tenant_id,
            MCPServersTable.is_enabled == True,  # noqa: E712
        )
        mcp_server_db = await self.repo.session.scalar(mcp_server_query)
        if mcp_server_db is None:
            raise BadRequestException("MCP server is not enabled for this tenant")

        if is_capability_purpose(mcp_server_db.purpose):
            raise BadRequestException(
                "Use enabled_capabilities for functions, not MCP server IDs"
            )

        effective_config = await self._resolve_effective_config(
            space=space, assistant=assistant
        )
        mcp_governed = effective_config is not None and effective_config.mcp_enforced
        if not mcp_governed and not space.is_mcp_server_in_space(mcp_server_id):
            # Validate against the space read model, not the spaces_mcp_servers
            # table (what a shared space's admin activated), so every enabled
            # server is assignable in a personal space. See update_assistant
            # (#500).
            raise BadRequestException(
                "MCP server is not assigned to this assistant's space"
            )

        await self._ensure_governance_policy_allows_update(
            space=space,
            assistant=assistant,
            completion_model_id=None,
            mcp_server_ids=[mcp_server_id],
            effective_config=effective_config,
        )

        stmt = sa.select(AssistantMCPServers).where(
            AssistantMCPServers.assistant_id == assistant_id
        )
        result = await self.repo.session.execute(stmt)
        existing_server_ids: list[UUID] = [
            row.mcp_server_id for row in result.scalars()
        ]

        # Check if already exists
        if mcp_server_id in existing_server_ids:
            raise BadRequestException("MCP server already associated with assistant")

        available_mcp_servers = (
            effective_config.available_mcp_servers
            if effective_config is not None and effective_config.mcp_enforced
            else space.mcp_servers
        )
        new_mcp_server = next(
            (server for server in available_mcp_servers if server.id == mcp_server_id),
            None,
        )
        if new_mcp_server is None:
            raise BadRequestException("MCP server is not available to this assistant")

        staged_mcp_servers = list(assistant.mcp_servers)
        staged_mcp_servers.append(new_mcp_server)
        projected_mcp_servers = await self.space_repo.project_assistant_mcp_servers(
            space_id=space.id,
            assistant_id=assistant_id,
            mcp_servers=staged_mcp_servers,
        )
        await self._validate_attachments_fit(
            assistant,
            space=space,
            validate_all_on_demand_candidates=True,
            mcp_servers_override=projected_mcp_servers,
        )

        await self.repo.add_mcp_server(assistant_id, space.id, mcp_server_id)

        # Refresh and return
        refreshed_space = await self.space_repo.get_space_by_assistant(
            assistant_id=assistant_id
        )
        assistant = refreshed_space.get_assistant(assistant_id=assistant_id)
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions

    async def remove_mcp_from_assistant(
        self,
        assistant_id: UUID,
        mcp_server_id: UUID,
    ) -> tuple[Assistant, list[ResourcePermission]]:
        """Remove an MCP server from an assistant."""
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_edit_assistants():
            raise UnauthorizedException(
                "You do not have permission to edit assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "edit_mcp",
                    "auth_layer": "domain_policy",
                },
            )

        _reject_direct_flow_managed_assistant_mutation(
            assistant, action="remove_mcp_server"
        )

        await self.repo.remove_mcp_server(assistant_id, space.id, mcp_server_id)

        # Refresh and return
        refreshed_space = await self.space_repo.get_space_by_assistant(
            assistant_id=assistant_id
        )
        assistant = refreshed_space.get_assistant(assistant_id=assistant_id)
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions

    async def update_assistant_mcp_config(
        self,
        assistant_id: UUID,
        mcp_server_id: UUID,
        enabled: bool | None = None,
        config: dict[str, object] | None = None,
        priority: int | None = None,
    ) -> tuple[Assistant, list[ResourcePermission]]:
        """Update the configuration of an MCP server association."""
        space = await self.space_repo.get_space_by_assistant(assistant_id=assistant_id)
        assert space.id is not None
        assistant = space.get_assistant(assistant_id=assistant_id)
        actor = self.actor_manager.get_space_actor_from_space(space=space)

        if not actor.can_edit_assistants():
            raise UnauthorizedException(
                "You do not have permission to edit assistants in this space.",
                code="forbidden_action",
                context={
                    "resource_type": "assistant",
                    "action": "edit_mcp",
                    "auth_layer": "domain_policy",
                },
            )

        _reject_direct_flow_managed_assistant_mutation(
            assistant, action="update_mcp_server_config"
        )

        # Get existing associations from the database
        import sqlalchemy as sa

        from eneo.database.tables.assistant_table import (
            AssistantMCPServers,
        )

        stmt = sa.select(AssistantMCPServers).where(
            AssistantMCPServers.assistant_id == assistant_id
        )
        result = await self.repo.session.execute(stmt)
        existing_server_ids: list[UUID] = [
            row.mcp_server_id for row in result.scalars()
        ]

        # Check if the association exists
        if mcp_server_id not in existing_server_ids:
            raise BadRequestException("MCP server not associated with assistant")

        # This legacy endpoint has no persisted config fields. A read must not
        # rewrite the server selection or its timestamps.

        # Refresh and return
        refreshed_space = await self.space_repo.get_space_by_assistant(
            assistant_id=assistant_id
        )
        assistant = refreshed_space.get_assistant(assistant_id=assistant_id)
        permissions: list[ResourcePermission] = actor.get_assistant_permissions(
            assistant=assistant
        )

        return assistant, permissions
