from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, AsyncGenerator, Optional, TypeVar
from uuid import UUID

import redis.asyncio as aioredis

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    CompletionModel,
    CompletionModelResponse,
    Context,
    ModelKwargs,
    ResponseType,
    function_definition_to_tool,
)
from eneo.assistants.delegation import current_assistant_delegation
from eneo.assistants.specialist_evidence import SPECIALIST_INSTRUCTION
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.audit.domain.removable_names import FILE_DESCRIPTIONS
from eneo.authentication.signed_urls import build_signed_original_download_url
from eneo.completion_models.domain.ambient_context import AmbientContext
from eneo.completion_models.domain.execution_budget import current_execution_budget
from eneo.completion_models.domain.skill_activation import SkillActivationRuntime
from eneo.completion_models.infrastructure.adapters.base_adapter import ProviderInput
from eneo.completion_models.infrastructure.context_builder import (
    ContextBuilder,
    Refusal,
    history_may_contain_uploads,
)
from eneo.files.file_models import File
from eneo.files.file_reference import (
    file_reference_base_url,
    reference_url_file_ids,
)
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore
from eneo.logging.logging import LoggingDetails
from eneo.main.config import SETTINGS, Settings
from eneo.main.exceptions import (
    ProviderInactiveException,
    ProviderRejectedRequestException,
)
from eneo.main.logging import get_logger
from eneo.main.stream_lifecycle import (
    OwnedAsyncGenerator,
    close_provider_stream,
    closing,
    finalization_owner,
    finalizing,
)
from eneo.mcp_apps.infrastructure.repo_impl.mcp_app_view_repo_impl import (
    McpAppViewRepo,
)
from eneo.mcp_servers.infrastructure.identity_headers import build_identity_headers
from eneo.mcp_servers.infrastructure.proxy import (
    MCPProxySession,
    MCPProxySessionFactory,
)
from eneo.mcp_servers.infrastructure.tool_approval import get_approval_manager
from eneo.sessions.session import SessionInDB
from eneo.settings.encryption_service import EncryptionService
from eneo.tokens.token_utils import count_tokens, log_token_count_drift

if TYPE_CHECKING:
    from eneo.audit.application.audit_service import AuditService
    from eneo.completion_models.infrastructure.adapters.base_adapter import (
        CompletionModelAdapter,
    )
    from eneo.database.database import AsyncSession
    from eneo.document_templates.domain import DocumentTemplateReference
    from eneo.main.container.container import Container
    from eneo.mcp_servers.domain.entities.mcp_server import MCPServer
    from eneo.mcp_servers.domain.repositories.mcp_server_tool_repo import (
        MCPServerToolRepository,
    )
    from eneo.model_providers.infrastructure.litellm_provider import (
        ResolvedLiteLLMProvider,
    )
    from eneo.settings.encryption_service import EncryptionService
    from eneo.tenants.tenant import TenantInDB
    from eneo.users.user import UserInDB

logger = get_logger(__name__)

_Sent = TypeVar("_Sent")


async def _name_app_views(completion: Completion, mcp_proxy: Any | None) -> None:
    """Name the approved MCP App view on every tool call ``completion`` carries.

    Done here, where every chunk passes on its way out, so a call is shown
    with its view whichever step announced it: pending, awaiting approval,
    denied or executed. A tool without an approved view, a stub proxy and a
    failed lookup all leave the call as it is.
    """
    lookup = getattr(mcp_proxy, "approved_app_view", None)
    if lookup is None or not completion.tool_calls_metadata:
        return
    for call in completion.tool_calls_metadata:
        if call.app_view is not None or not call.mcp_tool_name:
            continue
        try:
            info = await lookup(call.mcp_tool_name)
        except Exception:
            logger.warning("Failed to resolve MCP app view for %s", call.mcp_tool_name)
            continue
        if info is not None:
            call.app_view = {
                "view_id": str(info.view_id),
                "mcp_server_id": str(info.mcp_server_id),
                "ui": info.ui_meta or {},
            }


@dataclass(frozen=True)
class SkillActivationPreflightAdapterLoad:
    adapters: dict[UUID, "CompletionModelAdapter"]
    unavailable_model_ids: frozenset[UUID]


class CompletionService:
    def __init__(
        self,
        context_builder: ContextBuilder,
        tenant: Optional["TenantInDB"] = None,
        user: Optional["UserInDB"] = None,
        config: Optional[Settings] = None,
        encryption_service: Optional["EncryptionService"] = None,
        session: Optional["AsyncSession"] = None,
        redis_client: Optional[aioredis.Redis] = None,
        mcp_server_tool_repo: "MCPServerToolRepository | None" = None,
        audit_service: Optional["AuditService"] = None,
    ):
        self.context_builder = context_builder
        self.tenant = tenant
        self.user = user
        self.audit_service = audit_service
        self.config = config or SETTINGS
        if encryption_service is None:
            encryption_settings: Settings | None = (
                None if self.config.testing else self.config
            )
            encryption_service = EncryptionService(encryption_settings)
        self.encryption_service = encryption_service
        self.session = session
        self.redis_client = redis_client
        self.mcp_server_tool_repo = mcp_server_tool_repo
        self._mcp_proxy_factory = MCPProxySessionFactory(
            encryption_service=self.encryption_service
        )
        super().__init__()

    async def _get_adapter(self, model: CompletionModel) -> "CompletionModelAdapter":
        """
        Get the adapter for the given model.

        All models must have a provider_id linking to a ModelProvider.
        Uses TenantModelAdapter which routes through LiteLLM.
        """
        from eneo.model_providers.infrastructure.litellm_provider import (
            load_active_litellm_provider,
        )

        # All models must have provider_id
        if not hasattr(model, "provider_id") or not model.provider_id:
            raise ValueError(
                f"Model '{model.name}' is missing required provider_id. "
                "All models must be associated with a ModelProvider."
            )

        # Check if session is available
        if not self.session:
            logger.error(
                "Model requires database session but none available",
                extra={
                    "model_id": str(model.id) if hasattr(model, "id") else None,
                    "model_name": model.name,
                    "provider_id": str(model.provider_id),
                    "tenant_id": str(self.tenant.id) if self.tenant else None,
                },
            )
            raise ValueError(
                f"Model '{model.name}' requires database session to load provider credentials. "
                "Please ensure the CompletionService is initialized with a database session."
            )

        if self.tenant is None:
            raise ValueError(
                f"Model '{model.name}' requires tenant context to load its provider."
            )

        provider = await load_active_litellm_provider(
            session=self.session,
            provider_id=model.provider_id,
            tenant_id=self.tenant.id,
        )
        return self._create_tenant_model_adapter(model=model, provider=provider)

    def _create_tenant_model_adapter(
        self,
        *,
        model: CompletionModel,
        provider: "ResolvedLiteLLMProvider",
    ) -> "CompletionModelAdapter":
        from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
            TenantModelAdapter,
        )

        credential_resolver = provider.create_credential_resolver(
            self.encryption_service
        )

        logger.info(
            f"Using TenantModelAdapter for model '{model.name}'",
            extra={
                "model_id": str(model.id) if hasattr(model, "id") else None,
                "model_name": model.name,
                "provider_id": str(model.provider_id),
                "provider_type": provider.provider_type,
                "tenant_id": str(self.tenant.id) if self.tenant else None,
            },
        )

        return TenantModelAdapter(
            model=model,
            credential_resolver=credential_resolver,
            provider_type=provider.provider_type,
            outbound_headers=provider.create_outbound_headers(
                self.encryption_service, self.user
            ),
        )

    def _ambient_context(self) -> AmbientContext:
        return AmbientContext.at(timezone=self.config.default_timezone)

    async def prepare_skill_activation_preflight(
        self,
        *,
        model: CompletionModel,
        prompt: str,
        prompt_files: list[File],
        mcp_servers: list["MCPServer"],
        skill_runtime: SkillActivationRuntime,
        adapter: "CompletionModelAdapter | None" = None,
    ) -> ProviderInput:
        """Build a deterministic upper bound for save-time activation checks.

        The persisted, permission-filtered MCP catalogue is used without live
        discovery or a network connection. Runtime still performs the final
        per-user check after live tool narrowing.
        """
        if adapter is None:
            adapter = await self._get_adapter(model)
        enabled_servers = [server for server in mcp_servers if server.is_enabled]
        mcp_proxy: MCPProxySession | None = None
        if enabled_servers and model.supports_tool_calling:
            mcp_proxy = self._mcp_proxy_factory.create(
                enabled_servers,
                identity_headers=build_identity_headers(self.user, self.tenant),
                mcp_server_tool_repo=self.mcp_server_tool_repo,
            )

        try:
            if mcp_proxy is not None and skill_runtime.has_tool_references:
                mcp_proxy.include_reference_identities()
            context = self.context_builder.build_context(
                input_str="",
                max_tokens=adapter.get_token_limit_of_model(),
                model_name=adapter.get_model_route(),
                prompt=prompt,
                prompt_files=prompt_files,
                mcp_tools=(
                    [skill_runtime.tool_definition]
                    if skill_runtime.tool_definition is not None
                    else None
                ),
                extra_tool_dicts=(
                    mcp_proxy.get_tools_for_llm() if mcp_proxy is not None else None
                ),
                vision=model.vision,
                ambient=self._ambient_context(),
            )
            return adapter.prepare_provider_input(
                context,
                mcp_proxy=mcp_proxy,
                skill_runtime=skill_runtime,
            )
        finally:
            if mcp_proxy is not None:
                await mcp_proxy.close()

    def _build_file_reference_urls(self, files: list[File]) -> dict[UUID, str]:
        """Map file id -> signed original-download URL for files with originals.

        Empty when there is no reference base URL or tenant context, or no file
        has a durably stored original (rows predating durable originals).
        """
        base_url = file_reference_base_url(self.config)
        if not base_url or self.tenant is None:
            return {}

        expires_in = self.config.file_reference_url_expiry_seconds
        # Mint only what the reference block can actually expose (the shared
        # predicate), which also keeps the mint audit truthful.
        referenced = reference_url_file_ids(files)
        urls: dict[UUID, str] = {}
        for file in files:
            if file.id in referenced and file.id not in urls:
                urls[file.id] = build_signed_original_download_url(
                    file_id=file.id,
                    base_url=base_url,
                    expires_in=expires_in,
                    tenant_id=self.tenant.id,
                )
        return urls

    async def _mint_generated_file_url(
        self, file: File, session: SessionInDB | None
    ) -> str | None:
        """Reference URL for a file a tool generated earlier in this turn.

        Audited like every other mint. The next turn mints (and audits) it
        again as a history file; over-counting one exposure is preferred to
        missing one.
        """
        urls = self._build_file_reference_urls([file])
        await self._audit_file_reference_mints(
            files=[file], file_reference_urls=urls, session=session
        )
        return urls.get(file.id)

    async def _audit_file_reference_mints(
        self,
        files: list[File],
        file_reference_urls: dict[UUID, str],
        session: SessionInDB | None,
    ) -> None:
        """Audit the signed-URL mints for files first referenced on this turn.

        History files are re-minted every turn but represent the same exposure
        of the same file to the same session — the initial mint is the audited
        event, so only newly referenced files (this turn's attachments and the
        previous turn's generated images) are logged. Skipped without a user
        (worker/service contexts): the mint has no attributable actor.
        """
        if self.audit_service is None or self.tenant is None or self.user is None:
            return
        for file in files:
            if file.id not in file_reference_urls:
                continue
            await self.audit_service.log_async(
                tenant_id=self.tenant.id,
                user=self.user,
                action=ActionType.FILE_SIGNED_URL_MINTED,
                entity_type=EntityType.FILE,
                entity_id=file.id,
                description=FILE_DESCRIPTIONS[ActionType.FILE_SIGNED_URL_MINTED],
                metadata=AuditMetadata.standard(
                    actor=self.user,
                    target=file,
                    extra={
                        "source": "completion",
                        "variant": "original",
                        "expires_in": self.config.file_reference_url_expiry_seconds,
                        "session_id": str(session.id) if session else None,
                    },
                ),
            )

    async def load_skill_activation_preflight_adapters(
        self,
        models: Sequence[CompletionModel],
        *,
        allow_inactive_providers: bool = False,
    ) -> SkillActivationPreflightAdapterLoad:
        """Load each distinct model adapter once for one save-time preflight."""
        from eneo.model_providers.infrastructure.litellm_provider import (
            load_active_litellm_provider,
        )

        adapters: dict[UUID, CompletionModelAdapter] = {}
        providers: dict[UUID, ResolvedLiteLLMProvider] = {}
        inactive_provider_ids: set[UUID] = set()
        unavailable_model_ids: set[UUID] = set()
        for model in models:
            if model.id in adapters:
                continue
            if not model.provider_id:
                raise ValueError(
                    f"Model '{model.name}' is missing required provider_id. "
                    "All models must be associated with a ModelProvider."
                )
            if not self.session:
                raise ValueError(
                    f"Model '{model.name}' requires database session to load provider credentials. "
                    "Please ensure the CompletionService is initialized with a database session."
                )
            if self.tenant is None:
                raise ValueError(
                    f"Model '{model.name}' requires tenant context to load its provider."
                )
            if model.provider_id in inactive_provider_ids:
                unavailable_model_ids.add(model.id)
                continue
            provider = providers.get(model.provider_id)
            if provider is None:
                try:
                    provider = await load_active_litellm_provider(
                        session=self.session,
                        provider_id=model.provider_id,
                        tenant_id=self.tenant.id,
                    )
                except ProviderInactiveException:
                    if not allow_inactive_providers:
                        raise
                    inactive_provider_ids.add(model.provider_id)
                    unavailable_model_ids.add(model.id)
                    continue
                providers[model.provider_id] = provider
            adapters[model.id] = self._create_tenant_model_adapter(
                model=model,
                provider=provider,
            )
        return SkillActivationPreflightAdapterLoad(
            adapters=adapters,
            unavailable_model_ids=frozenset(unavailable_model_ids),
        )

    async def _typed_chunks(self, completion: AsyncGenerator[Completion]):
        async with closing(completion, "completion stream") as chunks:
            async for chunk in chunks:
                # Adapter events name their own type (tool calls and their
                # argument deltas, approvals and their timeouts, reasoning,
                # images, errors) and pass through whether or not they carry
                # text. An untyped chunk is answer text, or the closing stop
                # chunk that carries usage.
                if chunk.response_type is None:
                    if chunk.text:
                        chunk.response_type = ResponseType.TEXT
                    elif not chunk.stop:
                        continue
                yield chunk

    @staticmethod
    def _leaner_context(
        refusal: ProviderRejectedRequestException,
        refused: Context,
        *,
        build_context: Callable[..., Context],
        max_tokens: int,
    ) -> Context | None:
        """The turn for a provider that has refused it, or None when there is
        nothing to leave out or no reason to ask again."""
        from eneo.model_providers.infrastructure.litellm_transport import (
            PROVIDER_CONTEXT_WINDOW_EXCEEDED,
            PROVIDER_REJECTED_REQUEST,
        )

        if refusal.turn_started:
            return None
        if refusal.code == PROVIDER_CONTEXT_WINDOW_EXCEEDED.code:
            leaner = build_context(
                # The provider takes in less than Eneo counts with, and does not
                # say in Eneo's own tokens how much less.
                max_tokens=min(refused.token_count, max_tokens) // 2,
                refused=Refusal.TOO_LONG,
            )
        elif refusal.code == PROVIDER_REJECTED_REQUEST.code:
            leaner = build_context(max_tokens=max_tokens, refused=Refusal.OTHER)
        else:
            # Eneo stopped the request itself.
            return None
        return None if leaner == refused else leaner

    async def get_response(
        self,
        model: CompletionModel,
        text_input: str,
        model_kwargs: ModelKwargs | None = None,
        files: list[File] | None = None,
        prompt: str = "",
        prompt_files: list[File] | None = None,
        transcription_inputs: list[str] | None = None,
        info_blob_chunks: list[InfoBlobChunkInDBWithScore] | None = None,
        session: SessionInDB | None = None,
        stream: bool = False,
        extended_logging: bool = False,
        version: int = 1,
        mcp_servers: list["MCPServer"] | None = None,
        require_tool_approval: bool = False,
        skill_runtime: SkillActivationRuntime | None = None,
        inline_file_text: bool = True,
        knowledge_catalog: str = "",
        url_only_prompt_file_ids: Collection[UUID] = (),
        document_template: "DocumentTemplateReference | None" = None,
        question_may_contain_uploads: bool = False,
        state_date: bool = True,
        state_turn_times: bool = False,
        ambient: AmbientContext | None = None,
    ) -> CompletionModelResponse:
        if files is None:
            files = []
        if prompt_files is None:
            prompt_files = []
        if transcription_inputs is None:
            transcription_inputs = []
        if info_blob_chunks is None:
            info_blob_chunks = []
        if mcp_servers is None:
            mcp_servers = []
        # Org-level disable must be honored at runtime. Disabling a server only
        # flips MCPServers.is_enabled (mcp_server_settings_service); the existing
        # assistant->server associations are never pruned, so a disabled server
        # can still reach this point attached to an assistant (or help assistant).
        # This is the single boundary where MCP servers are connected and their
        # tools exposed to the model, so filter here: a disabled server is never
        # connected, and if every server is disabled no proxy is created at all.
        # The governed personal-default path already filters is_enabled upstream
        # (effective_config_service), so re-filtering here is idempotent.
        mcp_servers = [server for server in mcp_servers if server.is_enabled]
        budget = current_execution_budget()
        if budget is not None:
            budget.reference_prefixes.update(
                str(chunk.info_blob_id)[:8] for chunk in info_blob_chunks
            )
        model_adapter = await self._get_adapter(model)
        initial_skill_tokens = (
            skill_runtime.snapshot().measurement.tokens
            if skill_runtime is not None
            else 0
        )

        # Make sure everything fits in the context of the model
        max_tokens = model_adapter.get_token_limit_of_model()
        if budget is not None and budget.child_active:
            # The adapter appends the consultation contract to the final prompt.
            max_tokens -= count_tokens(
                SPECIALIST_INSTRUCTION, model_adapter.get_model_route()
            )

        # Mint signed download URLs for attached files whose exact original is
        # durably stored, so the model can hand them to a URL-accepting MCP
        # tool. Covers history files too — URLs are minted fresh per request, and
        # history replay must honor URL-only mode (inline_file_text=False) the
        # same way the current turn does, or the skipped text leaks back into
        # context on every follow-up. Requires a reference base URL for absolute
        # URLs.
        # Generated images count as history files too: a follow-up edit needs
        # a reference URL for the image the assistant produced last turn.
        history = session.questions if session else []
        history_files = [
            file
            for question in history
            for file in [*question.files, *question.generated_files]
        ]
        # Persistent attachments marked "open with tool" are URL-only: their
        # reference renders on the current message and their text stays out of
        # the system prompt. Without tools to hand the url to, the mode is
        # meaningless, so the attachment inlines like any other.
        tools_advertised = bool(mcp_servers) and model.supports_tool_calling
        referenced_prompt_files = (
            [file for file in prompt_files if file.id in url_only_prompt_file_ids]
            if tools_advertised and url_only_prompt_file_ids
            else []
        )
        file_reference_urls = self._build_file_reference_urls(
            files + history_files + referenced_prompt_files
        )
        # The previous turn's generated files are minted for the first time on
        # this turn, so they are "new" exactly once, here. Persistent
        # attachments are re-minted every turn of a session but represent one
        # exposure, audited on the session's first turn (session.questions
        # never holds the current turn at this point).
        is_first_turn = session is None or not session.questions
        newly_referenced = [
            *files,
            *(
                session.questions[-1].generated_files
                if session and session.questions
                else []
            ),
            *(referenced_prompt_files if is_first_turn else []),
        ]
        await self._audit_file_reference_mints(
            files=newly_referenced,
            file_reference_urls=file_reference_urls,
            session=session,
        )

        def details_of(context: Context) -> LoggingDetails | None:
            if not extended_logging:
                return None
            return model_adapter.get_logging_details(
                context=context, model_kwargs=model_kwargs
            )

        # Create MCP proxy session before building the context, so the tool
        # definitions it will register can be counted toward the token budget.
        mcp_proxy: MCPProxySession | None = None
        if mcp_servers:
            # Build the acting user/tenant identity headers once; each client
            # forwards them only to its server when forward_identity is set.
            identity_headers = build_identity_headers(self.user, self.tenant)
            mcp_proxy = self._mcp_proxy_factory.create(
                mcp_servers,
                identity_headers=identity_headers,
                tool_context_without_uploads=not (
                    files
                    or transcription_inputs
                    or question_may_contain_uploads
                    or history_may_contain_uploads(history)
                ),
                mcp_server_tool_repo=self.mcp_server_tool_repo,
                app_view_repo=(
                    McpAppViewRepo(self.session) if self.session is not None else None
                ),
            )
            # Tools may only be handed links to the files minted above.
            mcp_proxy.allow_file_references(file_reference_urls)
            # A Word or PDF file the assistant makes leaves its text as a
            # Markdown document too, whatever becomes of the file.
            mcp_proxy.keep_document_text()
            if document_template is not None:
                mcp_proxy.set_document_template(document_template)
            # A Word file the assistant made here keeps its layout when it is
            # revised; an attached one gives way to the library's template.
            mcp_proxy.note_conversation_documents(
                file.id for question in history for file in question.generated_files
            )
            # A template attached to the assistant itself is its configuration.
            mcp_proxy.note_assistant_attachments(
                file.id for file in referenced_prompt_files
            )
            if model.supports_tool_calling:
                await mcp_proxy.prepare_tools_for_context()
            logger.debug(
                f"[MCP] Proxy created with {mcp_proxy.get_tool_count()} tools from {len(mcp_servers)} server(s)"
            )

        try:
            if skill_runtime is not None and skill_runtime.has_tool_references:
                if mcp_proxy is not None and model.supports_tool_calling:
                    mcp_proxy.include_reference_identities()
                prompt = skill_runtime.prepare_reference_tools(
                    mcp_proxy.get_model_tool_identities()
                    if mcp_proxy is not None and model.supports_tool_calling
                    else (),
                    rendered_prompt=prompt,
                )
            # Read after the reference identities are switched on, so the
            # budget counts the definitions the model is given.
            extra_tools = (
                mcp_proxy.get_tools_for_llm()
                if mcp_proxy and model.supports_tool_calling
                else []
            )
            delegation = current_assistant_delegation()
            if delegation is not None:
                extra_tools.extend(
                    function_definition_to_tool(tool)
                    for tool in delegation.tool_definitions
                )
            build_context = partial(
                self.context_builder.build_context,
                input_str=text_input,
                model_name=model_adapter.get_model_route(),
                files=files,
                prompt=prompt,
                session=session,
                info_blob_chunks=info_blob_chunks,
                prompt_files=prompt_files,
                transcription_inputs=transcription_inputs,
                version=version,
                mcp_tools=(
                    [skill_runtime.tool_definition]
                    if skill_runtime is not None
                    and skill_runtime.tool_definition is not None
                    else None
                ),
                knowledge_catalog=knowledge_catalog,
                vision=model.vision,
                extra_tool_dicts=extra_tools,
                file_reference_urls=file_reference_urls,
                inline_file_text=inline_file_text,
                url_only_prompt_file_ids={file.id for file in referenced_prompt_files},
                # Read once per turn: the rounds of a tool loop share this
                # context, so the date cannot change under a running answer.
                # A caller that shows the reader what was stated passes the
                # context it shows, so the two cannot differ.
                ambient=(ambient or self._ambient_context()) if state_date else None,
                # Only where a person's message enters: elsewhere the input is
                # material to process, and a time on its last line would be
                # read as part of it.
                turn_times=state_turn_times,
            )
            context = build_context(max_tokens=max_tokens)
            logging_details = details_of(context)
        except BaseException:
            # Context building can still raise on malformed input or dependencies.
            # The proxy is closed in the streaming/non-streaming paths below, but
            # those are never reached on failure here.
            if mcp_proxy:
                await mcp_proxy.close()
            raise

        async def send_turn(send: Callable[..., Awaitable[_Sent]]) -> _Sent:
            """Send the turn, and once more with less in it if the provider
            refuses it.

            Only the provider knows what it takes in, and what it refuses stays
            in the conversation. Repeated with every later question, it would
            get each of them refused as well.
            """
            nonlocal context, logging_details
            request = partial(
                send,
                model_kwargs=model_kwargs,
                mcp_proxy=mcp_proxy,
                skill_runtime=skill_runtime,
            )
            try:
                return await request(context=context)
            except ProviderRejectedRequestException as refusal:
                leaner = self._leaner_context(
                    refusal, context, build_context=build_context, max_tokens=max_tokens
                )
                if leaner is None:
                    raise
                logger.warning(
                    "The provider refused a request to %s (%s). Sending it once "
                    "more with less in it: %d estimated tokens instead of %d. "
                    "The model's limit in Eneo is %d.",
                    model_adapter.get_model_route(),
                    refusal.code,
                    leaner.token_count,
                    context.token_count,
                    max_tokens,
                )
            context, logging_details = leaner, details_of(leaner)
            return await request(context=context)

        if not stream:
            try:
                completion = await send_turn(model_adapter.get_response)
                await _name_app_views(completion, mcp_proxy)
                adapter_input_estimate = completion.input_token_estimate
                usage = completion.usage
            finally:
                # Ensure cleanup for non-streaming
                if mcp_proxy:
                    await mcp_proxy.close()
        else:
            # Two-phase streaming pattern:
            # Phase 1: Create stream connection BEFORE returning (can raise exceptions)
            # This happens eagerly, so exceptions propagate before HTTP response starts
            try:
                stream_obj = await send_turn(model_adapter.prepare_streaming)
            except BaseException:
                # Stream preparation failed, so streaming_wrapper never runs
                # and its cleanup with it: release the proxy here.
                if mcp_proxy:
                    with finalizing("mcp proxy after failed stream preparation"):
                        await mcp_proxy.close()
                raise

            # Phase 2: Create generator that iterates the pre-created stream
            # This generator yields error events for mid-stream failures
            async def streaming_wrapper() -> AsyncGenerator[Completion, None]:
                """
                Generator that iterates pre-created stream.
                The stream was already created and validated, so we're past
                the pre-flight checks. Any errors here are mid-stream failures.
                Owns the turn's pending approvals and MCP connections: they
                are released when it ends, however it ends.
                """
                approval_manager: Any | None = None
                pending_approval_ids: set[str] = set()
                approval_context = None
                try:
                    # Get approval manager if tool approval is required
                    if require_tool_approval:
                        approval_manager = get_approval_manager(
                            redis_client=self.redis_client
                        )
                    if require_tool_approval:
                        if session is None:
                            raise ValueError(
                                "Tool approval requires an active conversation session"
                            )
                        if self.tenant is None:
                            raise ValueError("Tool approval requires tenant context")
                        approval_context = {
                            "tenant_id": self.tenant.id,
                            "user_id": session.user_id,
                            "session_id": session.id,
                            "assistant_id": (
                                session.assistant.id
                                if session.assistant is not None
                                else None
                            ),
                        }

                    async with closing(
                        model_adapter.iterate_stream(
                            stream=stream_obj,
                            context=context,
                            model_kwargs=model_kwargs,
                            require_tool_approval=require_tool_approval,
                            approval_manager=approval_manager,
                            approval_context=approval_context,
                            pending_approval_ids=pending_approval_ids,
                        ),
                        "adapter stream",
                    ) as adapter_stream:
                        async for chunk in adapter_stream:
                            await _name_app_views(chunk, mcp_proxy)
                            yield chunk
                            # The ask path has saved the file by the time the
                            # consumer returns control. Mint its reference URL
                            # now, before the adapter resumes and hands the
                            # tool result to the model, so another tool can
                            # take the file in the same turn.
                            if (
                                chunk.response_type == ResponseType.FILES
                                and chunk.generated_file is not None
                            ):
                                chunk.reference_url = (
                                    await self._mint_generated_file_url(
                                        chunk.generated_file, session
                                    )
                                )
                                if mcp_proxy:
                                    mcp_proxy.note_conversation_documents(
                                        [chunk.generated_file.id]
                                    )
                                if mcp_proxy and chunk.reference_url:
                                    mcp_proxy.allow_file_references(
                                        {chunk.generated_file.id: chunk.reference_url}
                                    )
                finally:
                    # Runs on a disconnect that lands mid-await too: the
                    # shielded steps keep the cancellation out until the
                    # cleanup's budget runs out.
                    with finalization_owner():
                        with finalizing("pending tool approvals"):
                            if approval_manager:
                                for approval_id in list(pending_approval_ids):
                                    try:
                                        await approval_manager.cancel_approval(
                                            approval_id
                                        )
                                    except Exception:
                                        logger.warning(
                                            "Failed to cancel pending tool approval",
                                            extra={"approval_id": approval_id},
                                            exc_info=True,
                                        )
                        if mcp_proxy:
                            with finalizing("mcp proxy"):
                                await mcp_proxy.close()

            async def release_unstarted() -> None:
                # The stream is prepared (the provider request is in flight)
                # before the response starts. If the body is never iterated,
                # streaming_wrapper never runs, so release its resources here.
                with finalization_owner():
                    try:
                        await close_provider_stream(
                            stream_obj.stream, "prepared provider stream"
                        )
                    except Exception:
                        # The proxy is closed regardless.
                        logger.warning(
                            "Closing the prepared provider stream failed",
                            exc_info=True,
                        )
                    finally:
                        if mcp_proxy:
                            with finalizing("mcp proxy"):
                                await mcp_proxy.close()

            completion = OwnedAsyncGenerator(
                self._typed_chunks(streaming_wrapper()), release=release_unstarted
            )
            adapter_input_estimate = None
            usage = None

        final_skill_tokens = (
            skill_runtime.snapshot().measurement.tokens
            if skill_runtime is not None
            else 0
        )
        total_token_count = (
            adapter_input_estimate
            if adapter_input_estimate is not None
            else context.token_count
            + max(
                final_skill_tokens - initial_skill_tokens,
                0,
            )
        )
        if usage is not None:
            log_token_count_drift(
                model_name=model_adapter.get_model_route(),
                predicted=total_token_count,
                actual=usage.prompt_tokens,
            )

        return CompletionModelResponse(
            completion=completion,
            model=model_adapter.model,
            extended_logging=logging_details,
            total_token_count=total_token_count,
            usage=usage,
        )


class CompletionServiceFactory:
    def __init__(self, container: Container):
        self.container = container
        super().__init__()
