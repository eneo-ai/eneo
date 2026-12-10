from datetime import datetime
from typing import Optional
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import TIMESTAMP, Boolean, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.base_class import BasePublic
from eneo.database.tables.spaces_table import Spaces
from eneo.database.tables.tenant_table import Tenants
from eneo.database.tables.users_table import Users


class OperationalMessages(BasePublic):
    """A banner that tells users about a disruption or planned maintenance.

    The message shows from ``starts_at``. With ``ends_at`` it stops at that
    time; without it, it shows until someone removes it.

    ``scope_type`` decides where it shows: to the whole organisation, or only
    where one space, assistant or model is used. The column for that target
    is set and the others are null, so removing the target removes its
    messages.
    """

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey(Tenants.id, ondelete="CASCADE"), index=True
    )
    message: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16), server_default="info")
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    ends_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    scope_type: Mapped[str] = mapped_column(String(16), server_default="organisation")
    space_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Spaces.id, ondelete="CASCADE"), nullable=True, index=True
    )
    assistant_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Assistants.id, ondelete="CASCADE"), nullable=True, index=True
    )
    completion_model_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(CompletionModels.id, ondelete="CASCADE"), nullable=True, index=True
    )
    show_in_public: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_by_user_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey(Users.id, ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        sa.CheckConstraint(
            "severity IN ('info', 'warning')",
            name="ck_operational_messages_severity",
        ),
        sa.CheckConstraint(
            "ends_at IS NULL OR ends_at > starts_at",
            name="ck_operational_messages_window",
        ),
        sa.CheckConstraint(
            "(scope_type = 'organisation' AND space_id IS NULL"
            " AND assistant_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'space' AND space_id IS NOT NULL"
            " AND assistant_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'assistant' AND assistant_id IS NOT NULL"
            " AND space_id IS NULL AND completion_model_id IS NULL)"
            " OR (scope_type = 'model' AND completion_model_id IS NOT NULL"
            " AND space_id IS NULL AND assistant_id IS NULL)",
            name="ck_operational_messages_scope",
        ),
    )
