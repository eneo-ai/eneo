from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar

from dependency_injector import containers, providers

from eneo.actors import ActorFactory, ActorManager
from eneo.admin.admin_service import AdminService
from eneo.admin.quota_service import QuotaService
from eneo.ai_models.ai_models_service import AIModelsService
from eneo.ai_models.completion_models.completion_models_repo import (
    CompletionModelsRepository,
)
from eneo.ai_models.embedding_models.embedding_models_repo import (
    AdminEmbeddingModelsService,
)
from eneo.allowed_origins.allowed_origin_repo import AllowedOriginRepository
from eneo.allowed_origins.allowed_origin_service import AllowedOriginService
from eneo.analysis.analysis_repo import AnalysisRepository
from eneo.analysis.analysis_service import AnalysisService
from eneo.apps import (
    AppAssembler,
    AppFactory,
    AppRepository,
    AppRunAssembler,
    AppRunFactory,
    AppRunRepository,
    AppRunService,
    AppService,
)
from eneo.assistants.api.assistant_assembler import AssistantAssembler
from eneo.assistants.assistant_factory import AssistantFactory
from eneo.assistants.assistant_repo import AssistantRepository
from eneo.assistants.assistant_service import AssistantService
from eneo.assistants.references import ReferencesService
from eneo.audit.application.audit_config_service import AuditConfigService
from eneo.audit.application.audit_export_service import AuditExportService
from eneo.audit.application.audit_service import AuditService
from eneo.audit.application.retention_service import RetentionService
from eneo.audit.infrastructure.audit_config_repository import (
    AuditConfigRepositoryImpl,
)
from eneo.audit.infrastructure.audit_log_repo_impl import AuditLogRepositoryImpl
from eneo.audit.infrastructure.audit_session_service import AuditSessionService
from eneo.authentication.api_key_lifecycle import ApiKeyLifecycleService
from eneo.authentication.api_key_maintenance import ApiKeyMaintenanceService
from eneo.authentication.api_key_policy import ApiKeyPolicyService
from eneo.authentication.api_key_rate_limiter import ApiKeyRateLimiter
from eneo.authentication.api_key_resolver import ApiKeyAuthResolver
from eneo.authentication.api_key_scope_revoker import ApiKeyScopeRevoker
from eneo.authentication.api_key_v2_repo import ApiKeysV2Repository
from eneo.authentication.auth_service import AuthService
from eneo.authentication.browser_session_service import BrowserSessionService
from eneo.collections.application.collection_crud_service import CollectionCRUDService
from eneo.completion_models.application import CompletionModelCRUDService
from eneo.completion_models.application.completion_model_migration_history_service import (
    CompletionModelMigrationHistoryService,
)
from eneo.completion_models.application.completion_model_migration_service import (
    CompletionModelMigrationService,
)
from eneo.completion_models.application.completion_model_usage_service import (
    CompletionModelUsageService,
)
from eneo.completion_models.domain import CompletionModelRepository
from eneo.completion_models.domain.completion_model_service import (
    CompletionModelService,
)
from eneo.completion_models.infrastructure.completion_service import CompletionService
from eneo.completion_models.infrastructure.context_builder import ContextBuilder
from eneo.completion_models.presentation import CompletionModelAssembler
from eneo.conversations.application.conversation_service import ConversationService
from eneo.conversations.application.recent_conversations_service import (
    RecentConversationsService,
)
from eneo.crawler.destination_policy import DestinationPolicy
from eneo.crawler.python_engine import PythonCrawlEngine
from eneo.database.database import AsyncSession
from eneo.document_templates.repo import DocumentTemplateRepository
from eneo.document_templates.service import DocumentTemplateService
from eneo.embedding_models.application.embedding_model_crud_service import (
    EmbeddingModelCRUDService,
)
from eneo.embedding_models.domain.embedding_model_repo import EmbeddingModelRepository
from eneo.embedding_models.infrastructure.create_embeddings_service import (
    CreateEmbeddingsService,
)
from eneo.embedding_models.infrastructure.datastore import Datastore
from eneo.feature_flag.feature_flag_factory import FeatureFlagFactory
from eneo.feature_flag.feature_flag_repo import FeatureFlagRepository
from eneo.feature_flag.feature_flag_service import FeatureFlagService
from eneo.files.file_content_loader import FileContentLoader
from eneo.files.file_protocol import FileProtocol
from eneo.files.file_repo import FileRepository
from eneo.files.file_service import FileService
from eneo.files.file_size_service import FileSizeService
from eneo.files.image import ImageExtractor
from eneo.files.text import TextExtractor
from eneo.files.transcriber import Transcriber
from eneo.files.upload_access import may_read_user_uploads
from eneo.flows import (
    FlowRepository,
    FlowRunRepository,
    FlowRunService,
    FlowService,
    FlowVersionRepository,
)
from eneo.flows.application.flow_retention_hold_service import (
    FlowRetentionHoldService,
)
from eneo.flows.application.flow_review_expiry_reconciliation import (
    FlowReviewExpiryReconciler,
)
from eneo.flows.application.flow_run_access_policy import FlowRunAccessPolicy
from eneo.flows.application.flow_run_audit_outbox_delivery import (
    FlowRunAuditOutboxDeliveryService,
)
from eneo.flows.application.flow_run_evidence_service import FlowRunEvidenceService
from eneo.flows.application.flow_run_retention_policy_service import (
    FlowRunRetentionPolicyService,
)
from eneo.flows.application.flow_run_review_checkpoint_service import (
    FlowRunReviewCheckpointService,
)
from eneo.flows.application.flow_run_terminalization import FlowRunTerminalizer
from eneo.flows.application.flow_transcript_corrections_service import (
    FlowTranscriptCorrectionsService,
)
from eneo.flows.application.flow_transcript_regeneration_service import (
    FlowTranscriptRegenerationService,
)
from eneo.flows.application.flow_transcript_source_service import (
    FlowTranscriptSourceService,
)
from eneo.flows.application.flow_transcript_words_service import (
    FlowTranscriptWordsService,
)
from eneo.flows.flow_run_contract_service import FlowRunContractService
from eneo.flows.flow_runtime_file_service import FlowRuntimeFileService
from eneo.flows.flow_runtime_upload_repo import FlowRuntimeUploadRepository
from eneo.flows.flow_template_asset_repo import FlowTemplateAssetRepository
from eneo.flows.flow_template_asset_service import FlowTemplateAssetService
from eneo.flows.infrastructure.flow_provider_call_repo import (
    FlowProviderCallRepository,
)
from eneo.flows.infrastructure.flow_retention_hold_repo import (
    FlowRetentionHoldRepository,
)
from eneo.flows.infrastructure.flow_run_audit_outbox_repo import (
    FlowRunAuditOutboxRepository,
)
from eneo.flows.infrastructure.flow_run_retention_policy_repo import (
    FlowRunRetentionPolicyRepository,
)
from eneo.flows.infrastructure.flow_run_review_checkpoint_repo import (
    FlowRunReviewCheckpointRepository,
)
from eneo.flows.infrastructure.flow_run_starter_repo import FlowRunStarterRepository
from eneo.flows.infrastructure.flow_run_webhook_delivery_repo import (
    FlowRunWebhookDeliveryRepository,
)
from eneo.flows.infrastructure.flow_suggestion_dismissal_repo import (
    FlowSuggestionDismissalRepository,
)
from eneo.flows.infrastructure.flow_suggestion_evidence_repo import (
    FlowSuggestionEvidenceRepository,
)
from eneo.flows.infrastructure.flow_transcript_corrections_repo import (
    FlowTranscriptCorrectionsRepository,
)
from eneo.flows.infrastructure.flow_transcript_source_repo import (
    FlowTranscriptSourceRepository,
)
from eneo.flows.infrastructure.flow_transcript_words_repo import (
    FlowTranscriptWordsRepository,
)
from eneo.flows.infrastructure.published_tool_usage import PublishedToolUsageReader
from eneo.flows.runtime.flow_webhook_delivery import FlowRunWebhookDeliveryService
from eneo.flows.runtime.http_runtime import FlowHttpRuntimeHelper
from eneo.flows.runtime.live_transcription.service import (
    LiveTranscriptionSessionService,
)
from eneo.flows.runtime.live_transcription.tickets import LiveTranscriptionTicketStore
from eneo.flows.runtime.platform_execution_backend import PlatformFlowExecutionBackend
from eneo.flows.variable_resolver import FlowVariableResolver
from eneo.governance_policy.application.effective_config_service import (
    EffectiveConfigService,
)
from eneo.governance_policy.application.governance_policy_service import (
    GovernancePolicyService,
)
from eneo.governance_policy.infrastructure.governance_policy_repo_impl import (
    GovernancePolicyRepoImpl,
)
from eneo.governance_policy.presentation.governance_policy_assembler import (
    GovernancePolicyAssembler,
)
from eneo.group_chat.application.group_chat_service import GroupChatService
from eneo.group_chat.infrastructure.group_chat_repo import GroupChatRepository
from eneo.group_chat.presentation.assemblers.group_chat_assembler import (
    GroupChatAssembler,
)
from eneo.groups_legacy.group_repo import GroupRepository
from eneo.groups_legacy.group_service import GroupService
from eneo.help_assistants.application.helper_run_service import HelperRunService
from eneo.help_assistants.application.org_space_assistant_role_service import (
    OrgSpaceAssistantRoleService,
)
from eneo.help_assistants.domain.factory import HelperAssistantsFactory
from eneo.help_assistants.infrastructure.help_assistant_assignment_history_repo import (
    HelpAssistantAssignmentHistoryRepo,
)
from eneo.help_assistants.infrastructure.helper_run_repo import HelperRunRepo
from eneo.help_assistants.infrastructure.org_space_assistant_role_repo import (
    OrgSpaceAssistantRoleRepo,
)
from eneo.icons.icon_repo import IconRepository
from eneo.icons.icon_service import IconService
from eneo.image_models.application import ImageModelCRUDService
from eneo.image_models.domain import ImageModelRepository
from eneo.info_blobs.info_blob_chunk_repo import InfoBlobChunkRepo
from eneo.info_blobs.info_blob_repo import InfoBlobRepository
from eneo.info_blobs.info_blob_service import InfoBlobService
from eneo.info_blobs.text_processor import TextProcessor
from eneo.integration.application.integration_knowledge_service import (
    IntegrationKnowledgeService,
)
from eneo.integration.application.integration_preview_service import (
    IntegrationPreviewService,
)
from eneo.integration.application.integration_service import IntegrationService
from eneo.integration.application.oauth2_service import Oauth2Service
from eneo.integration.application.sharepoint_auth_router import SharePointAuthRouter
from eneo.integration.application.sharepoint_tree_service import (
    SharePointTreeService as AppSharePointTreeService,
)
from eneo.integration.application.tenant_integration_service import (
    TenantIntegrationService,
)
from eneo.integration.application.tenant_sharepoint_app_service import (
    TenantSharePointAppService,
)
from eneo.integration.application.user_integration_service import (
    UserIntegrationService,
)
from eneo.integration.infrastructure.auth_service.confluence_auth_service import (
    ConfluenceAuthService,
)
from eneo.integration.infrastructure.auth_service.org_token_provider import (
    OrgTokenProvider,
)
from eneo.integration.infrastructure.auth_service.service_account_auth_service import (
    ServiceAccountAuthService,
)
from eneo.integration.infrastructure.auth_service.sharepoint_auth_service import (
    SharepointAuthService,
)
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.content_service.confluence_content_service import (
    ConfluenceContentService,
)
from eneo.integration.infrastructure.content_service.sharepoint_content_service import (
    SharePointContentService,
)
from eneo.integration.infrastructure.mappers.integration_knowledge_mapper import (
    IntegrationKnowledgeMapper,
)
from eneo.integration.infrastructure.mappers.integration_mapper import (
    IntegrationMapper,
)
from eneo.integration.infrastructure.mappers.oauth_token_mapper import (
    OauthTokenMapper,
)
from eneo.integration.infrastructure.mappers.sharepoint_subscription_mapper import (
    SharePointSubscriptionMapper,
)
from eneo.integration.infrastructure.mappers.sync_log_mapper import (
    SyncLogMapper,
)
from eneo.integration.infrastructure.mappers.tenant_integration_mapper import (
    TenantIntegrationMapper,
)
from eneo.integration.infrastructure.mappers.tenant_sharepoint_app_mapper import (
    TenantSharePointAppMapper,
)
from eneo.integration.infrastructure.mappers.user_integration_mapper import (
    UserIntegrationMapper,
)
from eneo.integration.infrastructure.oauth_token_service import OauthTokenService
from eneo.integration.infrastructure.office_change_key_service import (
    OfficeChangeKeyService,
)
from eneo.integration.infrastructure.preview_service.confluence_preview_service import (
    ConfluencePreviewService,
)
from eneo.integration.infrastructure.preview_service.sharepoint_preview_service import (
    SharePointPreviewService,
)
from eneo.integration.infrastructure.repo_impl.integration_knowledge_repo_impl import (
    IntegrationKnowledgeRepoImpl,
)
from eneo.integration.infrastructure.repo_impl.integration_repo_impl import (
    IntegrationRepoImpl,
)
from eneo.integration.infrastructure.repo_impl.oauth_token_repo_impl import (
    OauthTokenRepoImpl,
)
from eneo.integration.infrastructure.repo_impl.sync_log_repo_impl import (
    SyncLogRepoImpl,
)
from eneo.integration.infrastructure.repo_impl.tenant_integration_repo_impl import (
    TenantIntegrationRepoImpl,
)
from eneo.integration.infrastructure.repo_impl.user_integration_repo_impl import (
    UserIntegrationRepoImpl,
)
from eneo.integration.infrastructure.sharepoint_subscription_repo_impl import (
    SharePointSubscriptionRepositoryImpl,
)
from eneo.integration.infrastructure.sharepoint_subscription_service import (
    SharePointSubscriptionService,
)
from eneo.integration.infrastructure.sharepoint_sync_progress import (
    SharePointSyncProgressStore,
)
from eneo.integration.infrastructure.sharepoint_webhook_service import (
    SharepointWebhookService,
)
from eneo.integration.infrastructure.tenant_sharepoint_app_repo_impl import (
    TenantSharePointAppRepositoryImpl,
)
from eneo.integration.presentation.assemblers.confluence_content_assembler import (
    ConfluenceContentAssembler,
)
from eneo.integration.presentation.assemblers.integration_assembler import (
    IntegrationAssembler,
)
from eneo.integration.presentation.assemblers.integration_knowledge_assembler import (
    IntegrationKnowledgeAssembler,
)
from eneo.integration.presentation.assemblers.tenant_integration_assembler import (
    TenantIntegrationAssembler,
)
from eneo.integration.presentation.assemblers.user_integration_assembler import (
    UserIntegrationAssembler,
)
from eneo.jobs.job_manager import job_manager
from eneo.jobs.job_repo import JobRepository
from eneo.jobs.job_service import JobService
from eneo.jobs.task_service import TaskService
from eneo.limits.limit_service import LimitService
from eneo.main.aiohttp_client import aiohttp_client
from eneo.main.config import get_settings
from eneo.main.logging import get_logger
from eneo.mcp_apps.infrastructure.repo_impl.mcp_app_view_repo_impl import (
    McpAppViewRepo,
)
from eneo.mcp_servers.application.mcp_server_service import MCPServerService
from eneo.mcp_servers.application.mcp_server_settings_service import (
    MCPServerSettingsService,
)
from eneo.mcp_servers.infrastructure.mappers.mcp_server_mapper import (
    MCPServerMapper,
    MCPServerToolMapper,
)
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_factory import (
    MCPProxySessionFactory,
)
from eneo.mcp_servers.infrastructure.repo_impl.mcp_server_repo_impl import (
    MCPServerRepoImpl,
)
from eneo.mcp_servers.infrastructure.repo_impl.mcp_server_tool_repo_impl import (
    MCPServerToolRepoImpl,
)
from eneo.mcp_servers.infrastructure.repo_impl.unattended_tool_facts_reader import (
    UnattendedToolFactsReader,
)
from eneo.mcp_servers.presentation.assemblers.mcp_server_assembler import (
    MCPServerAssembler,
    MCPServerSettingsAssembler,
)
from eneo.mcp_servers.presentation.assemblers.mcp_server_tool_assembler import (
    MCPServerToolAssembler,
)
from eneo.model_providers.infrastructure.model_provider_repository import (
    ModelProviderRepository,
)
from eneo.modules.module_auth import ModuleAuthBroker
from eneo.modules.module_installation_service import ModuleInstallationService
from eneo.modules.module_repo import ModuleRepository
from eneo.object_content.content_service import ObjectContentService
from eneo.object_content.runtime import object_content_runtime
from eneo.prompt_library.application.prompt_library_service import (
    PromptLibraryService,
)
from eneo.prompt_library.infrastructure.prompt_library_repo_impl import (
    PromptLibraryRepoImpl,
)
from eneo.prompt_library.presentation.prompt_library_assembler import (
    PromptLibraryAssembler,
)
from eneo.prompts.api.prompt_assembler import PromptAssembler
from eneo.prompts.prompt_factory import PromptFactory
from eneo.prompts.prompt_repo import PromptRepository
from eneo.prompts.prompt_service import PromptService
from eneo.questions.questions_repo import QuestionRepository
from eneo.redis.clients import redis_clients
from eneo.rerank_models.application import RerankModelCRUDService
from eneo.rerank_models.application.rerank_service import RerankService
from eneo.rerank_models.domain import RerankModelRepository
from eneo.roles.roles_repo import RolesRepository
from eneo.roles.roles_service import RolesService
from eneo.scim.repositories.token_repository import ScimTokenRepository
from eneo.scim.services.token_service import ScimTokenService
from eneo.security_classifications.application.security_classification_service import (
    SecurityClassificationService,
)
from eneo.security_classifications.domain.repositories.security_classification_repo_impl import (
    SecurityClassificationRepoImpl,
)
from eneo.services.service_repo import ServiceRepository
from eneo.services.service_runner import ServiceRunner
from eneo.services.service_service import ServiceService
from eneo.sessions.session_service import SessionService
from eneo.sessions.sessions_repo import SessionRepository
from eneo.settings.encryption_service import EncryptionService
from eneo.settings.setting_service import SettingService
from eneo.settings.settings_repo import SettingsRepository
from eneo.skills.application.organization_skill_service import (
    OrganizationSkillService,
)
from eneo.skills.application.skill_service import SkillService
from eneo.skills.infrastructure.skill_repo_impl import SkillRepoImpl
from eneo.skills.presentation.skill_assembler import SkillAssembler
from eneo.spaces.api.space_assembler import SpaceAssembler
from eneo.spaces.domain.resource_mover_service import ResourceMoverService
from eneo.spaces.space_factory import SpaceFactory
from eneo.spaces.space_init_service import SpaceInitService
from eneo.spaces.space_repo import SpaceRepository
from eneo.spaces.space_service import SpaceService
from eneo.storage.application.storage_services import StorageInfoService
from eneo.storage.domain.storage_factory import StorageInfoFactory
from eneo.storage.domain.storage_repo import StorageInfoRepository
from eneo.storage.presentation.storage_assembler import StorageInfoAssembler
from eneo.tasks.arq_adapter import ArqTaskEnqueuer
from eneo.tasks.routing import task_queue_routing
from eneo.templates.api.templates_assembler import TemplateAssembler
from eneo.templates.app_template.api.app_template_assembler import (
    AppTemplateAssembler,
)
from eneo.templates.app_template.app_template_factory import AppTemplateFactory
from eneo.templates.app_template.app_template_repo import AppTemplateRepository
from eneo.templates.app_template.app_template_service import AppTemplateService
from eneo.templates.assistant_template.api.assistant_template_assembler import (
    AssistantTemplateAssembler,
)
from eneo.templates.assistant_template.assistant_template_factory import (
    AssistantTemplateFactory,
)
from eneo.templates.assistant_template.assistant_template_repo import (
    AssistantTemplateRepository,
)
from eneo.templates.assistant_template.assistant_template_service import (
    AssistantTemplateService,
)
from eneo.templates.templates_service import TemplateService
from eneo.tenants.tenant import TenantInDB
from eneo.tenants.tenant_federation_service import TenantFederationService
from eneo.tenants.tenant_repo import TenantRepository
from eneo.tenants.tenant_service import TenantService
from eneo.token_usage.application.token_usage_service import TokenUsageService
from eneo.token_usage.infrastructure.token_usage_analyzer import TokenUsageAnalyzer
from eneo.token_usage.infrastructure.user_token_usage_analyzer import (
    UserTokenUsageAnalyzer,
)
from eneo.transcription_models.application import TranscriptionModelCRUDService
from eneo.transcription_models.application.transcription_model_migration_history_service import (  # noqa: E501
    TranscriptionModelMigrationHistoryService,
)
from eneo.transcription_models.application.transcription_model_migration_service import (  # noqa: E501
    TranscriptionModelMigrationService,
)
from eneo.transcription_models.domain import TranscriptionModelRepository
from eneo.transcription_models.domain.transcription_model_service import (
    TranscriptionModelService,
)
from eneo.transcription_models.infrastructure import TranscriptionModelEnableService
from eneo.user_groups.user_groups_repo import UserGroupsRepository
from eneo.user_groups.user_groups_service import UserGroupsService
from eneo.users.identity_binding_repo import IdentityBindingRepository
from eneo.users.user import UserInDB
from eneo.users.user_assembler import UserAssembler
from eneo.users.user_repo import UsersRepository
from eneo.users.user_service import UserService
from eneo.websites.application.crawl_scheduler_service import CrawlSchedulerService
from eneo.websites.application.website_crud_service import WebsiteCRUDService
from eneo.websites.domain.crawl_run_repo import CrawlRunRepository
from eneo.websites.domain.crawl_service import CrawlService
from eneo.websites.domain.website_sparse_repo import WebsiteSparseRepository
from eneo.websites.infrastructure.http_auth_encryption import (
    HttpAuthEncryptionService,
)
from eneo.websites.infrastructure.update_website_size_service import (
    UpdateWebsiteSizeService,
)
from eneo.websites.infrastructure.website_cleaner_service import WebsiteCleanerService
from eneo.websites.infrastructure.website_repo import WebsiteRepository
from eneo.whats_new.whats_new_repo import WhatsNewRepository
from eneo.whats_new.whats_new_service import WhatsNewService
from eneo.widgets.application.altcha_service import AltchaService
from eneo.widgets.application.visitor_identity import VisitorIdentity
from eneo.widgets.application.visitor_token_service import VisitorTokenService
from eneo.widgets.application.widget_ask_service import WidgetAskService
from eneo.widgets.application.widget_authentication_service import (
    WidgetAuthenticationService,
)
from eneo.widgets.application.widget_limits import (
    VisitorTokenRevocations,
    WidgetBudget,
    WidgetLimiter,
)
from eneo.widgets.application.widget_service import WidgetService
from eneo.widgets.application.widget_template_service import WidgetTemplateService
from eneo.widgets.infrastructure.widget_overview_repo_impl import (
    WidgetOverviewRepoImpl,
)
from eneo.widgets.infrastructure.widget_repo_impl import WidgetRepoImpl
from eneo.widgets.infrastructure.widget_template_repo_impl import (
    WidgetTemplateRepoImpl,
)
from eneo.widgets.infrastructure.widget_usage_repo_impl import WidgetUsageRepoImpl
from eneo.widgets.presentation.widget_assembler import WidgetAssembler
from eneo.worker.task_manager import TaskManager
from eneo.workflows.step_repo import StepRepository

_logger = get_logger(__name__)


def _build_crawl_engine() -> PythonCrawlEngine:
    settings = get_settings()
    return PythonCrawlEngine(
        global_concurrency=settings.crawl_global_http_concurrency,
        destination_policy=DestinationPolicy(
            block_private_networks=settings.crawler_block_private_networks
        ),
    )


def _build_encryption_service() -> EncryptionService:
    # NOTE: Must use get_settings() directly because the config provider chain is
    # never initialized — the encryption service is constructed before any DI wiring.
    settings = get_settings()
    key = settings.encryption_key
    if settings.testing:
        key = None
    _logger.debug(
        "Container: Initializing EncryptionService",
        extra={
            "encryption_key_present": bool(key),
            "testing_mode": settings.testing,
        },
    )
    return EncryptionService(key)


def _flow_http_request_timeout_seconds() -> float:
    return float(get_settings().flow_http_request_timeout_seconds)


def _flow_http_max_timeout_seconds() -> float:
    return float(get_settings().flow_http_max_timeout_seconds)


def _flow_http_allow_private_networks() -> bool:
    return bool(get_settings().flow_http_allow_private_networks)


def _object_content_service() -> ObjectContentService:
    return object_content_runtime.service


def _file_content_loader_for_session(session: AsyncSession) -> FileContentLoader:
    return FileContentLoader(
        FileRepository(session),
        _object_content_service(),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# SESSION PROXY PATTERN FOR SESSIONLESS CONTAINERS
# ═══════════════════════════════════════════════════════════════════════════════
# Problem: Long-running tasks (crawlers, 5-30 min) exhaust DB pool when holding
#          sessions for entire duration. Solution: "sessionless" containers that
#          only acquire sessions during explicit session_scope() blocks.
#
# Why ContextVar: Provides async-safe thread-local storage. Each coroutine gets
#                 its own session context, avoiding race conditions.
#
# Why SessionProxy: Allows dependency-injector to instantiate session-dependent
#                   services (like JobRepo) without failing type validation.
#                   The proxy delegates to the ContextVar at runtime.
# ═══════════════════════════════════════════════════════════════════════════════

# Context variable to hold the active session in a sessionless container environment
# This allows "Lazy" resolution of sessions only when a scope is active.
_active_session_ctx: ContextVar[AsyncSession | None] = ContextVar(
    "active_session_ctx", default=None
)


class SessionProxy:
    """A proxy that delegates to the active ContextVar session or raises a clear error.

    When injected into a sessionless container, this proxy allows dependencies
    to be instantiated without errors. Actual session access only happens when
    code runs inside a session_scope() block.

    Benefits over injecting None:
    - Services like JobRepo can be instantiated (no "None is not AsyncSession" error)
    - Clear runtime error if session accessed outside scope
    - Works transparently with existing service code
    """

    def __getattr__(self, name: str):
        session = _active_session_ctx.get()
        if session is None:
            raise RuntimeError(
                "No active session found! You are running in a sessionless container. "
                "You must wrap this call in 'async with Container.session_scope():' "
                "or pass the session explicitly via container.some_repo(session=session)."
            )
        return getattr(session, name)

    def __call__(self, *args: object, **kwargs: object) -> object:
        """Allow the proxy to be called if anyone tries to invoke it."""
        session = _active_session_ctx.get()
        if session is None:
            raise RuntimeError(
                "Cannot call SessionProxy without active session scope. "
                "Wrap your code in 'async with Container.session_scope():'."
            )
        # AsyncSession is not callable; the runtime check above prevents reaching
        # this branch in practice. Pyright still flags both the call and the
        # unknown return, so we suppress both rules.
        return session(*args, **kwargs)  # pyright: ignore[reportCallIssue, reportUnknownVariableType]


class Container(containers.DeclarativeContainer):
    __self__: providers.Self["Container"] = providers.Self()

    # Configuration
    config = providers.Configuration()

    # Objects
    # CRITICAL FIX: Removed `instance_of=AsyncSession` strict type check.
    # In sessionless containers (for long-running tasks), we inject a SessionProxy
    # which would fail the 'instance_of' validation. Removing the type check allows
    # the container to instantiate dependencies (like JobRepo) with the Proxy,
    # and validation happens at runtime when the session is actually used.
    # This fixes the "None is not an instance of AsyncSession" error in crawl_task.
    session = providers.Dependency()
    user = providers.Dependency(instance_of=UserInDB)
    tenant = providers.Dependency(instance_of=TenantInDB)
    upload_admission = providers.Dependency(default=providers.Object(None))
    aiohttp_client = providers.Object(aiohttp_client)

    # Encryption service (singleton - shared across all repositories)
    # NOTE: Must use get_settings() directly because config provider is never populated
    # The config.settings provider chain is never initialized, so we use get_settings() module singleton
    encryption_service: providers.Singleton[EncryptionService] = providers.Singleton(
        _build_encryption_service
    )

    # The process's command client (eneo.redis.clients): every container shares
    # its pool, and resolving it outside the process's lifetime is refused.
    redis_client = providers.Callable(redis_clients.commands)
    # Factories
    prompt_factory = providers.Factory(PromptFactory)
    assistant_template_factory = providers.Factory(AssistantTemplateFactory)
    app_template_factory = providers.Factory(AppTemplateFactory)
    feature_flag_factory = providers.Factory(FeatureFlagFactory)
    helper_assistants_factory = providers.Factory(HelperAssistantsFactory)

    # App factory must be defined before it's used by the space factory
    app_factory = providers.Factory(
        AppFactory, app_template_factory=app_template_factory
    )

    # Assistant factory must be defined before it's used by the space factory
    assistant_factory = providers.Factory(
        AssistantFactory,
        prompt_factory=prompt_factory,
        assistant_template_factory=assistant_template_factory,
    )

    # Space factory now depends on assistant_factory and app_factory
    space_factory = providers.Factory(
        SpaceFactory,
        assistant_factory=assistant_factory,
        app_factory=app_factory,
    )

    storage_info_factory = providers.Factory(StorageInfoFactory)
    app_run_factory = providers.Factory(AppRunFactory)

    actor_factory = providers.Factory(ActorFactory)

    # Managers
    actor_manager = providers.Factory(ActorManager, user=user, factory=actor_factory)

    # Assemblers
    prompt_assembler = providers.Factory(PromptAssembler, user=user)
    assistant_assembler = providers.Factory(
        AssistantAssembler, user=user, prompt_assembler=prompt_assembler
    )
    group_chat_assembler = providers.Factory(GroupChatAssembler)
    completion_model_assembler = providers.Factory(CompletionModelAssembler)
    integration_knowledge_assembler = providers.Factory(IntegrationKnowledgeAssembler)
    space_assembler = providers.Factory(
        SpaceAssembler,
        user=user,
        assistant_assembler=assistant_assembler,
        completion_model_assembler=completion_model_assembler,
        actor_manager=actor_manager,
    )
    storage_assembler = providers.Factory(StorageInfoAssembler)
    app_assembler = providers.Factory(
        AppAssembler,
        user=user,
        prompt_assembler=prompt_assembler,
        upload_admission=upload_admission,
    )
    app_run_assembler = providers.Factory(AppRunAssembler)
    app_template_assembler = providers.Factory(AppTemplateAssembler)
    assistant_template_assembler = providers.Factory(AssistantTemplateAssembler)
    template_assembler = providers.Factory(
        TemplateAssembler,
        app_assembler=AppTemplateAssembler,
        assistant_assembler=AssistantTemplateAssembler,
    )

    user_assembler = providers.Factory(UserAssembler)

    confluence_content_assembler = providers.Factory(ConfluenceContentAssembler)
    integration_assembler = providers.Factory(IntegrationAssembler)
    tenant_integration_assembler = providers.Factory(TenantIntegrationAssembler)
    user_integration_assembler = providers.Factory(UserIntegrationAssembler)

    # MCP assemblers
    mcp_server_assembler = providers.Factory(
        MCPServerAssembler, encryption_service=encryption_service, user=user
    )
    mcp_server_settings_assembler = providers.Factory(
        MCPServerSettingsAssembler, encryption_service=encryption_service, user=user
    )
    mcp_server_tool_assembler = providers.Factory(MCPServerToolAssembler)

    # Mappers for integration domain
    integration_mapper = providers.Factory(IntegrationMapper)
    tenant_integration_mapper = providers.Factory(TenantIntegrationMapper)
    user_integration_mapper = providers.Factory(UserIntegrationMapper)
    integration_knowledge_mapper = providers.Factory(IntegrationKnowledgeMapper)
    confluence_token_mapper = providers.Factory(
        OauthTokenMapper, encryption_service=encryption_service
    )
    sync_log_mapper = providers.Factory(SyncLogMapper)
    sharepoint_subscription_mapper = providers.Factory(SharePointSubscriptionMapper)

    # SharePoint app mapper uses the same encryption service as tenant credentials
    tenant_sharepoint_app_mapper = providers.Factory(
        TenantSharePointAppMapper, encryption_service=encryption_service
    )

    # MCP mappers
    mcp_server_mapper = providers.Factory(MCPServerMapper)
    mcp_server_tool_mapper = providers.Factory(MCPServerToolMapper)

    # HTTP auth encryption service
    http_auth_encryption_service = providers.Factory(HttpAuthEncryptionService)

    # Repositories
    user_repo = providers.Factory(UsersRepository, session=session)
    identity_binding_repo = providers.Factory(
        IdentityBindingRepository, session=session
    )
    tenant_repo: providers.Factory[TenantRepository] = providers.Factory(
        TenantRepository, session=session, encryption_service=encryption_service
    )
    settings_repo = providers.Factory(SettingsRepository, session=session)
    whats_new_repo = providers.Factory(WhatsNewRepository, session=session)
    prompt_repo = providers.Factory(
        PromptRepository, session=session, factory=prompt_factory
    )
    prompt_library_repo = providers.Factory(PromptLibraryRepoImpl, session=session)
    prompt_library_assembler = providers.Factory(PromptLibraryAssembler)
    skill_repo = providers.Factory(SkillRepoImpl, session=session)
    skill_assembler = providers.Factory(SkillAssembler)
    governance_policy_repo = providers.Factory(
        GovernancePolicyRepoImpl, session=session
    )
    governance_policy_assembler = providers.Factory(GovernancePolicyAssembler)
    widget_repo = providers.Factory(WidgetRepoImpl, session=session)
    widget_template_repo = providers.Factory(WidgetTemplateRepoImpl, session=session)
    widget_overview_repo = providers.Factory(WidgetOverviewRepoImpl, session=session)
    widget_assembler = providers.Factory(WidgetAssembler)
    widget_usage_repo = providers.Factory(WidgetUsageRepoImpl, session=session)
    widget_visitor_token_service = providers.Factory(VisitorTokenService)
    widget_visitor_identity = providers.Factory(VisitorIdentity)
    widget_altcha_service = providers.Factory(AltchaService, redis_client=redis_client)
    widget_limiter = providers.Factory(WidgetLimiter, redis_client=redis_client)
    widget_token_revocations = providers.Factory(
        VisitorTokenRevocations, redis_client=redis_client
    )
    widget_budget = providers.Factory(WidgetBudget)
    org_space_assistant_role_repo = providers.Factory(
        OrgSpaceAssistantRoleRepo,
        session=session,
        factory=helper_assistants_factory,
    )
    help_assistant_assignment_history_repo = providers.Factory(
        HelpAssistantAssignmentHistoryRepo,
        session=session,
        factory=helper_assistants_factory,
    )
    helper_run_repo = providers.Factory(
        HelperRunRepo,
        session=session,
        factory=helper_assistants_factory,
    )
    model_provider_repository = providers.Factory(
        ModelProviderRepository, session=session, tenant_id=user.provided.tenant_id
    )

    api_key_v2_repo = providers.Factory(ApiKeysV2Repository, session=session)
    group_repo = providers.Factory(GroupRepository, session=session)
    info_blob_repo = providers.Factory(InfoBlobRepository, session=session)
    job_repo = providers.Factory(JobRepository, session=session)
    allowed_origin_repo = providers.Factory(AllowedOriginRepository, session=session)
    role_repo = providers.Factory(RolesRepository, session=session)
    completion_model_repo = providers.Factory(
        CompletionModelsRepository, session=session
    )
    # TODO: rename when the first repo is not used anymore
    completion_model_repo2 = providers.Factory(
        CompletionModelRepository, session=session, tenant=tenant
    )
    embedding_model_repo2 = providers.Factory(
        EmbeddingModelRepository, session=session, tenant=tenant
    )
    transcription_model_repo = providers.Factory(
        TranscriptionModelRepository, session=session, tenant=tenant
    )
    image_model_repo = providers.Factory(
        ImageModelRepository, session=session, tenant=tenant
    )
    rerank_model_repo = providers.Factory(
        RerankModelRepository, session=session, user=user
    )
    embedding_model_repo = providers.Factory(
        AdminEmbeddingModelsService, session=session
    )
    website_sparse_repo = providers.Factory(WebsiteSparseRepository, session=session)
    integration_knowledge_repo = providers.Factory(
        IntegrationKnowledgeRepoImpl,
        session=session,
        mapper=integration_knowledge_mapper,
        embedding_model_repo=embedding_model_repo2,
    )
    sharepoint_subscription_repo = providers.Factory(
        SharePointSubscriptionRepositoryImpl,
        session=session,
        mapper=sharepoint_subscription_mapper,
    )
    tenant_sharepoint_app_repo = providers.Factory(
        TenantSharePointAppRepositoryImpl,
        session=session,
        mapper=tenant_sharepoint_app_mapper,
    )
    integration_repo = providers.Factory(
        IntegrationRepoImpl, session=session, mapper=integration_mapper
    )
    tenant_integration_repo = providers.Factory(
        TenantIntegrationRepoImpl, session=session, mapper=tenant_integration_mapper
    )
    user_integration_repo = providers.Factory(
        UserIntegrationRepoImpl, session=session, mapper=user_integration_mapper
    )
    oauth_token_repo = providers.Factory(
        OauthTokenRepoImpl, session=session, mapper=confluence_token_mapper
    )

    # MCP repositories
    mcp_server_repo = providers.Factory(
        MCPServerRepoImpl, session=session, mapper=mcp_server_mapper
    )
    mcp_server_tool_repo = providers.Factory(
        MCPServerToolRepoImpl, session=session, mapper=mcp_server_tool_mapper
    )
    mcp_app_view_repo = providers.Factory(McpAppViewRepo, session=session)

    sync_log_repo = providers.Factory(
        SyncLogRepoImpl, session=session, mapper=sync_log_mapper
    )

    transcription_model_enable_service = providers.Factory(
        TranscriptionModelEnableService, session=session
    )
    object_content_service = providers.Callable(_object_content_service)
    file_repo = providers.Factory(FileRepository, session=session)
    file_content_loader = providers.Factory(
        FileContentLoader,
        repo=file_repo,
        object_content=object_content_service,
    )
    assistant_repo = providers.Factory(
        AssistantRepository,
        session=session,
        factory=assistant_factory,
        file_repo=file_repo,
        file_content_loader=file_content_loader,
        completion_model_repo=completion_model_repo2,
    )

    info_blob_chunk_repo = providers.Factory(InfoBlobChunkRepo, session=session)

    step_repo = providers.Factory(StepRepository, session=session)
    user_groups_repo = providers.Factory(UserGroupsRepository, session=session)
    # Whether the principal may read the files users uploaded to conversations:
    # an API key needs its ``files`` read grant. The repositories that hydrate
    # a conversation's turns or an App run's inputs leave those uploads out
    # otherwise.
    user_uploads_readable = providers.Callable(may_read_user_uploads, user=user)
    analysis_repo = providers.Factory(
        AnalysisRepository,
        session=session,
        file_content_loader=file_content_loader,
        include_user_uploads=user_uploads_readable,
    )
    session_repo = providers.Factory(
        SessionRepository,
        session=session,
        file_content_loader=file_content_loader,
        include_user_uploads=user_uploads_readable,
    )
    question_repo = providers.Factory(
        QuestionRepository,
        session=session,
        file_content_loader=file_content_loader,
        include_user_uploads=user_uploads_readable,
    )
    crawl_run_repo = providers.Factory(CrawlRunRepository, session=session)
    flow_repo = providers.Factory(
        FlowRepository,
        session=session,
    )
    flow_run_retention_policy_repo = providers.Factory(
        FlowRunRetentionPolicyRepository,
        session=session,
    )
    flow_retention_hold_repo = providers.Factory(
        FlowRetentionHoldRepository,
        session=session,
    )
    flow_version_repo = providers.Factory(
        FlowVersionRepository,
        session=session,
    )
    published_tool_usage_reader = providers.Factory(
        PublishedToolUsageReader,
        session=session,
    )
    flow_template_asset_repo = providers.Factory(
        FlowTemplateAssetRepository,
        session=session,
    )
    flow_run_audit_outbox_repo = providers.Factory(
        FlowRunAuditOutboxRepository,
        session=session,
    )
    flow_run_webhook_delivery_repo = providers.Factory(
        FlowRunWebhookDeliveryRepository,
        session=session,
    )
    flow_runtime_upload_repo = providers.Factory(
        FlowRuntimeUploadRepository,
        session=session,
    )
    flow_run_repo = providers.Factory(
        FlowRunRepository,
        session=session,
        audit_outbox_repo=flow_run_audit_outbox_repo,
    )
    flow_provider_call_repo = providers.Factory(
        FlowProviderCallRepository,
        session=session,
    )
    flow_suggestion_evidence_repo = providers.Factory(
        FlowSuggestionEvidenceRepository,
        session=session,
    )
    flow_suggestion_dismissal_repo = providers.Factory(
        FlowSuggestionDismissalRepository,
        session=session,
    )
    flow_run_starter_repo = providers.Factory(
        FlowRunStarterRepository,
        session=session,
    )
    flow_run_review_checkpoint_repo = providers.Factory(
        FlowRunReviewCheckpointRepository,
        session=session,
        audit_outbox_repo=flow_run_audit_outbox_repo,
    )
    flow_transcript_corrections_repo = providers.Factory(
        FlowTranscriptCorrectionsRepository,
        session=session,
    )
    flow_transcript_words_repo = providers.Factory(
        FlowTranscriptWordsRepository,
        session=session,
    )
    flow_transcript_source_repo = providers.Factory(
        FlowTranscriptSourceRepository,
        session=session,
    )
    flow_run_terminalizer = providers.Factory(
        FlowRunTerminalizer,
        flow_run_repo=flow_run_repo,
        audit_outbox_repo=flow_run_audit_outbox_repo,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
    )
    flow_review_expiry_reconciler = providers.Factory(
        FlowReviewExpiryReconciler,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
        flow_run_terminalizer=flow_run_terminalizer,
    )
    platform_task_enqueuer = providers.Singleton(
        ArqTaskEnqueuer,
        job_manager=providers.Object(job_manager),
        routing=providers.Callable(task_queue_routing),
    )
    flow_execution_backend = providers.Factory(
        PlatformFlowExecutionBackend,
        task_enqueuer=platform_task_enqueuer,
    )

    storage_repo = providers.Factory(
        StorageInfoRepository, user=user, session=session, factory=storage_info_factory
    )
    app_repo = providers.Factory(
        AppRepository,
        session=session,
        factory=app_factory,
        file_content_loader=file_content_loader,
        file_repo=file_repo,
        prompt_repo=prompt_repo,
        transcription_model_repo=transcription_model_repo,
    )
    app_run_repo = providers.Factory(
        AppRunRepository,
        session=session,
        factory=app_run_factory,
        file_repo=file_repo,
        include_user_uploads=user_uploads_readable,
    )
    service_repo = providers.Factory(
        ServiceRepository,
        session=session,
        completion_model_repo=completion_model_repo2,
    )
    space_repo = providers.Factory(
        SpaceRepository,
        tenant=tenant,
        user=user,
        factory=space_factory,
        file_content_loader=file_content_loader,
        session=session,
        completion_model_repo=completion_model_repo2,
        transcription_model_repo=transcription_model_repo,
        embedding_model_repo=embedding_model_repo2,
        http_auth_encryption=http_auth_encryption_service,
    )
    group_chat_repo = providers.Factory(GroupChatRepository, session=session)
    tenant_scoped_space_repo = providers.Factory(
        SpaceRepository,
        tenant=tenant,
        factory=space_factory,
        file_content_loader=file_content_loader,
        session=session,
        completion_model_repo=completion_model_repo2,
        transcription_model_repo=transcription_model_repo,
        embedding_model_repo=embedding_model_repo2,
        http_auth_encryption=http_auth_encryption_service,
    )
    website_repo = providers.Factory(
        WebsiteRepository,
        session=session,
        http_auth_encryption=http_auth_encryption_service,
    )

    app_template_repo = providers.Factory(
        AppTemplateRepository, factory=app_template_factory, session=session
    )
    assistant_template_repo = providers.Factory(
        AssistantTemplateRepository, factory=assistant_template_factory, session=session
    )
    feature_flag_repo = providers.Factory(FeatureFlagRepository, db_session=session)

    module_repo = providers.Factory(ModuleRepository, session=session)

    security_classification_repo = providers.Factory(
        SecurityClassificationRepoImpl,
        session=session,
        user=user,
    )
    document_template_repo = providers.Factory(
        DocumentTemplateRepository, session=session
    )

    # Audit logging
    audit_log_repo = providers.Factory(
        AuditLogRepositoryImpl,
        session=session,
    )
    audit_config_repo = providers.Factory(
        AuditConfigRepositoryImpl,
        session=session,
    )
    audit_config_service = providers.Factory(
        AuditConfigService,
        repository=audit_config_repo,
    )
    audit_session_service = providers.Factory(
        AuditSessionService,
    )
    # Feature flag service for audit logging and other toggles
    feature_flag_service = providers.Factory(
        FeatureFlagService,
        feature_flag_repo=feature_flag_repo,
    )
    audit_service = providers.Factory(
        AuditService,
        repository=audit_log_repo,
        audit_config_service=audit_config_service,
        feature_flag_service=feature_flag_service,
        session=session,
    )
    tenant_federation_service = providers.Factory(
        TenantFederationService,
        tenant_repo=tenant_repo,
        encryption_service=encryption_service,
        audit_service=audit_service,
    )
    flow_run_retention_policy_service = providers.Factory(
        FlowRunRetentionPolicyService,
        user=user,
        repository=flow_run_retention_policy_repo,
        audit_service=audit_service,
        space_repo=space_repo,
        actor_manager=actor_manager,
    )
    flow_retention_hold_service = providers.Factory(
        FlowRetentionHoldService,
        user=user,
        repository=flow_retention_hold_repo,
        audit_service=audit_service,
    )

    # Completion model adapters
    context_builder = providers.Factory(ContextBuilder)
    completion_service = providers.Factory(
        CompletionService,
        context_builder=context_builder,
        tenant=tenant,
        user=user,
        config=config,
        encryption_service=encryption_service,
        session=session,
        redis_client=redis_client,
        mcp_server_tool_repo=mcp_server_tool_repo,
        audit_service=audit_service,
    )

    # Datastore
    create_embeddings_service = providers.Factory(
        CreateEmbeddingsService,
        tenant=tenant,
        user=user,
        config=config,
        encryption_service=encryption_service,
        session=session,
    )
    datastore = providers.Factory(
        Datastore,
        tenant_id=tenant.provided.id,
        create_embeddings_service=create_embeddings_service,
        info_blob_chunk_repo=info_blob_chunk_repo,
    )
    text_extractor = providers.Factory(TextExtractor)
    image_extractor = providers.Factory(ImageExtractor)

    # Services
    references_service = providers.Factory(
        ReferencesService,
        info_blobs_repo=info_blob_repo,
        datastore=datastore,
    )
    ai_models_service = providers.Factory(
        AIModelsService,
        user=user,
        embedding_model_repo=embedding_model_repo,
        completion_model_repo=completion_model_repo,
        tenant_repo=tenant_repo,
    )
    completion_model_crud_service = providers.Factory(
        CompletionModelCRUDService,
        user=user,
        completion_model_repo=completion_model_repo2,
        security_classification_repo=security_classification_repo,
    )
    transcription_model_crud_service = providers.Factory(
        TranscriptionModelCRUDService,
        user=user,
        transcription_model_repo=transcription_model_repo,
        security_classification_repo=security_classification_repo,
    )
    image_model_crud_service = providers.Factory(
        ImageModelCRUDService,
        user=user,
        image_model_repo=image_model_repo,
        security_classification_repo=security_classification_repo,
    )
    rerank_model_crud_service = providers.Factory(
        RerankModelCRUDService,
        user=user,
        rerank_model_repo=rerank_model_repo,
        security_classification_repo=security_classification_repo,
    )
    rerank_service = providers.Factory(
        RerankService,
        session=session,
        user=user,
        rerank_model_repo=rerank_model_repo,
        encryption_service=encryption_service,
    )
    embedding_model_crud_service = providers.Factory(
        EmbeddingModelCRUDService,
        user=user,
        embedding_model_repo=embedding_model_repo2,
        security_classification_repo=security_classification_repo,
    )
    completion_model_service = providers.Factory(
        CompletionModelService,
        completion_model_repo=completion_model_repo2,
    )
    completion_model_usage_service = providers.Factory(
        CompletionModelUsageService,
        session=session,
        completion_model_repo=completion_model_repo2,
    )
    completion_model_migration_service = providers.Factory(
        CompletionModelMigrationService,
        session=session,
        completion_model_repo=completion_model_repo2,
        usage_service=completion_model_usage_service,
    )
    completion_model_migration_history_service = providers.Factory(
        CompletionModelMigrationHistoryService,
        session=session,
    )
    transcription_model_migration_service = providers.Factory(
        TranscriptionModelMigrationService,
        session=session,
        transcription_model_repo=transcription_model_repo,
    )
    transcription_model_migration_history_service = providers.Factory(
        TranscriptionModelMigrationHistoryService,
        session=session,
    )
    transcription_model_service = providers.Factory(
        TranscriptionModelService,
        transcription_model_repo=transcription_model_repo,
    )
    auth_service = providers.Factory(AuthService)
    flow_run_audit_outbox_delivery_service = providers.Factory(
        FlowRunAuditOutboxDeliveryService,
        audit_outbox_repo=flow_run_audit_outbox_repo,
        audit_log_repo=audit_log_repo,
    )
    flow_http_runtime = providers.Factory(
        FlowHttpRuntimeHelper,
        variable_resolver=providers.Factory(FlowVariableResolver),
        request_timeout_seconds=providers.Callable(_flow_http_request_timeout_seconds),
        max_timeout_seconds=providers.Callable(_flow_http_max_timeout_seconds),
        allow_private_networks=providers.Callable(_flow_http_allow_private_networks),
    )
    flow_run_webhook_delivery_service = providers.Factory(
        FlowRunWebhookDeliveryService,
        webhook_delivery_repo=flow_run_webhook_delivery_repo,
        flow_repo=flow_repo,
        flow_run_repo=flow_run_repo,
        flow_version_repo=flow_version_repo,
        flow_run_terminalizer=flow_run_terminalizer,
        encryption_service=encryption_service,
        audit_service=audit_service,
        user_repo=user_repo,
        api_key_repo=api_key_v2_repo,
        tenant_repo=tenant_repo,
        http_runtime=flow_http_runtime,
        file_repo=file_repo,
        # Built only when a run result has files to read.
        object_content=object_content_service.provider,
    )
    browser_session_service = providers.Factory(
        BrowserSessionService,
        session=session,
        auth_service=auth_service,
        audit_service=audit_service,
    )
    scim_token_repository = providers.Factory(
        ScimTokenRepository,
        session=session,
    )
    scim_token_service = providers.Factory(
        ScimTokenService,
        repository=scim_token_repository,
        audit_service=audit_service,
    )
    tenant_service = providers.Factory(
        TenantService,
        repo=tenant_repo,
        completion_model_repo=completion_model_repo,
        embedding_model_repo=embedding_model_repo,
        transcription_model_enable_service=transcription_model_enable_service,
        role_repo=role_repo,
        audit_service=audit_service,
    )
    security_classification_service = providers.Factory(
        SecurityClassificationService,
        user=user,
        repo=security_classification_repo,
        tenant_service=tenant_service,
    )
    document_template_service = providers.Factory(
        DocumentTemplateService, user=user, repo=document_template_repo
    )
    api_key_scope_revoker = providers.Factory(
        ApiKeyScopeRevoker,
        api_key_repo=api_key_v2_repo,
        audit_service=audit_service,
        user=user,
    )
    api_key_auth_resolver = providers.Factory(
        ApiKeyAuthResolver,
        api_key_repo=api_key_v2_repo,
    )
    audit_export_service = providers.Factory(
        AuditExportService,
        repository=audit_log_repo,
    )
    retention_service = providers.Factory(
        RetentionService,
        session=session,
    )
    icon_repo = providers.Factory(
        IconRepository,
        session=session,
    )
    space_service = providers.Factory(
        SpaceService,
        user=user,
        repo=space_repo,
        factory=space_factory,
        user_repo=user_repo,
        user_groups_repo=user_groups_repo,
        embedding_model_crud_service=embedding_model_crud_service,
        completion_model_crud_service=completion_model_crud_service,
        transcription_model_crud_service=transcription_model_crud_service,
        completion_model_service=completion_model_service,
        transcription_model_service=transcription_model_service,
        actor_manager=actor_manager,
        security_classification_service=security_classification_service,
        icon_repo=icon_repo,
        api_key_scope_revoker=api_key_scope_revoker,
        audit_service=audit_service,
    )
    skill_service = providers.Factory(
        SkillService,
        user=user,
        repo=skill_repo,
        space_service=space_service,
        actor_manager=actor_manager,
    )
    api_key_policy_service = providers.Factory(
        ApiKeyPolicyService,
        api_key_repo=api_key_v2_repo,
        space_service=space_service,
        user=user,
    )
    api_key_rate_limiter = providers.Factory(
        ApiKeyRateLimiter,
        redis_client=redis_client,
    )
    api_key_lifecycle_service = providers.Factory(
        ApiKeyLifecycleService,
        api_key_repo=api_key_v2_repo,
        policy_service=api_key_policy_service,
        audit_service=audit_service,
        user=user,
    )
    api_key_maintenance_service = providers.Factory(
        ApiKeyMaintenanceService,
        api_key_repo=api_key_v2_repo,
        tenant_repo=tenant_repo,
        audit_service=audit_service,
    )
    storage_service = providers.Factory(StorageInfoService, repo=storage_repo)
    job_service = providers.Factory(
        JobService,
        user=user,
        job_repo=job_repo,
    )
    file_size_service = providers.Factory(
        FileSizeService,
    )
    icon_service = providers.Factory(
        IconService,
        icon_repo=icon_repo,
        file_size_service=file_size_service,
        object_content=object_content_service,
        upload_admission=upload_admission,
    )
    quota_service = providers.Factory(
        QuotaService, user=user, info_blob_repo=info_blob_repo
    )
    task_service = providers.Factory(
        TaskService,
        user=user,
        file_size_service=file_size_service,
        job_service=job_service,
        object_content=object_content_service,
        upload_admission=upload_admission,
    )
    group_service = providers.Factory(
        GroupService,
        user=user,
        repo=group_repo,
        space_repo=space_repo,
        tenant_repo=tenant_repo,
        info_blob_repo=info_blob_repo,
        ai_models_service=ai_models_service,
        space_service=space_service,
        actor_manager=actor_manager,
        task_service=task_service,
    )
    collection_crud_service = providers.Factory(
        CollectionCRUDService,
        user=user,
        space_service=space_service,
        actor_manager=actor_manager,
        group_service=group_service,
    )
    allowed_origin_service = providers.Factory(
        AllowedOriginService,
        user=user,
        repo=allowed_origin_repo,
    )
    whats_new_service = providers.Factory(
        WhatsNewService,
        user=user,
        repo=whats_new_repo,
    )
    role_service = providers.Factory(
        RolesService, user=user, repo=role_repo, user_repo=user_repo
    )
    settings_service = providers.Factory(
        SettingService,
        user=user,
        repo=settings_repo,
        ai_models_service=ai_models_service,
        feature_flag_service=feature_flag_service,
        tenant_repo=tenant_repo,
        audit_service=audit_service,
        skill_repo=skill_repo,
        upload_admission=upload_admission,
    )
    crawl_service = providers.Factory(
        CrawlService,
        repo=crawl_run_repo,
        job_service=job_service,
    )
    crawl_scheduler_service = providers.Factory(
        CrawlSchedulerService, website_sparse_repo=website_sparse_repo
    )
    update_website_size_service = providers.Factory(
        UpdateWebsiteSizeService,
        session=session,
    )
    website_cleaner_service = providers.Factory(
        WebsiteCleanerService,
        session=session,
    )
    website_crud_service = providers.Factory(
        WebsiteCRUDService,
        user=user,
        space_service=space_service,
        website_repo=website_repo,
        space_repo=space_repo,
        crawl_run_repo=crawl_run_repo,
        actor_manager=actor_manager,
        crawl_service=crawl_service,
    )
    info_blob_service = providers.Factory(
        InfoBlobService,
        repo=info_blob_repo,
        space_repo=space_repo,
        user=user,
        quota_service=quota_service,
        update_website_size_service=update_website_size_service,
        group_service=group_service,
        space_service=space_service,
        actor_manager=actor_manager,
        datastore=datastore,
        object_content=object_content_service,
    )
    prompt_service = providers.Factory(
        PromptService,
        user=user,
        repo=prompt_repo,
        factory=prompt_factory,
        space_repo=space_repo,
        actor_manager=actor_manager,
    )
    prompt_library_service = providers.Factory(
        PromptLibraryService,
        user=user,
        repo=prompt_library_repo,
        governance_policy_repo=governance_policy_repo,
    )
    file_protocol = providers.Factory(
        FileProtocol,
        file_size_service=file_size_service,
        text_extractor=text_extractor,
        image_extractor=image_extractor,
    )
    file_service = providers.Factory(
        FileService,
        user=user,
        owner=providers.Object(None),
        repo=file_repo,
        protocol=file_protocol,
        object_content=object_content_service,
        upload_admission=upload_admission,
        audit_service=audit_service,
    )
    widget_template_service = providers.Factory(
        WidgetTemplateService,
        user=user,
        repo=widget_template_repo,
        widget_repo=widget_repo,
        icon_repo=icon_repo,
    )
    assistant_template_service = providers.Factory(
        AssistantTemplateService,
        repo=assistant_template_repo,
        factory=assistant_template_factory,
        feature_flag_service=feature_flag_service,
        session=session,
        user=user,
    )
    mcp_proxy_session_factory = providers.Factory(
        MCPProxySessionFactory,
        encryption_service=encryption_service,
    )
    session_service = providers.Factory(
        SessionService,
        user=user,
        space_repo=space_repo,
        actor_manager=actor_manager,
        question_repo=question_repo,
        session_repo=session_repo,
        file_service=file_service,
        file_content_loader_factory=providers.Object(_file_content_loader_for_session),
        include_user_uploads=user_uploads_readable,
    )
    resource_mover_service = providers.Factory(
        ResourceMoverService,
        user=user,
        space_repo=space_repo,
        space_service=space_service,
        actor_manager=actor_manager,
        skill_repo=skill_repo,
        widget_repo=widget_repo,
        assistant_repo=assistant_repo,
    )
    # Personal assistant governance services are declared before assistant_service
    # because runtime enforcement injects effective_config_service into
    # AssistantService — the DI chain has to be top-to-bottom resolvable.
    mcp_server_settings_service = providers.Factory(
        MCPServerSettingsService,
        mcp_server_repo=mcp_server_repo,
        user=user,
        encryption_service=encryption_service,
    )
    governance_policy_service = providers.Factory(
        GovernancePolicyService,
        user=user,
        repo=governance_policy_repo,
        completion_model_crud_service=completion_model_crud_service,
        mcp_server_settings_service=mcp_server_settings_service,
        prompt_library_service=prompt_library_service,
        model_provider_repository=model_provider_repository,
        skill_service=skill_service,
        space_service=space_service,
    )
    effective_config_service = providers.Factory(
        EffectiveConfigService,
        user=user,
        policy_repo=governance_policy_repo,
        prompt_library_repo=prompt_library_repo,
        completion_model_crud_service=completion_model_crud_service,
        mcp_server_settings_service=mcp_server_settings_service,
        skill_service=skill_service,
    )
    user_service = providers.Factory(
        UserService,
        user_repo=user_repo,
        auth_service=auth_service,
        api_key_auth_resolver=api_key_auth_resolver,
        api_key_v2_repo=api_key_v2_repo,
        audit_service=audit_service,
        settings_repo=settings_repo,
        tenant_repo=tenant_repo,
        info_blob_repo=info_blob_repo,
        api_key_rate_limiter=api_key_rate_limiter,
        feature_flag_service=feature_flag_service,
        session=session,
        browser_session_service=browser_session_service,
        identity_binding_repo=identity_binding_repo,
    )
    widget_authentication_service = providers.Factory(
        WidgetAuthenticationService,
        widget_repo=widget_repo,
        tenant_repo=tenant_repo,
        user_service=user_service,
        visitor_tokens=widget_visitor_token_service,
    )
    assistant_service = providers.Factory(
        AssistantService,
        user=user,
        repo=assistant_repo,
        space_repo=space_repo,
        service_repo=service_repo,
        step_repo=step_repo,
        completion_model_crud_service=completion_model_crud_service,
        space_service=space_service,
        factory=assistant_factory,
        prompt_service=prompt_service,
        file_service=file_service,
        assistant_template_service=assistant_template_service,
        widget_authentication=widget_authentication_service,
        session_service=session_service,
        actor_manager=actor_manager,
        integration_knowledge_repo=integration_knowledge_repo,
        completion_service=completion_service,
        references_service=references_service,
        icon_repo=icon_repo,
        org_space_assistant_role_repo=org_space_assistant_role_repo,
        help_assistant_assignment_history_repo=help_assistant_assignment_history_repo,
        auth_service=auth_service,
        api_key_scope_revoker=api_key_scope_revoker,
        effective_config_service=effective_config_service,
        skill_service=skill_service,
        rerank_service=rerank_service,
    )
    widget_service = providers.Factory(
        WidgetService,
        assistant_service=assistant_service,
        rerank_service=rerank_service,
        user=user,
        repo=widget_repo,
        template_repo=widget_template_repo,
        space_service=space_service,
        actor_manager=actor_manager,
        tenant_service=tenant_service,
        icon_repo=icon_repo,
        space_repo=space_repo,
        token_service=widget_visitor_token_service,
    )
    widget_ask_service = providers.Factory(
        WidgetAskService,
        widget_repo=widget_repo,
        user=user,
        assistant_service=assistant_service,
        session_service=session_service,
        widget_limiter=widget_limiter,
        widget_budget=widget_budget,
        widget_usage_repo=widget_usage_repo,
        audit_service=audit_service,
    )
    org_space_assistant_role_service = providers.Factory(
        OrgSpaceAssistantRoleService,
        user=user,
        role_repo=org_space_assistant_role_repo,
        history_repo=help_assistant_assignment_history_repo,
        assistant_service=assistant_service,
        assistant_repo=assistant_repo,
        prompt_service=prompt_service,
        users_repo=user_repo,
        completion_model_crud_service=completion_model_crud_service,
        space_service=space_service,
        audit_service=audit_service,
        factory=helper_assistants_factory,
    )
    helper_run_service = providers.Factory(
        HelperRunService,
        user=user,
        helper_run_repo=helper_run_repo,
        role_service=org_space_assistant_role_service,
        assistant_service=assistant_service,
        session_repo=session_repo,
        question_repo=question_repo,
        completion_service=completion_service,
        references_service=references_service,
        factory=helper_assistants_factory,
        audit_service=audit_service,
        space_repo=space_repo,
        rerank_service=rerank_service,
    )
    group_chat_service = providers.Factory(
        GroupChatService,
        user=user,
        space_service=space_service,
        space_repo=space_repo,
        group_chat_repo=group_chat_repo,
        actor_manager=actor_manager,
        assistant_service=assistant_service,
        session_service=session_service,
        completion_service=completion_service,
        icon_repo=icon_repo,
    )
    flow_template_asset_service = providers.Factory(
        FlowTemplateAssetService,
        user=user,
        flow_repo=flow_repo,
        file_repo=file_repo,
        file_content_loader=file_content_loader,
        file_service=file_service,
        template_asset_repo=flow_template_asset_repo,
        flow_version_repo=flow_version_repo,
    )
    # Built on the session `flow_repo` writes through: a publish decides on
    # these facts in the transaction that stores its version.
    unattended_tool_facts_reader = providers.Factory(
        UnattendedToolFactsReader, session=session
    )
    flow_service = providers.Factory(
        FlowService,
        user=user,
        flow_repo=flow_repo,
        flow_version_repo=flow_version_repo,
        assistant_service=assistant_service,
        template_asset_service=flow_template_asset_service,
        encryption_service=encryption_service,
        space_service=space_service,
        tool_facts_reader=unattended_tool_facts_reader,
    )
    # One per Container, so the flow gate and every run service of a request
    # share its memo. A Container is built per request and given its user by
    # `override_user`: never resolve this before authentication.
    flow_run_access_policy = providers.Singleton(
        FlowRunAccessPolicy,
        user=user,
        flow_repo=flow_repo,
        flow_run_repo=flow_run_repo,
        space_service=space_service,
        actor_manager=actor_manager,
    )
    flow_run_service = providers.Factory(
        FlowRunService,
        user=user,
        flow_repo=flow_repo,
        flow_run_repo=flow_run_repo,
        provider_call_repo=flow_provider_call_repo,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
        flow_run_terminalizer=flow_run_terminalizer,
        flow_version_repo=flow_version_repo,
        file_repo=file_repo,
        runtime_upload_repo=flow_runtime_upload_repo,
        settings_service=settings_service,
        access_policy=flow_run_access_policy,
        webhook_delivery_repo=flow_run_webhook_delivery_repo,
    )
    flow_transcript_source_service = providers.Factory(
        FlowTranscriptSourceService,
        user=user,
        access_policy=flow_run_access_policy,
        flow_run_repo=flow_run_repo,
        transcript_source_repo=flow_transcript_source_repo,
    )
    flow_run_evidence_service = providers.Factory(
        FlowRunEvidenceService,
        user=user,
        flow_repo=flow_repo,
        flow_run_repo=flow_run_repo,
        provider_call_repo=flow_provider_call_repo,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
        flow_version_repo=flow_version_repo,
        file_repo=file_repo,
        access_policy=flow_run_access_policy,
        webhook_delivery_repo=flow_run_webhook_delivery_repo,
        transcript_source_service=flow_transcript_source_service,
    )
    flow_run_review_checkpoint_service = providers.Factory(
        FlowRunReviewCheckpointService,
        user=user,
        flow_run_review_checkpoint_repo=flow_run_review_checkpoint_repo,
        access_policy=flow_run_access_policy,
        flow_run_terminalizer=flow_run_terminalizer,
        flow_run_repo=flow_run_repo,
        transcript_corrections_repo=flow_transcript_corrections_repo,
        transcript_words_repo=flow_transcript_words_repo,
        transcript_source_service=flow_transcript_source_service,
    )
    flow_transcript_corrections_service = providers.Factory(
        FlowTranscriptCorrectionsService,
        user=user,
        transcript_corrections_repo=flow_transcript_corrections_repo,
        audit_service=audit_service,
        access_policy=flow_run_access_policy,
        flow_run_repo=flow_run_repo,
        transcript_source_service=flow_transcript_source_service,
    )
    flow_transcript_regeneration_service = providers.Factory(
        FlowTranscriptRegenerationService,
        user=user,
        run_service=flow_run_service,
        access_policy=flow_run_access_policy,
        run_repo=flow_run_repo,
        corrections_repo=flow_transcript_corrections_repo,
        words_repo=flow_transcript_words_repo,
        audit_service=audit_service,
        transcript_source_service=flow_transcript_source_service,
    )
    flow_transcript_words_service = providers.Factory(
        FlowTranscriptWordsService,
        user=user,
        transcript_words_repo=flow_transcript_words_repo,
        flow_run_repo=flow_run_repo,
        transcript_source_service=flow_transcript_source_service,
    )
    flow_runtime_file_service = providers.Factory(
        FlowRuntimeFileService,
        user=user,
        session=session,
        flow_service=flow_service,
        file_service=file_service,
        runtime_upload_repo=flow_runtime_upload_repo,
        settings_service=settings_service,
        flow_version_repo=flow_version_repo,
        audit_service=audit_service,
    )
    flow_live_transcription_session_service = providers.Factory(
        LiveTranscriptionSessionService,
        user=user,
        flow_service=flow_service,
        flow_version_repo=flow_version_repo,
        settings_service=settings_service,
        ticket_store=providers.Factory(
            LiveTranscriptionTicketStore, redis_client=redis_client
        ),
        settings=providers.Callable(get_settings),
    )
    flow_run_contract_service = providers.Factory(
        FlowRunContractService,
        flow_service=flow_service,
        settings_service=settings_service,
        flow_version_repo=flow_version_repo,
        template_asset_repo=flow_template_asset_repo,
        settings=providers.Callable(get_settings),
    )
    app_template_service = providers.Factory(
        AppTemplateService,
        repo=app_template_repo,
        factory=app_template_factory,
        feature_flag_service=feature_flag_service,
        session=session,
        user=user,
    )

    template_service = providers.Factory(
        TemplateService,
        app_service=app_template_service,
        assistant_service=assistant_template_service,
        tenant_id=user.provided.tenant_id,
    )

    space_init_service = providers.Factory(
        SpaceInitService,
        user=user,
        space_service=space_service,
        assistant_service=assistant_service,
        space_repo=space_repo,
        assistant_repo=assistant_repo,
        effective_config_service=effective_config_service,
    )
    user_group_service = providers.Factory(
        UserGroupsService, user=user, repo=user_groups_repo
    )
    module_auth_broker = providers.Factory(
        ModuleAuthBroker,
        redis_client=redis_client,
        module_repo=module_repo,
        api_key_repo=api_key_v2_repo,
        user_repo=user_repo,
        user_service=user_service,
        auth_service=auth_service,
        audit_service=audit_service,
    )
    module_installation_service = providers.Factory(
        ModuleInstallationService,
        user=user,
        module_repo=module_repo,
        tenant_service=tenant_service,
        module_auth_broker=module_auth_broker,
        audit_service=audit_service,
    )
    admin_service = providers.Factory(
        AdminService,
        user=user,
        user_repo=user_repo,
        tenant_service=tenant_service,
        user_service=user_service,
        identity_binding_repo=identity_binding_repo,
        audit_service=audit_service,
        api_key_scope_revoker=api_key_scope_revoker,
    )
    service_service = providers.Factory(
        ServiceService,
        repo=service_repo,
        space_repo=space_repo,
        question_repo=question_repo,
        group_service=group_service,
        user=user,
        completion_model_crud_service=completion_model_crud_service,
        space_service=space_service,
        actor_manager=actor_manager,
    )
    limit_service = providers.Factory(
        LimitService,
        upload_admission=upload_admission,
    )

    integration_service = providers.Factory(
        IntegrationService,
        integration_repo=integration_repo,
    )
    mcp_server_service = providers.Factory(
        MCPServerService,
        mcp_server_repo=mcp_server_repo,
        mcp_server_tool_repo=mcp_server_tool_repo,
        user=user,
        encryption_service=encryption_service,
        user_groups_repo=user_groups_repo,
        image_model_repo=image_model_repo,
        app_view_repo=mcp_app_view_repo,
    )
    tenant_integration_service = providers.Factory(
        TenantIntegrationService,
        tenant_integration_repo=tenant_integration_repo,
        integration_repo=integration_repo,
        user=user,
    )
    confluence_auth_service = providers.Factory(ConfluenceAuthService)

    # Tenant app authentication services (partial setup)
    tenant_app_auth_service = providers.Singleton(TenantAppAuthService)
    tenant_sharepoint_app_service = providers.Factory(
        TenantSharePointAppService,
        tenant_app_repo=tenant_sharepoint_app_repo,
        tenant_app_auth_service=tenant_app_auth_service,
    )

    # SharePoint auth service with tenant app support
    sharepoint_auth_service = providers.Factory(
        SharepointAuthService,
        tenant_sharepoint_app_service=tenant_sharepoint_app_service,
    )

    # Service account auth service for delegated permissions via service account
    # Singleton: it holds the per-process access-token cache.
    service_account_auth_service = providers.Singleton(ServiceAccountAuthService)
    org_token_provider = providers.Factory(
        OrgTokenProvider,
        tenant_app_repo=tenant_sharepoint_app_repo,
        tenant_app_auth_service=tenant_app_auth_service,
        service_account_auth_service=service_account_auth_service,
        encryption_service=encryption_service,
    )

    oauth2_service = providers.Factory(
        Oauth2Service,
        confluence_auth_service=confluence_auth_service,
        tenant_integration_repo=tenant_integration_repo,
        user_integration_repo=user_integration_repo,
        oauth_token_repo=oauth_token_repo,
        sharepoint_auth_service=sharepoint_auth_service,
        redis_client=redis_client,
        user=user,
    )

    oauth_token_service = providers.Factory(
        OauthTokenService,
        oauth_token_repo=oauth_token_repo,
        confluence_auth_service=confluence_auth_service,
        sharepoint_auth_service=sharepoint_auth_service,
        redis_client=redis_client,
        token_mapper=confluence_token_mapper,
    )

    # SharePoint auth router (after oauth_token_service)
    sharepoint_auth_router = providers.Factory(
        SharePointAuthRouter,
        oauth_token_service=oauth_token_service,
        org_token_provider=org_token_provider,
    )

    sharepoint_subscription_service = providers.Factory(
        SharePointSubscriptionService,
        sharepoint_subscription_repo=sharepoint_subscription_repo,
    )

    user_integration_service = providers.Factory(
        UserIntegrationService,
        user_integration_repo=user_integration_repo,
        tenant_integration_repo=tenant_integration_repo,
        user=user,
        actor_manager=actor_manager,
        tenant_sharepoint_app_repo=tenant_sharepoint_app_repo,
        oauth_token_repo=oauth_token_repo,
        sharepoint_subscription_service=sharepoint_subscription_service,
    )

    integration_knowledge_service = providers.Factory(
        IntegrationKnowledgeService,
        job_service=job_service,
        user=user,
        oauth_token_repo=oauth_token_repo,
        space_repo=space_repo,
        integration_knowledge_repo=integration_knowledge_repo,
        embedding_model_repo=embedding_model_repo2,
        user_integration_service=user_integration_service,
        actor_manager=actor_manager,
        sharepoint_subscription_service=sharepoint_subscription_service,
        tenant_sharepoint_app_repo=tenant_sharepoint_app_repo,
        tenant_app_auth_service=tenant_app_auth_service,
        service_account_auth_service=service_account_auth_service,
        org_token_provider=org_token_provider,
    )

    confluence_content_service = providers.Factory(
        ConfluenceContentService,
        oauth_token_repo=oauth_token_repo,
        job_service=job_service,
        user_integration_repo=user_integration_repo,
        user=user,
        oauth_token_service=oauth_token_service,
        info_blob_service=info_blob_service,
        integration_knowledge_repo=integration_knowledge_repo,
    )
    office_change_key_service = providers.Factory(
        OfficeChangeKeyService,
        redis_client=redis_client,
    )
    sharepoint_sync_progress_store = providers.Factory(
        SharePointSyncProgressStore,
        redis_client=redis_client,
    )
    sharepoint_content_service = providers.Factory(
        SharePointContentService,
        oauth_token_repo=oauth_token_repo,
        user=user,
        oauth_token_service=oauth_token_service,
        info_blob_service=info_blob_service,
        integration_knowledge_repo=integration_knowledge_repo,
        session=session,
        tenant_sharepoint_app_repo=tenant_sharepoint_app_repo,
        sync_log_repo=sync_log_repo,
        change_key_service=office_change_key_service,
        org_token_provider=org_token_provider,
        sync_progress_store=sharepoint_sync_progress_store,
    )
    sharepoint_webhook_service = providers.Factory(
        SharepointWebhookService,
        session=session,
        oauth_token_repo=oauth_token_repo,
        job_repo=job_repo,
        user_repo=user_repo,
        change_key_service=office_change_key_service,
        sharepoint_subscription_repo=sharepoint_subscription_repo,
        redis_client=redis_client,
    )
    confluence_preview_service = providers.Factory(
        ConfluencePreviewService,
        oauth_token_service=oauth_token_service,
    )
    sharepoint_preview_service = providers.Factory(
        SharePointPreviewService,
        oauth_token_service=oauth_token_service,
        org_token_provider=org_token_provider,
    )
    integration_preview_service = providers.Factory(
        IntegrationPreviewService,
        oauth_token_repo=oauth_token_repo,
        user_integration_service=user_integration_service,
        confluence_preview_service=confluence_preview_service,
        sharepoint_preview_service=sharepoint_preview_service,
    )
    sharepoint_tree_service = providers.Factory(
        AppSharePointTreeService,
        user_integration_service=user_integration_service,
        sharepoint_auth_router=sharepoint_auth_router,
        space_repo=space_repo,
    )
    # Completion
    service_runner = providers.Factory(
        ServiceRunner,
        user=user,
        completion_service=completion_service,
        references_service=references_service,
        question_repo=question_repo,
        file_service=file_service,
    )
    analysis_service = providers.Factory(
        AnalysisService,
        user=user,
        repo=analysis_repo,
        assistant_service=assistant_service,
        session_repo=session_repo,
        question_repo=question_repo,
        space_service=space_service,
        session_service=session_service,
        group_chat_service=group_chat_service,
        completion_service=completion_service,
    )

    conversation_service = providers.Factory(
        ConversationService,
        assistant_service=assistant_service,
        group_chat_service=group_chat_service,
        session_service=session_service,
        completion_service=completion_service,
        space_service=space_service,
        file_service=file_service,
    )
    recent_conversations_service = providers.Factory(
        RecentConversationsService,
        user=user,
        session_repo=session_repo,
        actor_manager=actor_manager,
    )

    # Token Usage
    token_usage_analyzer = providers.Factory(
        TokenUsageAnalyzer,
        session=session,
    )
    user_token_usage_analyzer = providers.Factory(
        UserTokenUsageAnalyzer,
        session=session,
    )
    token_usage_service = providers.Factory(
        TokenUsageService,
        user=user,
        token_usage_analyzer=token_usage_analyzer,
        user_token_usage_analyzer=user_token_usage_analyzer,
    )

    # Worker
    task_manager = providers.Factory(
        TaskManager,
        user=user,
        job_service=job_service,
    )
    text_processor = providers.Factory(
        TextProcessor,
        user=user,
        extractor=text_extractor,
        info_blob_service=info_blob_service,
    )
    transcriber = providers.Factory(
        Transcriber,
        file_service=file_service,
        tenant=tenant,
        user=user,
        config=config,
        encryption_service=encryption_service,
        session=session,
    )
    crawler = providers.Singleton(_build_crawl_engine)

    # Worker dependent services
    app_service = providers.Factory(
        AppService,
        user=user,
        repo=app_repo,
        space_repo=space_repo,
        factory=app_factory,
        completion_model_crud_service=completion_model_crud_service,
        transcription_model_crud_service=transcription_model_crud_service,
        file_service=file_service,
        prompt_service=prompt_service,
        completion_service=completion_service,
        transcriber=transcriber,
        app_template_service=app_template_service,
        actor_manager=actor_manager,
        icon_repo=icon_repo,
        api_key_scope_revoker=api_key_scope_revoker,
        skill_service=skill_service,
    )
    organization_skill_service = providers.Factory(
        OrganizationSkillService,
        user=user,
        repo=skill_repo,
        space_service=space_service,
        assistant_service=assistant_service,
        app_service=app_service,
        audit_service=audit_service,
    )
    app_run_service = providers.Factory(
        AppRunService,
        user=user,
        repo=app_run_repo,
        factory=app_run_factory,
        app_service=app_service,
        file_service=file_service,
        job_service=job_service,
    )

    # ═══════════════════════════════════════════════════════════════════════════
    # SESSION SCOPE: Unit-of-Work pattern for long-running tasks
    # ═══════════════════════════════════════════════════════════════════════════
    # This provides short-lived sessions for DB operations in worker tasks.
    # Instead of holding a session for the entire task duration (minutes),
    # tasks should use this to acquire sessions only when needed (~50-300ms).
    #
    # Usage in tasks:
    #     async with Container.session_scope() as session:
    #         repo = container.some_repo(session=session)  # Override default
    #         await repo.update(...)
    #     # Session returned to pool immediately
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    @asynccontextmanager
    async def session_scope() -> AsyncGenerator[AsyncSession, None]:
        """Provide a short-lived session for explicit DB operations.

        Use this for Unit-of-Work pattern in long-running tasks (crawlers,
        background jobs) that shouldn't hold a session for their entire duration.

        The session is automatically committed on successful exit and rolled
        back on exception.

        IMPORTANT: This also sets the _active_session_ctx ContextVar, which
        allows SessionProxy to delegate to the real session. This means that
        inside session_scope(), you can call container.job_repo() without
        passing session= explicitly - the proxy will find the session.

        Example:
            async with Container.session_scope() as session:
                # Option 1: Explicit session override (always works)
                repo = container.crawl_run_repo(session=session)
                await repo.mark_started(job_id)

                # Option 2: SessionProxy delegation (works in sessionless containers)
                repo = container.job_repo()  # Proxy finds session via ContextVar
                await repo.get(job_id)
            # Session returned to pool immediately (~50-300ms)

        Yields:
            AsyncSession: A fresh database session with an active transaction.
        """
        from eneo.database.database import sessionmanager

        async with sessionmanager.session() as session, session.begin():
            # Set the ContextVar so SessionProxy can find this session
            token = _active_session_ctx.set(session)
            try:
                yield session
            finally:
                # Reset ContextVar to avoid leaking session reference
                _active_session_ctx.reset(token)
