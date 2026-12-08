from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.flows.application.flow_retention_authz import (
    require_retention_manage,
    require_retention_view,
)
from eneo.flows.domain.flow_retention_hold import FlowRetentionHoldReviewLimit
from eneo.flows.domain.flow_run_retention_policy import (
    FlowRunInputFileRetention,
    FlowRunRetentionFlowTargetPage,
    FlowRunRetentionPolicy,
    FlowRunRetentionPolicySettings,
    FlowRunRetentionScope,
    FlowRunRetentionSpaceTargetPage,
)
from eneo.flows.flow_access_policy import FlowApiAction, user_can_perform_flow_action
from eneo.flows.infrastructure.flow_retention_repo import FlowRetentionRepository
from eneo.flows.infrastructure.flow_run_retention_policy_repo import (
    FlowRunRetentionPolicyChange,
    FlowRunRetentionPolicyRepository,
)
from eneo.main.exceptions import UnauthorizedException
from eneo.main.models import NOT_PROVIDED, NotProvided
from eneo.settings.settings import (
    FlowRunHistoryPurgeBlockedPublic,
    FlowRunHistoryPurgePublic,
)
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.actors.actor_manager import ActorManager
    from eneo.spaces.space_repo import SpaceRepository


class FlowRunRetentionPolicyService:
    def __init__(
        self,
        *,
        user: UserInDB,
        repository: FlowRunRetentionPolicyRepository,
        audit_service: AuditService,
        space_repo: SpaceRepository,
        actor_manager: ActorManager,
    ) -> None:
        self.user = user
        self.repository = repository
        self.audit_service = audit_service
        self.space_repo = space_repo
        self.actor_manager = actor_manager

    async def list_space_targets(
        self,
        *,
        limit: int,
        offset: int,
    ) -> FlowRunRetentionSpaceTargetPage:
        require_retention_view(self.user)
        return await self.repository.list_space_targets(
            tenant_id=self.user.tenant_id,
            limit=limit,
            offset=offset,
        )

    async def list_flow_targets(
        self,
        *,
        space_id: UUID,
        limit: int,
        offset: int,
    ) -> FlowRunRetentionFlowTargetPage:
        require_retention_view(self.user)
        return await self.repository.list_flow_targets(
            tenant_id=self.user.tenant_id,
            space_id=space_id,
            limit=limit,
            offset=offset,
        )

    async def get_flow(self, *, flow_id: UUID) -> FlowRunRetentionPolicySettings:
        require_retention_view(self.user)
        return await self.repository.get_flow(
            tenant_id=self.user.tenant_id,
            flow_id=flow_id,
        )

    async def replace_flow(
        self,
        *,
        flow_id: UUID,
        policy: FlowRunRetentionPolicy | None,
        expected_effective_days: int | None | NotProvided = NOT_PROVIDED,
        expected_inherited_days: int | None | NotProvided = NOT_PROVIDED,
    ) -> FlowRunRetentionPolicySettings:
        require_retention_manage(self.user)
        await self._require_space_retention_role(flow_id)
        change = await self.repository.replace_flow(
            tenant_id=self.user.tenant_id,
            flow_id=flow_id,
            policy=policy,
            expected_effective_days=expected_effective_days,
            expected_inherited_days=expected_inherited_days,
        )
        await self._audit_change(change)
        return change.after

    async def replace_flow_input_files(
        self,
        *,
        flow_id: UUID,
        input_files: FlowRunInputFileRetention | None,
    ) -> FlowRunRetentionPolicySettings:
        """The time for a Flow's uploaded run files is set by whoever sets the
        Flow's time for its runs."""
        require_retention_manage(self.user)
        await self._require_space_retention_role(flow_id)
        change = await self.repository.replace_flow_input_files(
            tenant_id=self.user.tenant_id,
            flow_id=flow_id,
            input_files=input_files,
        )
        before, after = change.before.input_files, change.after.input_files
        if before != after:
            await self.audit_service.log(
                tenant_id=self.user.tenant_id,
                user=self.user,
                action=ActionType.FLOW_RUN_RETENTION_POLICY_CHANGED,
                entity_type=EntityType.FLOW,
                entity_id=flow_id,
                description="Changed the retention time for a Flow's uploaded run files.",
                metadata={
                    "scope": FlowRunRetentionScope.FLOW.value,
                    "scope_id": str(flow_id),
                    "setting": "input_file_retention_hours",
                    "previous_value": before.hours if before is not None else None,
                    "new_value": after.hours if after is not None else None,
                },
                required=True,
            )
        return change.after

    async def _require_space_retention_role(self, flow_id: UUID) -> None:
        """Who may set a Flow's own time, after ``require_retention_manage``.

        In a personal space, its owner with the right to edit Flows there:
        ``flows_manage`` (the Flow API's EDIT) and
        ``SpaceActor.can_edit_flows``. This mirrors ``_ensure_can_mutate``
        behind the Flow API's ``can_edit``, without its draft-owner check,
        which a personal space's owner always passes. In any other space,
        whoever sets retention there (``SpaceActor.can_edit_retention``):
        the space admin."""
        space_id = await self.repository.get_flow_space_id(
            tenant_id=self.user.tenant_id, flow_id=flow_id
        )
        facts = await self.space_repo.get_space_access_facts(space_id)
        actor = self.actor_manager.get_space_actor(facts)
        if facts.is_personal():
            allowed = (
                user_can_perform_flow_action(self.user, FlowApiAction.EDIT)
                and actor.can_edit_flows()
            )
        else:
            allowed = actor.can_edit_retention()
        if not allowed:
            raise UnauthorizedException(
                "Only space admins can change a Flow's retention time",
                code="forbidden_action",
                context={
                    "resource_type": "flow",
                    "action": "update_retention",
                    "auth_layer": "domain_policy",
                },
            )

    async def purge_due_history(
        self,
        *,
        dry_run: bool,
        limit: int,
        space_id: UUID | None = None,
        flow_id: UUID | None = None,
    ) -> FlowRunHistoryPurgePublic:
        require_retention_manage(self.user)
        tenant_id = self.user.tenant_id
        if flow_id is not None:
            scope, scope_id = (
                FlowRunRetentionScope.FLOW,
                (
                    await self.repository.get_flow(tenant_id=tenant_id, flow_id=flow_id)
                ).scope_id,
            )
        elif space_id is not None:
            scope, scope_id = (
                FlowRunRetentionScope.SPACE,
                (
                    await self.repository.require_space(
                        tenant_id=tenant_id, space_id=space_id
                    )
                ),
            )
        else:
            scope, scope_id = FlowRunRetentionScope.ORGANIZATION, tenant_id
        result = await FlowRetentionRepository(
            self.repository.session
        ).purge_due_flow_run_history_for_tenant(
            tenant_id=self.user.tenant_id,
            now=datetime.now(timezone.utc),
            limit=limit,
            dry_run=dry_run,
            space_id=space_id,
            flow_id=flow_id,
        )
        response = FlowRunHistoryPurgePublic(
            dry_run=dry_run,
            scope=scope,
            candidate_count=result.candidate_count,
            purged_count=len(result.purged_run_ids),
            purged_run_ids=list(result.purged_run_ids),
            transcript_candidate_count=result.transcript_candidate_count,
            transcript_purged_count=result.transcript_purged_count,
            blocked=FlowRunHistoryPurgeBlockedPublic(
                undelivered_audit=result.blocked.skipped_undelivered_audit,
                unresolved_webhook=result.blocked.skipped_unresolved_webhook,
                legal_hold=result.blocked.skipped_legal_hold,
                counted_runs=result.blocked.counted_runs,
                complete=result.blocked.complete,
            ),
        )
        if not dry_run:
            await self.audit_service.log(
                tenant_id=self.user.tenant_id,
                user=self.user,
                action=ActionType.FLOW_RUN_HISTORY_PURGED,
                entity_type=self._entity_type(scope),
                entity_id=scope_id,
                description="Purged due Flow run history and expired unbound live transcripts.",
                metadata={
                    "scope": scope.value,
                    "scope_id": str(scope_id),
                    "tenant_id": str(self.user.tenant_id),
                    "space_id": str(space_id) if space_id is not None else None,
                    "flow_id": str(flow_id) if flow_id is not None else None,
                    "limit": limit,
                    "purged_count": response.purged_count,
                    "purged_run_ids": [str(run_id) for run_id in result.purged_run_ids],
                    "transcript_candidate_count": response.transcript_candidate_count,
                    "transcript_purged_count": response.transcript_purged_count,
                    "blocked": response.blocked.model_dump(),
                },
                required=True,
            )
        return response

    async def _audit_change(self, change: FlowRunRetentionPolicyChange) -> None:
        if not change.changed:
            return
        after = change.after
        await self.audit_service.log(
            tenant_id=self.user.tenant_id,
            user=self.user,
            action=ActionType.FLOW_RUN_RETENTION_POLICY_CHANGED,
            entity_type=self._entity_type(after.scope),
            entity_id=after.scope_id,
            description="Changed Flow run-history retention policy.",
            metadata={
                "scope": after.scope.value,
                "scope_id": str(after.scope_id),
                "previous_local_policy": self._audit_policy(change.before.local_policy),
                "new_local_policy": self._audit_policy(after.local_policy),
                "effective_policy": (
                    {"days": after.effective.effective_days}
                    if after.effective.effective_days is not None
                    else None
                ),
                "effective_source": after.effective.source,
            },
            required=True,
        )

    async def get_hold_review_limit(self) -> FlowRetentionHoldReviewLimit:
        require_retention_view(self.user)
        return await self.repository.get_hold_review_limit(
            tenant_id=self.user.tenant_id
        )

    async def replace_hold_review_limit(
        self, *, days: int | None
    ) -> FlowRetentionHoldReviewLimit:
        """The guardrail on legal holds belongs to the people who own the rules."""
        require_retention_manage(self.user)
        before, after = await self.repository.replace_hold_review_limit(
            tenant_id=self.user.tenant_id, days=days
        )
        if before != after:
            await self.audit_service.log(
                tenant_id=self.user.tenant_id,
                user=self.user,
                action=ActionType.FLOW_RUN_RETENTION_POLICY_CHANGED,
                entity_type=EntityType.TENANT_SETTINGS,
                entity_id=self.user.tenant_id,
                description="Changed the review limit for legal holds on Flow run history.",
                metadata={
                    "scope": FlowRunRetentionScope.ORGANIZATION.value,
                    "scope_id": str(self.user.tenant_id),
                    "setting": "hold_review_limit_days",
                    "previous_value": before.days,
                    "new_value": after.days,
                },
                required=True,
            )
        return after

    @staticmethod
    def _audit_policy(
        policy: FlowRunRetentionPolicy | None,
    ) -> dict[str, int] | None:
        if policy is None:
            return None
        return {"days": policy.days}

    @staticmethod
    def _entity_type(scope: FlowRunRetentionScope) -> EntityType:
        if scope is FlowRunRetentionScope.ORGANIZATION:
            return EntityType.TENANT_SETTINGS
        if scope is FlowRunRetentionScope.SPACE:
            return EntityType.SPACE
        return EntityType.FLOW
