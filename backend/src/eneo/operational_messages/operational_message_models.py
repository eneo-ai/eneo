from datetime import datetime
from enum import Enum
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

MESSAGE_MAX_LENGTH = 1000


class OperationalMessageSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"


class OperationalMessageStatus(str, Enum):
    SCHEDULED = "scheduled"
    ACTIVE = "active"
    ENDED = "ended"


class OperationalMessageScope(str, Enum):
    """Where a message shows."""

    ORGANISATION = "organisation"
    SPACE = "space"
    ASSISTANT = "assistant"
    MODEL = "model"


class OperationalMessageWrite(BaseModel):
    """Create or replace a message. ``ends_at`` null means "no end"."""

    message: str = Field(min_length=1, max_length=MESSAGE_MAX_LENGTH)
    severity: OperationalMessageSeverity = OperationalMessageSeverity.INFO
    starts_at: AwareDatetime
    ends_at: AwareDatetime | None = None
    scope_type: OperationalMessageScope = Field(
        default=OperationalMessageScope.ORGANISATION,
        description=(
            "Where the message shows: to everyone in the organisation, or only"
            " where one space, assistant or model is used."
        ),
    )
    scope_id: UUID | None = Field(
        default=None,
        description=(
            "The space, assistant or completion model the message targets."
            " Leave empty for the organisation."
        ),
    )
    show_in_public: bool = Field(
        default=False,
        description=(
            "Also show the message in public and embedded widgets, whose"
            " visitors are not members of the organisation."
        ),
    )

    @field_validator("message")
    @classmethod
    def _message_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message cannot be empty")
        return value

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        organisation = self.scope_type == OperationalMessageScope.ORGANISATION
        if organisation and self.scope_id is not None:
            raise ValueError("scope_id must be empty for the organisation")
        if not organisation and self.scope_id is None:
            raise ValueError("scope_id is required for this scope_type")
        return self


class OperationalMessage(BaseModel):
    id: UUID
    tenant_id: UUID
    message: str
    severity: OperationalMessageSeverity
    starts_at: datetime
    ends_at: datetime | None
    scope_type: OperationalMessageScope
    scope_id: UUID | None
    show_in_public: bool
    created_at: datetime
    updated_at: datetime
    # Resolved for the admin lists; not stored on the message.
    scope_name: str | None = None
    space_id: UUID | None = None
    created_by: str | None = None

    def status_at(self, now: datetime) -> OperationalMessageStatus:
        if now < self.starts_at:
            return OperationalMessageStatus.SCHEDULED
        if self.ends_at is not None and now >= self.ends_at:
            return OperationalMessageStatus.ENDED
        return OperationalMessageStatus.ACTIVE


class OperationalMessageAdmin(BaseModel):
    """Admin view: every field, and the status at the time of the request."""

    id: UUID
    message: str
    severity: OperationalMessageSeverity
    starts_at: datetime
    ends_at: datetime | None
    status: OperationalMessageStatus
    scope_type: OperationalMessageScope
    scope_id: UUID | None
    scope_name: str | None = Field(
        description="The name of the space, assistant or model the message targets."
    )
    space_id: UUID | None = Field(
        description="The space of a space or assistant target, for linking to it."
    )
    show_in_public: bool
    created_by: str | None = Field(
        description="The email of whoever created the message, if they still exist."
    )
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, item: OperationalMessage, now: datetime) -> Self:
        return cls(
            id=item.id,
            message=item.message,
            severity=item.severity,
            starts_at=item.starts_at,
            ends_at=item.ends_at,
            status=item.status_at(now),
            scope_type=item.scope_type,
            scope_id=item.scope_id,
            scope_name=item.scope_name,
            space_id=item.space_id,
            show_in_public=item.show_in_public,
            created_by=item.created_by,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )


class OperationalMessageBanner(BaseModel):
    """What a user's banner needs, and nothing more."""

    id: UUID
    message: str
    severity: OperationalMessageSeverity
    starts_at: datetime
    ends_at: datetime | None

    @classmethod
    def from_domain(cls, item: OperationalMessage) -> Self:
        return cls(
            id=item.id,
            message=item.message,
            severity=item.severity,
            starts_at=item.starts_at,
            ends_at=item.ends_at,
        )
