from collections.abc import Collection
from typing import TYPE_CHECKING, cast
from uuid import UUID

from eneo.assistants.api.assistant_models import (
    AssistantAttachmentPublic,
    AssistantPublic,
    AssistantSpecialistPublic,
    AssistantType,
    DefaultAssistant,
    EffectiveConfigPublic,
    MCPServerPublicDict,
    MCPToolSetting,
    ModelInfo,
)
from eneo.assistants.assistant import Assistant
from eneo.collections.presentation.collection_models import CollectionPublic
from eneo.completion_models.presentation.completion_model_assembler import (
    CompletionModelAssembler,
)
from eneo.document_templates.models import DocumentTemplateChoicePublic
from eneo.files.file_models import (
    AcceptedFileType,
    FileRestrictions,
    FileType,
    Limit,
)
from eneo.files.text import TextMimeTypes
from eneo.governance_policy.domain.policy_resolver import (
    select_effective_inline_file_text,
)
from eneo.integration.presentation.assemblers.integration_knowledge_assembler import (
    IntegrationKnowledgeAssembler,
)
from eneo.main.config import get_settings
from eneo.mcp_servers.presentation.assemblers.mcp_server_assembler import (
    MCPServerAssembler,
    sees_connection_details,
)
from eneo.prompts.api.prompt_assembler import PromptAssembler
from eneo.questions.question import ToolAssistant, UseTools
from eneo.tokens.token_utils import count_assistant_prompt_tokens
from eneo.users.user import UserInDB
from eneo.websites.presentation.website_models import WebsitePublic

if TYPE_CHECKING:
    from eneo.ai_models.completion_models.completion_model import (
        CompletionModelSparse,
    )
    from eneo.completion_models.domain.completion_model import CompletionModel
    from eneo.governance_policy.domain.policy_resolver import EffectiveConfig
    from eneo.main.models import ResourcePermission


class AssistantAssembler:
    def __init__(self, user: UserInDB, prompt_assembler: PromptAssembler):
        super().__init__()
        self.user = user
        self.prompt_assembler = prompt_assembler

    def _get_completion_model_sparse(
        self, model: "CompletionModel | None"
    ) -> "CompletionModelSparse | None":
        """
        Convert any completion model type to a CompletionModelSparse.
        Returns None if no model is provided.
        """
        if model is None:
            return None

        return CompletionModelAssembler.from_completion_model_to_sparse(
            completion_model=model,
            show_pricing=self.user.can_view_model_pricing,
        )

    def _get_prompt(self, assistant: Assistant):
        return (
            self.prompt_assembler.from_prompt_to_model(assistant.prompt)
            if assistant.prompt
            else None
        )

    def _get_attachments(self, assistant: Assistant):
        # has_download_reference follows the same readability rule as the file
        # service projection: a TEXT file whose stored original this deployment
        # can serve. The editor shows the "open with tool" control only then.
        return [
            AssistantAttachmentPublic(
                **attachment.model_dump(),
                inline_text=assistant.attachment_inline_text.get(attachment.id, True),
                has_download_reference=(
                    attachment.file_type is FileType.TEXT
                    and attachment.original_available
                ),
            )
            for attachment in assistant.attachments
        ]

    def _get_allowed_attachments(self):
        # max_files/max_size are abuse + storage guardrails. The binding limit is
        # the context-fit ceiling (prompt + attachments must fit the model's
        # window minus a reserve), but that depends on the live-selected model's
        # window, so the config meter computes it client-side from the preflight
        # reserve rather than advertising a value here against a stale saved model.
        settings = get_settings()
        max_size = settings.attachment_max_size_bytes
        return FileRestrictions(
            accepted_file_types=[
                AcceptedFileType.for_mimetype(mimetype=mimetype, size_limit=max_size)
                for mimetype in TextMimeTypes.values()
            ],
            limit=Limit(
                max_files=settings.attachment_max_files,
                max_size=max_size,
            ),
        )

    def _build_effective_config_public(
        self, effective_config: "EffectiveConfig"
    ) -> EffectiveConfigPublic:
        return EffectiveConfigPublic(
            models_enforced=effective_config.models_enforced,
            available_models=[
                CompletionModelAssembler.from_completion_model_to_sparse(
                    completion_model=m,
                    show_pricing=self.user.can_view_model_pricing,
                )
                for m in effective_config.available_models
            ],
            locked_model=(
                CompletionModelAssembler.from_completion_model_to_sparse(
                    completion_model=effective_config.locked_model,
                    show_pricing=self.user.can_view_model_pricing,
                )
                if effective_config.locked_model is not None
                else None
            ),
            default_model=(
                CompletionModelAssembler.from_completion_model_to_sparse(
                    completion_model=effective_config.policy_default_model,
                    show_pricing=self.user.can_view_model_pricing,
                )
                if effective_config.policy_default_model is not None
                else None
            ),
            mcp_enforced=effective_config.mcp_enforced,
            available_mcp_servers=[
                cast(
                    MCPServerPublicDict,
                    MCPServerAssembler.to_dict_with_tools(
                        server, with_address=sees_connection_details(self.user)
                    ),
                )
                for server in effective_config.available_mcp_servers
            ],
            enabled_capabilities=effective_config.enabled_capabilities,
            available_capabilities=effective_config.available_capabilities,
            default_disabled_capabilities=effective_config.default_disabled_capabilities,
            default_disabled_mcp_server_ids=list(
                effective_config.default_disabled_mcp_server_ids
            ),
            prompt_locked=effective_config.prompt_enforced,
            default_reasoning_effort=effective_config.default_reasoning_effort,
            reasoning_effort_user_configurable=(
                effective_config.reasoning_effort_user_configurable
            ),
        )

    def from_assistant_to_model(
        self,
        assistant: Assistant,
        permissions: list["ResourcePermission"] | None = None,
        effective_config: "EffectiveConfig | None" = None,
        is_help_assistant: bool = False,
        help_specialist_ids: Collection[UUID] = (),
    ) -> AssistantPublic:
        permissions = permissions or []

        prompt = self._get_prompt(assistant)
        completion_model = self._get_completion_model_sparse(
            model=assistant.completion_model
        )
        attachments = self._get_attachments(assistant)
        allowed_attachments = self._get_allowed_attachments()
        tools = UseTools(
            assistants=[
                ToolAssistant(id=tool_assistant.id, handle=tool_assistant.name)
                for tool_assistant in assistant.tool_assistants
            ]
        )
        specialists = [
            AssistantSpecialistPublic(
                id=specialist.id,
                handle=specialist.name,
                default_description=specialist.default_description,
                user_description=specialist.user_description,
                available_in_chat=specialist.available_in_chat
                and specialist.id not in help_specialist_ids,
                is_help_assistant=specialist.id in help_specialist_ids,
            )
            for specialist in assistant.specialists
        ]

        groups = [
            CollectionPublic.from_domain(collection=group)
            for group in assistant.collections
        ]

        integration_knowledge_list = (
            IntegrationKnowledgeAssembler.to_knowledge_model_list(
                items=assistant.integration_knowledge_list
            )
        )

        # Calculate model info
        model_info = None
        if assistant.completion_model:
            prompt_tokens = 0
            prompt_text = assistant.get_prompt_text()
            if prompt_text:
                try:
                    prompt_tokens = count_assistant_prompt_tokens(
                        prompt_text, assistant.completion_model.name
                    )
                except Exception:
                    # If token counting fails, don't break the response
                    pass

            model_info = ModelInfo(
                name=assistant.completion_model.name,
                max_input_tokens=assistant.completion_model.max_input_tokens,
                max_output_tokens=assistant.completion_model.max_output_tokens,
                prompt_tokens=prompt_tokens,
            )

        mcp_servers: list[MCPServerPublicDict] = [
            cast(
                MCPServerPublicDict,
                MCPServerAssembler.to_dict_with_tools(
                    server, with_address=sees_connection_details(self.user)
                ),
            )
            for server in assistant.mcp_servers
        ]

        assert assistant.user is not None

        effective_config_public = (
            self._build_effective_config_public(effective_config)
            if effective_config is not None
            else None
        )

        return AssistantPublic(
            created_at=assistant.created_at,
            updated_at=assistant.updated_at,
            id=assistant.id,
            space_id=assistant.space_id,
            name=assistant.name,
            prompt=prompt,
            attachments=attachments,
            allowed_attachments=allowed_attachments,
            user=assistant.user,
            groups=groups,
            websites=[
                WebsitePublic.from_domain(website) for website in assistant.websites
            ],
            integration_knowledge_list=integration_knowledge_list,
            mcp_servers=mcp_servers,
            mcp_tools=[
                MCPToolSetting(tool_id=tool_id, is_enabled=is_enabled)
                for tool_id, is_enabled in assistant.mcp_tools
            ],
            enabled_capabilities=assistant.enabled_capabilities,
            presentation_template=DocumentTemplateChoicePublic(
                mode=assistant.presentation_template.mode,
                template_id=assistant.presentation_template.template_id,
            ),
            document_template=DocumentTemplateChoicePublic(
                mode=assistant.document_template.mode,
                template_id=assistant.document_template.template_id,
            ),
            available_capabilities=assistant.available_capabilities,
            completion_model=completion_model,
            completion_model_kwargs=assistant.completion_model_kwargs,
            logging_enabled=assistant.logging_enabled,
            published=assistant.published,
            tools=tools,
            specialists=specialists,
            permissions=permissions,
            description=assistant.description,
            insight_enabled=assistant.insight_enabled,
            # Governed value so the chat surfaces the mode the ask will use.
            inline_file_text=select_effective_inline_file_text(
                assistant.inline_file_text, effective_config
            ),
            knowledge_mode=assistant.knowledge_mode,
            rerank_model_id=assistant.rerank_model_id,
            type=assistant.type,
            data_retention_days=assistant.data_retention_days,
            metadata_json=assistant.metadata_json,
            model_info=model_info,
            icon_id=assistant.icon_id,
            effective_config=effective_config_public,
            is_help_assistant=is_help_assistant,
        )

    def from_assistant_to_default_assistant_model(
        self,
        assistant: Assistant,
        permissions: list["ResourcePermission"],
        effective_config: "EffectiveConfig | None" = None,
    ):
        assistant_public = self.from_assistant_to_model(
            assistant=assistant,
            permissions=permissions,
            effective_config=effective_config,
        )

        # We need to check if the assistant is a default assistant
        assistant_data = assistant_public.model_dump()
        if assistant.is_default:
            assistant_data["type"] = AssistantType.DEFAULT_ASSISTANT
        return DefaultAssistant(
            **assistant_data,
        )
