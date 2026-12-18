import { components, paths } from "./schema";

export type Assistant =
  components["schemas"]["AssistantPublic"] | components["schemas"]["DefaultAssistant"];

export type AssistantSparse = Omit<components["schemas"]["AssistantSparse"], "user_id">;
export type SkillSparse = components["schemas"]["SkillSparse"];
export type SkillCatalogPage = components["schemas"]["CursorPaginatedResponse_SkillSparse_"];
export type SkillPublic = components["schemas"]["SkillPublic"];
export type SkillRevisionPublic = components["schemas"]["SkillRevisionPublic"];
export type SkillRevisionSummaryPublic = components["schemas"]["SkillRevisionSummaryPublic"];
export type SkillRevisionRestorePublic = components["schemas"]["SkillRevisionRestorePublic"];
export type SkillRevisionSummaryPage =
  components["schemas"]["CursorPaginatedResponse_SkillRevisionSummaryPublic_"];
export type SkillBindingSummary = components["schemas"]["SkillBindingSummary"];
export type SkillBindingReferenceInput = components["schemas"]["SkillBindingReferenceInput"];
export type SkillActivationMode = components["schemas"]["SkillActivationMode"];
export type AssistantSkillBindingInput = components["schemas"]["AssistantSkillBindingInput"];
export type AssistantSkillBindingSummary = components["schemas"]["AssistantSkillBindingSummary"];
export type AssistantSkillConfiguration =
  components["schemas"]["AssistantSkillConfigurationPublic"];
export type AssistantSkillRuntimeSummary = components["schemas"]["AssistantSkillRuntimeSummary"];
export type SkillRuntimePolicy = components["schemas"]["SkillRuntimePolicyPublic"];
export type SkillRuntimePolicyUpdate = components["schemas"]["SkillRuntimePolicyUpdate"];
export type SkillRuntimeModelProjections = components["schemas"]["SkillRuntimeModelProjections"];
export type OrganizationSkillPublic = components["schemas"]["OrganizationSkillPublic"];
export type SkillUsageCounts = components["schemas"]["SkillUsageCountsPublic"];
export type SkillRemovalRequest = components["schemas"]["SkillRemovalRequest"];
export type SkillRemovalResult = components["schemas"]["SkillRemovalPublic"];
export type SkillBindingDetachRequest = components["schemas"]["SkillBindingDetachRequest"];
export type SkillDetachmentTotals = components["schemas"]["SkillDetachmentTotalsPublic"];
export type SkillAdoptionResourceKind = components["schemas"]["SkillAdoptionResourceKind"];
export type SkillAdoptionDrift = components["schemas"]["SkillAdoptionDrift"];
export type OrganizationSkillSummaryPublic =
  components["schemas"]["OrganizationSkillSummaryPublic"];
export type OrganizationSkillSummaryPagePublic =
  components["schemas"]["OrganizationSkillSummaryPagePublic"];
export type SkillAdoptionProjectionPagePublic =
  components["schemas"]["SkillAdoptionProjectionPagePublic"];
export type PersonalChatPinAdvancePublic = components["schemas"]["PersonalChatPinAdvancePublic"];
export type AssistantFleetAdvancePublic = components["schemas"]["AssistantFleetAdvancePublic"];
export type AppFleetAdvancePublic = components["schemas"]["AppFleetAdvancePublic"];
export type PublishedSkillPublic = components["schemas"]["PublishedSkillPublic"];
export type PublishedSkillSummaryPublic = components["schemas"]["PublishedSkillSummaryPublic"];
export type PublishedSkillSummaryPagePublic =
  components["schemas"]["PublishedSkillSummaryPagePublic"];
export type AssistantResponse = Omit<
  components["schemas"]["AskResponse"],
  "session_id" | "references" | "tools"
> & {
  session_id?: string | undefined;
  id?: string | undefined | null;
  created_at?: string | null | undefined;
  tools?: components["schemas"]["UseTools"];
  references: Omit<components["schemas"]["InfoBlobAskAssistantPublic"], "score">[];
};
export type AssistantSession = components["schemas"]["SessionPublic"];
export type Service = components["schemas"]["ServicePublicWithUser"];
export type ServiceSparse = components["schemas"]["ServiceSparse"];
export type Group = Omit<
  components["schemas"]["GroupPublicWithMetadata"],
  "embedding_model" | "user"
> & {
  embedding_model?: components["schemas"]["EmbeddingModelSparse"] | null | undefined;
};
export type GroupSparse = components["schemas"]["GroupPublicWithMetadata"];
export type InfoBlob = Omit<components["schemas"]["InfoBlobPublic"], "text"> & {
  text?: string | undefined;
};
export type CompletionModel = components["schemas"]["CompletionModelPublic"];
export type WidgetPublicConfig = components["schemas"]["WidgetPublicConfig"];
export type WidgetVisitorSession = components["schemas"]["VisitorSession"];
export type WidgetChallenge = components["schemas"]["WidgetChallenge"];
export type Widget = components["schemas"]["WidgetPublic"];
export type WidgetUpdate = components["schemas"]["WidgetUpdate"];
export type WidgetTexts = components["schemas"]["WidgetTexts"];
export type WidgetTheme = components["schemas"]["WidgetTheme"];
export type WidgetPersona = components["schemas"]["WidgetPersona"];
export type WidgetLimits = components["schemas"]["WidgetLimits"];
export type WidgetPrivacy = components["schemas"]["WidgetPrivacy"];
export type WidgetStatus = components["schemas"]["WidgetStatus"];
export type WidgetPolicy = components["schemas"]["WidgetPolicyPublic"];
export type WidgetPolicyUpdate = components["schemas"]["WidgetPolicyUpdate"];
export type WidgetUsage = components["schemas"]["WidgetUsagePublic"];
export type WidgetPreviewToken = components["schemas"]["WidgetPreviewToken"];
export type WidgetTemplate = components["schemas"]["WidgetTemplatePublic"];
export type WidgetOverview = components["schemas"]["WidgetOverviewPublic"];
export type WidgetOverviewItem = components["schemas"]["WidgetOverviewItem"];
export type WidgetTemplateUpdate = components["schemas"]["WidgetTemplateUpdate"];
export type WidgetTemplateLockGroup = components["schemas"]["TemplateLockGroup"];
export type EmbeddingModel = components["schemas"]["EmbeddingModelPublic"];
export type TranscriptionModel = components["schemas"]["TranscriptionModelPublic"];
export type ImageModel = components["schemas"]["ImageModelPublic"];
export type RerankModel = components["schemas"]["RerankModelPublic"];
export type MCPServerBackingModel = components["schemas"]["MCPServerBackingModelPublic"];
export type SecurityClassification = components["schemas"]["SecurityClassificationPublic"];
export type Job = components["schemas"]["JobPublic"];
export type JobFailureCode = components["schemas"]["JobFailureCode"];
export type JobStatus = components["schemas"]["Status"];
// Backend's TenantPublic schema omits `id`, but the actual API response includes it.
// Until the schema is fixed upstream we extend the type so consumers can use `tenant.id`.
export type Tenant = components["schemas"]["TenantPublic"] & { id: string };
export type ProviderCatalog = components["schemas"]["ProviderCatalog"];
export type ModelCapability = components["schemas"]["ModelCapability"];
export type LiveModel = components["schemas"]["LiveModel"];
export type ModelProviderPublic = components["schemas"]["ModelProviderPublic"];
export type OutboundHeaderInput = components["schemas"]["OutboundHeaderInput"];
export type OutboundHeaderPublic = components["schemas"]["OutboundHeaderPublic"];
export type OutboundHeaderOptions = components["schemas"]["OutboundHeaderOptions"];
export type OutboundHeaderPreview = components["schemas"]["OutboundHeaderPreview"];
export type DynamicValuePublic = components["schemas"]["DynamicValuePublic"];
export type AnalyticsData = components["schemas"]["MetadataStatistics"];
export type AnalyticsAggregateRow = {
  created_at: string;
  count: number;
};
export type AnalyticsAggregatedData = {
  assistants: AnalyticsAggregateRow[];
  sessions: AnalyticsAggregateRow[];
  questions: AnalyticsAggregateRow[];
};
export type UserGroup = components["schemas"]["UserGroupPublic"];
export type User = components["schemas"]["UserAdminView"];
export type UserSparse = components["schemas"]["UserSparse"];
export type CurrentUser = components["schemas"]["UserPublic"];
export type PasswordStatus = components["schemas"]["PasswordStatusPublic"];
export type PasswordLifecyclePolicy = components["schemas"]["PasswordLifecyclePolicy"];
export type StorageKind = components["schemas"]["StorageKind"];
export type ObjectContentReadinessCode = components["schemas"]["ObjectContentReadinessCode"];
export type UploadLimitUseCase = components["schemas"]["UploadLimitUseCase"];
export type ContentState = components["schemas"]["ContentState"];
export type ContentOwner = components["schemas"]["ContentOwner"];
export type ContentMoveState = components["schemas"]["ContentMoveState"];
export type ContentMoveFailureCode = components["schemas"]["ContentMoveFailureCode"];
export type DeploymentPolicy = components["schemas"]["DeploymentPolicyPublic"];
export type DeploymentPolicyUpdate = components["schemas"]["DeploymentPolicyUpdate"];
export type ObjectContentInventory = components["schemas"]["ObjectContentInventoryPublic"];
export type ObjectContentMoves = components["schemas"]["ObjectContentMovesPublic"];
export type MoveQueueRequest = components["schemas"]["MoveQueueRequest"];
export type MoveQueueResult = components["schemas"]["MoveQueuePublic"];
export type MovePauseUpdate = components["schemas"]["DeploymentPolicyPauseUpdate"];
export type MovePauseResult = components["schemas"]["MovePausePublic"];
export type ObjectStoreConnection = components["schemas"]["ObjectStoreConnectionPublic"];
export type ObjectStoreConnectionCreate = components["schemas"]["ObjectStoreConnectionInput"];
export type ObjectStoreCredentialRotation = components["schemas"]["ObjectStoreCredentialRotation"];
export type Role = components["schemas"]["RolePublic"];
export type Permission = components["schemas"]["Permission"];
export type ResourcePermission = components["schemas"]["ResourcePermission"];
export type CrawlRun = components["schemas"]["CrawlRunPublic"];
export type AdminCrawlerOverview = components["schemas"]["AdminCrawlerOverview"];
export type AdminCrawlerDetails = components["schemas"]["AdminCrawlerDetails"];
export type AdminCrawlerRelatedPage = components["schemas"]["AdminCrawlerRelatedPage"];
export type AdminCrawlerQuery = NonNullable<
  import("./schema").paths["/api/v1/admin/crawler/"]["get"]["parameters"]["query"]
>;
export type AdminCrawlerSchedulerHealth = components["schemas"]["AdminCrawlerSchedulerHealth"];
export type AdminCrawlerScheduledWebsite = components["schemas"]["AdminCrawlerScheduledWebsite"];
export type AdminCrawlerScheduledWebsitePage =
  components["schemas"]["AdminCrawlerScheduledWebsitePage"];
export type AdminCrawlerScheduleQuery = NonNullable<
  import("./schema").paths["/api/v1/admin/crawler/websites/"]["get"]["parameters"]["query"]
>;
export type CrawlResourceFailure = components["schemas"]["CrawlResourceFailurePublic"];
export type CrawlFailureQuery = { id: string } & NonNullable<
  paths["/api/v1/crawl-runs/{id}/failures/"]["get"]["parameters"]["query"]
>;
export type CrawlFailurePage = components["schemas"]["CrawlFailurePagePublic"];
export type WebsiteCrawlRunPage = components["schemas"]["CursorPaginatedResponse_CrawlRunPublic_"];
export type Limits = components["schemas"]["Limits"];
export type UploadedFile = components["schemas"]["FilePublic"];
export type Website = components["schemas"]["WebsitePublic"];
export type WebsiteInfoBlobPage =
  components["schemas"]["CursorPaginatedResponse_InfoBlobPublicNoText_"];
export type WebsiteContentFolder = components["schemas"]["WebsiteContentFolderPublic"];
export type WebsiteContentFolders = components["schemas"]["WebsiteContentFoldersPublic"];
export type WebsiteBulkActionError = components["schemas"]["WebsiteBulkActionError"];
export type Settings = components["schemas"]["SettingsPublic"];
export type WhatsNewState = components["schemas"]["WhatsNewStatePublic"];
export type SkillExecutionBlockPublic = components["schemas"]["SkillExecutionBlockPublic"];
export type SkillExecutionBlockState = components["schemas"]["SkillExecutionBlockState"];
export type WebsiteSparse = components["schemas"]["WebsiteSparse"];
export type Space = components["schemas"]["SpacePublic"];
export type SpaceSparse = components["schemas"]["SpaceSparse"];
export type Dashboard = components["schemas"]["Dashboard"];
export type Prompt = components["schemas"]["PromptPublic"];
export type PromptSparse = components["schemas"]["PromptSparse"];
export type EneoErrorCode = components["schemas"]["ErrorCodes"] | 0;
export type ApiKeyType = components["schemas"]["ApiKeyType"];
export type ApiKeyOwnership = components["schemas"]["ApiKeyOwnership"];
export type ApiKeyPermission = components["schemas"]["ApiKeyPermission"];
export type ApiKeyScopeType = components["schemas"]["ApiKeyScopeType"];
export type ApiKeyState = components["schemas"]["ApiKeyState"];
export type ApiKeyStateReasonCode = components["schemas"]["ApiKeyStateReasonCode"];
export type ResourcePermissionLevel = components["schemas"]["ResourcePermissionLevel"];
export type ResourcePermissions = components["schemas"]["ResourcePermissions"];
export type ApiKeyCreationConstraints = components["schemas"]["ApiKeyCreationConstraints"];
export type ApiKeyV2 = components["schemas"]["ApiKeyV2"];
export type ApiKeyCreateRequest = components["schemas"]["ApiKeyCreateRequest"];
export type ApiKeyUpdateRequest = components["schemas"]["ApiKeyUpdateRequest"];
export type ApiKeyStateChangeRequest = components["schemas"]["ApiKeyStateChangeRequest"];
export type ApiKeyCreatedResponse = components["schemas"]["ApiKeyCreatedResponse"];
export type ApiKeyPolicy = components["schemas"]["ApiKeyPolicyResponse"];
export type SuperApiKeyStatus = components["schemas"]["SuperApiKeyStatus"];
export type ModuleInstallation = components["schemas"]["ModuleInstallation"];
export type ModuleInstallationConfig = components["schemas"]["ModuleInstallationConfig"];
export type ModuleInstallationChange = components["schemas"]["ModuleInstallationChange"];
export type ModuleInstallationList = components["schemas"]["PaginatedResponse_ModuleInstallation_"];
export type FederationAdminView = components["schemas"]["TenantFederationAdminView"];
export type FederationAdminPatch = components["schemas"]["TenantAdminFederationPatch"];

export type CursorPaginated<T> = {
  items: T[];
  total_count: number;
  limit?: number | null;
  next_cursor?: string | null;
  previous_cursor?: string | null;
};

export type ApiKeyListResponse = components["schemas"]["ApiKeyListResponse"];
export type ApiKeyAdminListResponse = components["schemas"]["CursorPaginatedResponse_ApiKeyV2_"];
export type App = components["schemas"]["AppPublic"];
export type AppSparse = components["schemas"]["AppSparse"];
export type AppRun = components["schemas"]["AppRunPublic"];
export type AppRunSparse = components["schemas"]["AppRunSparse"];
export type AppRunInput = components["schemas"]["AppRunInput"];
export type AssistantTemplate = components["schemas"]["AssistantTemplatePublic"];
export type AppTemplate = components["schemas"]["AppTemplatePublic"];
export type TemplateAdditionalField = components["schemas"]["AdditionalField"];
export type SpaceRole = components["schemas"]["SpaceRole"];
export type StorageSpaceList = components["schemas"]["StorageSpaceInfoModel"];
export type StorageUsageSummary = components["schemas"]["StorageModel"];
export type TokenUsageSummary = components["schemas"]["TokenUsageSummary"];
export type Integration = components["schemas"]["Integration"];
export type UserIntegration = components["schemas"]["UserIntegration"];
export type TenantIntegration = components["schemas"]["TenantIntegration"];
export type IntegrationKnowledge = components["schemas"]["IntegrationKnowledgePublic"];
export type IntegrationKnowledgePreview = components["schemas"]["IntegrationPreviewData"];
export type Conversation = components["schemas"]["SessionPublic"] & {
  messages: ConversationMessage[];
};
export type ConversationSparse = components["schemas"]["SessionMetadataPublic"];
export type McpToolReference = components["schemas"]["McpToolReferencePublic"];
export type ConversationMessage = components["schemas"]["Message"];
export type ConversationTools = components["schemas"]["UseTools"];
export type ChatTurnDiagnostics = components["schemas"]["ChatTurnDiagnostics"];
export type PreflightResponse = components["schemas"]["PreflightResponse"];
export type GroupChat = components["schemas"]["GroupChatPublic"];
export type GroupChatSparse = Omit<components["schemas"]["GroupChatSparse"], "user_id">;
export type ChatPartner =
  | { id: string; type: "assistant" }
  | { id: string; type: "group-chat" }
  | { id: string; type: "default-assistant" };

export type Paginated<T> = {
  items: T[];
  total_count: number;
  limit?: number | null;
  next_cursor?: string | null;
  previous_cursor?: string | null;
  count: number;
};

export namespace SSE {
  export type Text = Omit<components["schemas"]["SSEText"], "$defs">;
  export type Reasoning = Omit<components["schemas"]["SSEReasoning"], "$defs">;
  export type FirstChunk = Omit<components["schemas"]["SSEFirstChunk"], "$defs">;
  export type Files = Omit<components["schemas"]["SSEFiles"], "$defs">;
  export type ToolCall = Omit<components["schemas"]["SSEToolCall"], "$defs">;
  export type ToolCallDelta = Omit<components["schemas"]["SSEToolCallDelta"], "$defs">;
  export type ToolApprovalRequired = {
    session_id: string;
    eneo_event_type: "tool_approval_required";
    approval_id: string;
    tools: Array<{
      server_name: string;
      tool_name: string;
      arguments?: Record<string, unknown>;
      tool_call_id?: string;
    }>;
  };
  export type ToolApprovalTimeout = {
    session_id: string;
    eneo_event_type: "tool_approval_timeout";
    approval_id: string;
    tools: Array<{
      server_name: string;
      tool_name: string;
      arguments?: Record<string, unknown>;
      tool_call_id?: string;
      approved?: boolean;
      result_status?: string;
    }>;
  };
  export type WidgetSpecialistAnswer = components["schemas"]["SSEWidgetSpecialistAnswer"];
  export type Consultation = Omit<components["schemas"]["SSEConsultation"], "$defs">;
  export type TokenUsage = Omit<components["schemas"]["SSETokenUsage"], "$defs">;
  export type Error = Omit<components["schemas"]["SSEError"], "$defs">;
  export type Event =
    | Text
    | Reasoning
    | FirstChunk
    | Files
    | ToolCall
    | ToolApprovalRequired
    | ToolApprovalTimeout
    | TokenUsage
    | Consultation
    | Error;
}

export type UserTokenUsageSummary = components["schemas"]["UserTokenUsageSummary"];
export type UserTokenUsage = components["schemas"]["UserTokenUsage"];
export type UserSortBy = components["schemas"]["UserSortBy"];
export type ModelUsage = components["schemas"]["ModelUsage"];
export type ModelKwargs = components["schemas"]["ModelKwargs"];
export type ModelKwargCapability = components["schemas"]["ModelKwargCapability"];
export type SupportedModelKwargs = components["schemas"]["SupportedModelKwargs"];

// Tenant model update types
export type TenantCompletionModelUpdate = components["schemas"]["TenantCompletionModelUpdate"];
export type TenantEmbeddingModelUpdate = components["schemas"]["TenantEmbeddingModelUpdate"];
export type TenantTranscriptionModelUpdate =
  components["schemas"]["TenantTranscriptionModelUpdate"];
export type TenantImageModelCreate = components["schemas"]["TenantImageModelCreate"];
export type TenantImageModelUpdate = components["schemas"]["TenantImageModelUpdate"];
export type TenantRerankModelCreate = components["schemas"]["TenantRerankModelCreate"];
export type TenantRerankModelUpdate = components["schemas"]["TenantRerankModelUpdate"];

// Federation types
export type TenantInfo = {
  slug: string;
  name: string;
  display_name: string;
};

export type TenantListResponse = {
  tenants: TenantInfo[];
};

export type InitiateAuthResponse = {
  authorization_url: string;
  state: string;
};

export type AccessTokenResponse = components["schemas"]["AccessTokenResponse"];
