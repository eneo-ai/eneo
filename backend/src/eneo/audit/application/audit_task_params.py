"""Task parameters for audit logging ARQ worker."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.actor_types import ActorType
from eneo.audit.domain.entity_types import EntityType
from eneo.audit.domain.outcome import Outcome


class AuditLogTaskParams(BaseModel):
    """Parameters for async audit log creation."""

    tenant_id: UUID
    actor_id: Optional[UUID] = None
    actor_type: ActorType = ActorType.USER
    action: ActionType
    entity_type: EntityType
    entity_id: UUID
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    description: str = Field(min_length=1, max_length=500)
    metadata: dict[str, Any] = Field(default_factory=dict)
    outcome: Outcome = Outcome.SUCCESS
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    request_id: Optional[UUID] = None
    error_message: Optional[str] = None

    @model_validator(mode="after")
    def validate_actor_id(self) -> "AuditLogTaskParams":
        if self.actor_type.requires_actor_id and self.actor_id is None:
            raise ValueError("actor_id required for non-system actions")
        return self


class ExportFormat(str, Enum):
    """Supported export file formats."""

    CSV = "csv"
    JSONL = "jsonl"


class AuditExportTaskParams(BaseModel):
    """Parameters for async audit log export job.

    Attributes:
        tenant_id: Tenant ID for multi-tenant isolation
        user_id: For GDPR export (user as actor OR target)
        actor_id: Filter by actor who performed actions
        action: Filter by single action type
        actions: Filter by several action types
        from_date: Filter from date (inclusive)
        to_date: Filter to date (inclusive)
        search: Filter by text in the description
        format: Export format (csv or jsonl)
        max_records: Maximum records to export (None for unlimited)
    """

    tenant_id: UUID
    user_id: Optional[UUID] = None  # GDPR export filter
    actor_id: Optional[UUID] = None
    action: Optional[ActionType] = None  # ActionType value
    actions: Optional[list[ActionType]] = None
    from_date: Optional[datetime] = None
    to_date: Optional[datetime] = None
    search: Optional[str] = None
    format: ExportFormat = ExportFormat.CSV
    max_records: Optional[int] = Field(default=None, ge=1)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dict for ARQ job serialization."""
        return {
            "tenant_id": str(self.tenant_id),
            "user_id": str(self.user_id) if self.user_id else None,
            "actor_id": str(self.actor_id) if self.actor_id else None,
            "action": self.action.value if self.action else None,
            "actions": [a.value for a in self.actions] if self.actions else None,
            "from_date": self.from_date.isoformat() if self.from_date else None,
            "to_date": self.to_date.isoformat() if self.to_date else None,
            "search": self.search,
            "format": self.format.value,
            "max_records": self.max_records,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditExportTaskParams":
        """Create from dict received by ARQ worker."""
        format_value = data.get("format", "csv")
        if format_value == "json":
            format_value = "jsonl"

        return cls(
            tenant_id=UUID(data["tenant_id"]),
            user_id=UUID(data["user_id"]) if data.get("user_id") else None,
            actor_id=UUID(data["actor_id"]) if data.get("actor_id") else None,
            action=ActionType(data["action"]) if data.get("action") else None,
            actions=[ActionType(a) for a in data["actions"]]
            if data.get("actions")
            else None,
            from_date=datetime.fromisoformat(data["from_date"])
            if data.get("from_date")
            else None,
            to_date=datetime.fromisoformat(data["to_date"])
            if data.get("to_date")
            else None,
            search=data.get("search"),
            format=ExportFormat(format_value),
            max_records=data.get("max_records"),
        )
