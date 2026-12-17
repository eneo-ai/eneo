# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.

"""Resource identities are scoped to their assistant. Only IDs are persisted."""

from collections import Counter
from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

ResourceKind = Literal[
    "specialist",
    "collection",
    "website",
    "integration",
    "attachment",
    "tool",
    "web_search",
]
AccessState = Literal["allowed", "blocked", "unavailable", "pending"]


class WidgetGrant(BaseModel):
    model_config = ConfigDict(frozen=True)
    assistant_id: UUID
    kind: ResourceKind
    resource_id: UUID
    server_id: UUID | None = None


class WidgetAccessScope(BaseModel):
    """The grants in force. None follows live bindings, an empty set allows none."""

    model_config = ConfigDict(frozen=True)
    approved: frozenset[WidgetGrant] | None = None

    def permits(
        self,
        assistant_id: UUID,
        kind: ResourceKind,
        resource_id: UUID,
        server_id: UUID | None = None,
    ) -> bool:
        return (
            self.approved is None
            or WidgetGrant(
                assistant_id=assistant_id,
                kind=kind,
                resource_id=resource_id,
                server_id=server_id,
            )
            in self.approved
        )


class WidgetResource(BaseModel):
    kind: ResourceKind
    name: str
    server_name: str | None = None
    state: AccessState
    grant: WidgetGrant | None


class WidgetAssistantAccess(BaseModel):
    assistant_id: UUID
    name: str
    resources: list[WidgetResource]


class WidgetGrantChange(BaseModel):
    kind: ResourceKind
    added: int
    removed: int


class WidgetAccessReview(BaseModel):
    """The same publication decision in the editor, the overview and the write."""

    assistants: list[WidgetAssistantAccess]
    approval_required: bool
    previous_grants: frozenset[WidgetGrant] | None = Field(
        default=None, exclude=True, repr=False
    )
    retention_days: int
    daily_token_budget: int
    messages_per_visitor_10min: int
    messages_per_ip_hour: int
    max_question_chars: int
    max_session_turns: int
    bot_protection: str
    allowed_origins: list[str]
    show_sources: bool
    show_specialist_answers: bool
    show_tool_activity: bool
    store_feedback_text: bool

    @computed_field
    @property
    def changes_since_approval(self) -> list[WidgetGrantChange]:
        """Compare identities so a replacement counts even if the name is unchanged.

        Return only counts. Names and IDs of previously approved resources can
        belong to assistants the reviewer can no longer see.
        """
        if self.previous_grants is None:
            return []
        current = set(self.grants())
        added: Counter[ResourceKind] = Counter(
            g.kind for g in current - self.previous_grants
        )
        removed: Counter[ResourceKind] = Counter(
            g.kind for g in self.previous_grants - current
        )
        return [
            WidgetGrantChange(kind=kind, added=added[kind], removed=removed[kind])
            for kind in sorted(added.keys() | removed.keys())
        ]

    @computed_field
    @property
    def fingerprint(self) -> str:
        # Widget revisions do not move on changes to an assistant or policy.
        return sha256(
            self.model_dump_json(exclude={"fingerprint"}).encode()
        ).hexdigest()

    def has(self, kind: ResourceKind, state: AccessState) -> bool:
        return any(
            resource.kind == kind and resource.state == state
            for assistant in self.assistants
            for resource in assistant.resources
        )

    def grants(self) -> list[WidgetGrant]:
        return [
            resource.grant
            for assistant in self.assistants
            for resource in assistant.resources
            if resource.grant is not None and resource.state in ("allowed", "pending")
        ]
