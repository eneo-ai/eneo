from typing import Optional
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eneo.database.tables.ai_models_table import CompletionModels, RerankModels
from eneo.database.tables.assistant_template_table import AssistantTemplates
from eneo.database.tables.base_class import BaseCrossReference, BasePublic
from eneo.database.tables.capabilities_table import AssistantCapabilities
from eneo.database.tables.collections_table import CollectionsTable
from eneo.database.tables.document_templates_table import AssistantDocumentTemplates
from eneo.database.tables.files_table import Files, file_usage
from eneo.database.tables.icons_table import Icons
from eneo.database.tables.integration_table import IntegrationKnowledge
from eneo.database.tables.mcp_server_table import MCPServers
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.users_table import Users
from eneo.database.tables.websites_table import Websites
from eneo.files.file_models import FileUsageKind

# Marks an assistant converted from a group chat; its conversation texts keep
# the group's retention rule. Only a conversion writes it, clients own the
# other metadata.
MIGRATED_GROUP_CHAT_METADATA_KEY = "migrated_from_group_chat"


class Assistants(BasePublic):
    capabilities: Mapped[list[AssistantCapabilities]] = relationship(
        lazy="selectin", cascade="all, delete-orphan"
    )
    document_template_choice: Mapped[Optional[AssistantDocumentTemplates]] = (
        relationship(lazy="selectin", cascade="all, delete-orphan", uselist=False)
    )
    name: Mapped[str] = mapped_column()
    completion_model_kwargs: Mapped[Optional[dict[str, object]]] = mapped_column(JSONB)
    guardrail_active: Mapped[Optional[bool]] = mapped_column()
    logging_enabled: Mapped[bool] = mapped_column()
    is_default: Mapped[bool] = mapped_column()
    published: Mapped[bool] = mapped_column()
    description: Mapped[Optional[str]] = mapped_column()
    insight_enabled: Mapped[bool] = mapped_column(default=False)
    # When False, an attached file whose original is available via signed URL is
    # surfaced to the model as that URL only (text not inlined) — e.g. to keep a
    # large CSV from blowing the context window. Default True preserves the
    # historical inline-the-extracted-text behavior for existing assistants.
    inline_file_text: Mapped[bool] = mapped_column(default=True, server_default="true")
    # How attached knowledge reaches the model: "tool" exposes it as a
    # searchable MCP tool the model calls on demand; "inject" retrieves on
    # every turn and packs chunks into the prompt (legacy behavior, also the
    # runtime fallback for models without tool calling).
    knowledge_mode: Mapped[str] = mapped_column(
        default="inject", server_default="inject"
    )
    data_retention_days: Mapped[Optional[int]] = mapped_column()
    metadata_json: Mapped[Optional[dict[str, object]]] = mapped_column(JSONB)
    hidden: Mapped[bool] = mapped_column(default=False, nullable=False)
    origin: Mapped[str] = mapped_column(
        default="user", nullable=False, server_default="user"
    )
    managing_flow_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey("flows.id", ondelete="RESTRICT"),
        nullable=True,
    )
    # TODO: refactor since this is a somewhat weird solution having a
    # type column. The reason is bc front-end wants a non-nullable
    # "type" field in a bunch of models. Thus a field with a default
    # value cannot be used. Just adding it to all constructors and
    # factories => issues with model validation.
    # This was quickest, simplest solution.
    type: Mapped[str] = mapped_column(default="assistant")

    # Foreign keys
    user_id: Mapped[UUID] = mapped_column(ForeignKey(Users.id, ondelete="CASCADE"))
    completion_model_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(CompletionModels.id),
    )
    space_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Spaces.id, ondelete="CASCADE"),
    )
    template_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(AssistantTemplates.id, ondelete="SET NULL")
    )
    icon_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Icons.id, ondelete="SET NULL"), nullable=True
    )
    # The reranker the assistant's retrieval uses; NULL = vector order only.
    # SET NULL: a reranker can be removed while assistants point at it, they
    # fall back to vector order (#1035). Read by the retrieval step, written
    # by the assistant editor; both arrive in later tasks.
    rerank_model_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(RerankModels.id, ondelete="SET NULL"), nullable=True, index=True
    )

    # relationships
    groups: Mapped[list[CollectionsTable]] = relationship(
        secondary="assistants_groups", order_by=CollectionsTable.created_at
    )
    websites: Mapped[list[Websites]] = relationship(
        secondary="assistants_websites", order_by=Websites.created_at
    )
    integration_knowledge_list: Mapped[list[IntegrationKnowledge]] = relationship(
        secondary="assistant_integration_knowledge",
        order_by=IntegrationKnowledge.created_at,
    )
    mcp_servers: Mapped[list[MCPServers]] = relationship(
        secondary="assistant_mcp_servers", order_by=MCPServers.created_at
    )
    user: Mapped[Users] = relationship()
    completion_model: Mapped[Optional[CompletionModels]] = relationship()
    attachments: Mapped[list["AssistantsFiles"]] = relationship(
        order_by="AssistantsFiles.created_at", viewonly=True
    )
    template: Mapped[Optional[AssistantTemplates]] = relationship(viewonly=True)

    assistant_groups: Mapped[list["AssistantsGroups"]] = relationship(viewonly=True)
    assistant_integration_knowledge: Mapped[list["AssistantIntegrationKnowledge"]] = (
        relationship(viewonly=True)
    )
    assistant_websites: Mapped[list["AssistantsWebsites"]] = relationship(viewonly=True)
    assistant_mcp_servers: Mapped[list["AssistantMCPServers"]] = relationship(
        viewonly=True
    )
    assistant_mcp_server_tools: Mapped[list["AssistantMCPServerTools"]] = relationship(
        viewonly=True
    )
    assistant_specialists: Mapped[list["AssistantSpecialists"]] = relationship(
        foreign_keys="AssistantSpecialists.assistant_id", viewonly=True
    )

    __table_args__ = (
        CheckConstraint(
            "origin IN ('user','flow_managed')",
            name="ck_assistants_origin",
        ),
        CheckConstraint(
            "(origin = 'user' AND managing_flow_id IS NULL) OR "
            "(origin = 'flow_managed' AND managing_flow_id IS NOT NULL)",
            name="ck_assistants_origin_flow_owner",
        ),
        CheckConstraint(
            "origin <> 'flow_managed' OR hidden = true",
            name="ck_assistants_flow_managed_hidden",
        ),
        Index("ix_assistants_origin_managing_flow", "origin", "managing_flow_id"),
        Index(
            "uq_assistants_space_id_id",
            "space_id",
            "id",
            unique=True,
        ),
        # Serves the keyset walk in get_personal_defaults_page: pages order by
        # (created_at, id) and only default assistants qualify, so a partial
        # index gives every page an ordered range scan instead of re-sorting
        # the tenant's remaining rows.
        Index(
            "ix_assistants_default_created_at_id",
            "created_at",
            "id",
            postgresql_where=sa.text("is_default = true"),
        ),
        Index(
            "ix_assistants_icon_id",
            "icon_id",
            postgresql_where=sa.text("icon_id IS NOT NULL"),
        ),
        {"extend_existing": True},  # Temporary
    )


class AssistantsGroups(BaseCrossReference):
    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[UUID] = mapped_column(
        ForeignKey(CollectionsTable.id, ondelete="CASCADE"), primary_key=True
    )


class AssistantsWebsites(BaseCrossReference):
    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    website_id: Mapped[UUID] = mapped_column(
        ForeignKey(Websites.id, ondelete="CASCADE"), primary_key=True
    )


class AssistantsFiles(BaseCrossReference):
    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[UUID] = mapped_column(
        ForeignKey(Files.id, ondelete="CASCADE"),
        primary_key=True,
        info=file_usage(FileUsageKind.ASSISTANT_ATTACHMENT),
    )
    # False = "open with tool": the attachment reaches the model only as a
    # signed reference URL a tool can read, never as inlined text.
    inline_text: Mapped[bool] = mapped_column(nullable=False, server_default="true")

    # Relationships
    file: Mapped[Files] = relationship()

    __table_args__ = (Index("ix_assistants_files_file_id", "file_id"),)


class AssistantIntegrationKnowledge(BasePublic):
    __tablename__ = "assistant_integration_knowledge"  # type: ignore[assignment]

    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE")
    )
    integration_knowledge_id: Mapped[UUID] = mapped_column(
        ForeignKey(IntegrationKnowledge.id, ondelete="CASCADE")
    )


class AssistantSpecialists(BaseCrossReference):
    """Other assistants in the same space that this assistant may consult.

    The consulting assistant orchestrates: it asks its specialists focused
    questions and writes one combined answer. Specialists are consulted
    without their own specialists (depth one). ``description`` tells the
    orchestrator what the specialist is for; empty means the specialist's
    own description applies.
    """

    __tablename__ = "assistants_specialists"  # type: ignore[assignment]

    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    specialist_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    description: Mapped[Optional[str]] = mapped_column(nullable=True)


class AssistantMCPServers(BaseCrossReference):
    """Assistant-level MCP server selection.

    Note: MCP servers are accessed via `Assistants.mcp_servers` (direct many-to-many).
    This association table follows the same pattern as AssistantsGroups/AssistantsWebsites.
    """

    __tablename__ = "assistant_mcp_servers"  # type: ignore[assignment]

    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    mcp_server_id: Mapped[UUID] = mapped_column(
        ForeignKey(MCPServers.id, ondelete="CASCADE"), primary_key=True
    )


class AssistantMCPServerTools(BaseCrossReference):
    """Assistant-level tool permissions."""

    __tablename__ = "assistant_mcp_server_tools"  # type: ignore[assignment]

    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), primary_key=True
    )
    mcp_server_tool_id: Mapped[UUID] = mapped_column(
        ForeignKey("mcp_server_tools.id", ondelete="CASCADE"), primary_key=True
    )

    is_enabled: Mapped[bool] = mapped_column(server_default="True", nullable=False)
