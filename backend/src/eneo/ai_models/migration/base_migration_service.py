"""Generic model-migration engine shared by completion and transcription.

The orchestration (validate → history → events → the attempt in a savepoint →
history → events), the per-entity repoint logic, spaces many-to-many handling,
counting and tenant filtering are all identical across model types and live
here. Each model type subclasses and supplies only its specifics:

  - the model table, the FK column name, the spaces link table, the entity map
    and migratable entity-type list (instance attributes set in `__init__`)
  - `_validate_migration_compatibility` (the model-specific compatibility rules)
  - `_special_entity_migrators` (e.g. completion's assistant kwargs reset)
  - `_after_execute` (e.g. completion's usage-stats recalculation)

A source model may be disabled because migration is how it is retired; the
target must remain enabled and tenant-owned. The source is latched
(`migrated_to_model_id`) only once no migratable surface still references it
(see `_has_remaining_source_references`), and a partial migration to a different
target than an earlier completed one is rejected (see the split-target guard in
`_check_partial_migrations`). The full-migration path the
frontend uses (entity_types omitted → all surfaces in one call) latches at once.

What a failure may say: a `ValidationException` is Eneo's own reason, written
for the administrator or operator who asked, and is stored and answered as it
is. Any other exception can carry statements and data, so the answer gets one
fixed sentence with the migration ID that finds the log entry (see
`_technical_failure`), and so do the history and the event when the attempt had
been recorded.
"""

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, true, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from eneo.ai_models.migration.model_migration_history_repo import (
    ModelMigrationHistoryRepo,
)
from eneo.completion_models.presentation.completion_model_models import (
    MigrationResult,
    ValidationResult,
)
from eneo.database.affected_rows import affected_row_count
from eneo.database.transaction_callbacks import after_outer_transaction
from eneo.events import (
    ModelMigrationCompleted,
    ModelMigrationFailed,
    ModelMigrationStarted,
    get_event_publisher,
)
from eneo.main.config import get_settings
from eneo.main.exceptions import ValidationException
from eneo.observability.error_log import log_error
from eneo.users.user import UserInDB

if TYPE_CHECKING:
    from eneo.security_classifications.domain.entities.security_classification import (
        SecurityClassification,
    )


class MigrationFailedError(ValidationException):
    """A migration that broke off for a technical reason instead of being refused.

    Still a ValidationException, because every route commits the recorded
    failure before it answers with the text. An operator's script gets 500.
    """


class BaseModelMigrationService:
    """Shared engine for migrating model usage between models of one type."""

    # Embedding migration is intentionally not wired up on this engine yet.
    # Completion and transcription migrations only *repoint* references (an FK
    # swap plus the spaces many-to-many), which is exactly what the generic
    # logic below does. Embedding is fundamentally different: the stored vectors
    # in collections, websites, integration_knowledge and info_blob_chunks were
    # produced by the old model, so switching embedding models means
    # *re-embedding* all of that knowledge — not just repointing it. The thinking
    # is that an embedding subclass would keep the same orchestration here but add
    # a re-embed step (recompute + replace vectors per knowledge source, ideally
    # as a background job since it can be large/slow), most naturally as an
    # `_after_execute` override, instead of treating it as a pure reference swap.

    # --- model-specific configuration (set by subclass __init__) -----------
    model_repo: Any
    history_repo: ModelMigrationHistoryRepo
    _model_table: Any
    _fk_column: str
    _spaces_link_table: Any
    _entity_table_map: dict[str, Any]
    _migratable_entity_types: list[str]

    def __init__(self, session: AsyncSession):
        self.session = session
        self.logger = logging.getLogger(self.__class__.__module__)
        self.event_publisher = get_event_publisher()
        self.settings = get_settings()

    # ------------------------------------------------------------------ hooks
    async def _validate_migration_compatibility(
        self, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> ValidationResult:
        raise NotImplementedError

    def _special_entity_migrators(self) -> dict[str, Any]:
        """entity_type -> async handler(from_id, to_id, tenant_id, table, tenant_condition).

        Override for model-specific repoint logic (e.g. completion's assistant
        kwargs reset). Default: none.
        """
        return {}

    async def _after_execute(
        self,
        migration_id: UUID,
        migrated_count: int,
        tenant_id: UUID,
        from_model_id: UUID,
    ) -> tuple[bool, bool]:
        """Hook run after a successful transactional migration. Returns
        (auto_recalculated, requires_manual_recalculation). Default: no-op."""
        return (False, False)

    @staticmethod
    def _is_blocker_code(code: str) -> bool:
        # Security classification mismatches cannot be overridden with confirm.
        return code.startswith("security_classification_insufficient")

    # ------------------------------------------------------------------ public
    async def validate_migration(
        self, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> ValidationResult:
        validation = await self._validate_migration_compatibility(
            from_model_id, to_model_id, tenant_id
        )
        await self._check_partial_migrations(from_model_id, to_model_id, tenant_id)
        return validation

    async def count_affected_per_type(
        self, model_id: UUID, tenant_id: UUID
    ) -> dict[str, int]:
        """Per-entity-type count of what a migration would move, plus a "total".

        Powers the migrate dialog's impact preview for model types that have no
        dedicated usage-stats service (e.g. transcription)."""
        counts: dict[str, int] = {}
        for entity_type in self._migratable_entity_types:
            counts[entity_type] = await self._count_entities_by_type(
                entity_type, model_id, tenant_id
            )
        counts["total"] = sum(counts.values())
        return counts

    async def migrate_model_usage(
        self,
        from_model_id: UUID,
        to_model_id: UUID,
        entity_types: list[str] | str | None = None,
        *,
        user: UserInDB,
        initiated_by: UUID | None = None,
        confirm_migration: bool = False,
        force_override: bool = False,
    ) -> MigrationResult:
        start_time = datetime.now(timezone.utc)
        migration_id = uuid4()
        # A deployment administrator runs in a tenant's context without acting
        # as the person whose account supplies that context.
        if initiated_by is None:
            initiated_by = user.id

        self.logger.info(
            "Starting model migration",
            extra={
                "migration_id": str(migration_id),
                "from_model_id": str(from_model_id),
                "to_model_id": str(to_model_id),
                "tenant_id": str(user.tenant_id),
                "user_id": str(initiated_by),
                "entity_types": entity_types,
                "confirm_migration": confirm_migration,
                "force_override": force_override,
            },
        )

        normalized_entity_types: list[str] | None
        if isinstance(entity_types, str):
            normalized_entity_types = [entity_types]
        elif entity_types is None:
            normalized_entity_types = None
        else:
            # Moved twice, a type would be reported with what the second time found.
            normalized_entity_types = list(dict.fromkeys(entity_types))

        if normalized_entity_types is not None:
            invalid_types = [
                t
                for t in normalized_entity_types
                if t not in self._migratable_entity_types
            ]
            if invalid_types:
                raise ValidationException(
                    f"Invalid entity types: {invalid_types}. "
                    f"Valid types are: {self._migratable_entity_types}"
                )

        final_entity_types: list[str] = normalized_entity_types or list(
            self._migratable_entity_types
        )

        # Validate models exist and belong to tenant
        try:
            await self._lock_models(from_model_id, to_model_id, user.tenant_id)
            from_model = await self.model_repo.one_or_none(model_id=from_model_id)
            if from_model is None:
                raise ValidationException(
                    f"Source model not found: your organization has no model with ID '{from_model_id}'."
                )
            to_model = await self.model_repo.one_or_none(model_id=to_model_id)
            if to_model is None:
                raise ValidationException(
                    f"Target model not found: your organization has no model with ID '{to_model_id}'."
                )
            if from_model_id == to_model_id:
                raise ValidationException(
                    f"Invalid migration: source and target models are the same ('{from_model.name}')."
                )

            self._ensure_not_already_migrated(from_model, to_model)
            await self._check_partial_migrations(
                from_model_id, to_model_id, user.tenant_id
            )

            source_owned = await self.session.execute(
                select(self._model_table).where(
                    and_(
                        self._model_table.id == from_model_id,
                        self._model_table.tenant_id == user.tenant_id,
                    )
                )
            )
            if not source_owned.scalar_one_or_none():
                raise ValidationException(
                    f"Source model not available: '{from_model.name}' does not belong to your organization."
                )

            to_enabled = await self.session.execute(
                select(self._model_table).where(
                    and_(
                        self._model_table.id == to_model_id,
                        self._model_table.tenant_id == user.tenant_id,
                        self._model_table.is_enabled == True,  # noqa: E712
                    )
                )
            )
            if not to_enabled.scalar_one_or_none():
                raise ValidationException(
                    f"Target model not available: '{to_model.name}' is not enabled for your organization."
                )

            affected_count = await self._count_affected_entities(
                from_model_id, final_entity_types, user.tenant_id
            )

            await self.history_repo.create_migration_history(
                migration_id=migration_id,
                tenant_id=user.tenant_id,
                from_model_id=from_model_id,
                to_model_id=to_model_id,
                from_model_name=from_model.name,
                to_model_name=to_model.name,
                from_provider_type=getattr(from_model, "provider_type", None),
                to_provider_type=getattr(to_model, "provider_type", None),
                initiated_by=initiated_by,
                status="in_progress",
                entity_types=normalized_entity_types,
                affected_count=affected_count,
                started_at=start_time,
            )

        except ValidationException as ve:
            log_error(
                self.logger,
                logging.WARNING,
                "Migration validation rejected",
                error=ve,
                extra={
                    "from_model_id": str(from_model_id),
                    "to_model_id": str(to_model_id),
                },
            )
            raise
        except Exception as error:
            # The history has no row yet that could say it failed.
            raise self._technical_failure(
                error, migration_id=migration_id, tenant_id=user.tenant_id
            ) from error

        await self.event_publisher.publish(
            ModelMigrationStarted(
                migration_id=migration_id,
                from_model_id=from_model_id,
                to_model_id=to_model_id,
                affected_count=affected_count,
                initiated_by=initiated_by,
                timestamp=start_time,
            )
        )

        validation: ValidationResult | None = None
        try:
            # One savepoint for the whole attempt: what goes wrong anywhere in it
            # undoes the move and leaves a transaction that can record the failure.
            async with self.session.begin_nested():
                validation = await self._validate_migration_compatibility(
                    from_model_id, to_model_id, user.tenant_id
                )
                self._refuse_unless_accepted(
                    validation,
                    migration_id=migration_id,
                    confirm_migration=confirm_migration,
                    force_override=force_override,
                )
                details = await self._migrate_references(
                    from_model_id, to_model_id, final_entity_types, user.tenant_id
                )
                migrated_count = details["total"]
                (
                    auto_recalculated,
                    requires_manual_recalculation,
                ) = await self._after_execute(
                    migration_id, migrated_count, user.tenant_id, from_model_id
                )
                completed_at = datetime.now(timezone.utc)
                duration = (completed_at - start_time).total_seconds()
                await self.history_repo.update_migration_history(
                    migration_id=migration_id,
                    tenant_id=user.tenant_id,
                    status="completed",
                    migrated_count=migrated_count,
                    failed_count=0,
                    duration_seconds=duration,
                    completed_at=completed_at,
                    warnings=validation.warnings or None,
                    migration_details=details,
                )
        except ValidationException as refusal:
            await self._record_failure(
                refusal,
                migration_id=migration_id,
                tenant_id=user.tenant_id,
                start_time=start_time,
                warnings=validation.warnings if validation else None,
            )
            raise
        except Exception as error:
            failure = self._technical_failure(
                error, migration_id=migration_id, tenant_id=user.tenant_id
            )
            await self._record_failure(
                failure,
                migration_id=migration_id,
                tenant_id=user.tenant_id,
                start_time=start_time,
                failed_count=affected_count,
            )
            raise failure from error

        completed = ModelMigrationCompleted(
            migration_id=migration_id,
            migrated_count=migrated_count,
            duration_seconds=duration,
            timestamp=completed_at,
        )
        # A commit that fails undoes the migration.
        after_outer_transaction(
            self.session.sync_session,
            on_commit=lambda: self.event_publisher.publish(completed),
        )

        return MigrationResult(
            success=True,
            migrated_count=migrated_count,
            failed_count=0,
            details=details,
            duration=duration,
            migration_id=migration_id,
            warnings=validation.warnings,
            auto_recalculated=auto_recalculated,
            requires_manual_recalculation=requires_manual_recalculation,
        )

    # --------------------------------------------------------------- internals
    async def _lock_models(
        self, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> None:
        """Let one migration at a time decide about these models.

        The marker and the history say what an earlier migration did, so both are
        read only once a migration that is under way with either model has ended.
        What refers to the models can still be saved meanwhile: a foreign key's
        check does not wait for this lock.
        """
        model = self._model_table
        locked = await self.session.scalars(
            select(model)
            .where(
                model.id.in_([from_model_id, to_model_id]),
                model.tenant_id == tenant_id,
            )
            .order_by(model.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        locked.all()

    def _technical_failure(
        self, error: Exception, *, migration_id: UUID, tenant_id: UUID
    ) -> MigrationFailedError:
        """Log a failure that is not a refusal and return what to raise.

        Callers show a ValidationException's text to the person who asked, so
        every one raised here is a sentence of Eneo's own. The error's text can
        quote SQL or data: whoever reads about the failure gets a fixed sentence
        instead, and its id finds the log entry.
        """
        log_error(
            self.logger,
            logging.ERROR,
            "Model migration %s failed",
            migration_id,
            extra={"migration_id": str(migration_id), "tenant_id": str(tenant_id)},
            error=error,
        )
        cause = (
            "a database error"
            if isinstance(error, SQLAlchemyError)
            else "an unexpected error"
        )
        return MigrationFailedError(
            f"Migration failed because of {cause}. The server log has the "
            f"details under migration ID {migration_id}."
        )

    async def _record_failure(
        self,
        failure: ValidationException,
        *,
        migration_id: UUID,
        tenant_id: UUID,
        start_time: datetime,
        failed_count: int = 0,
        warnings: list[str] | None = None,
    ) -> None:
        """Note in the history why the attempt moved nothing, in the answer's words."""
        now = datetime.now(timezone.utc)
        await self.history_repo.update_migration_history(
            migration_id=migration_id,
            tenant_id=tenant_id,
            status="failed",
            migrated_count=0,
            failed_count=failed_count,
            duration_seconds=(now - start_time).total_seconds(),
            completed_at=now,
            error_message=str(failure),
            warnings=warnings,
        )
        await self.event_publisher.publish(
            ModelMigrationFailed(
                migration_id=migration_id,
                error_message=str(failure),
                timestamp=now,
            )
        )

    def _refuse_unless_accepted(
        self,
        validation: ValidationResult,
        *,
        migration_id: UUID,
        confirm_migration: bool,
        force_override: bool,
    ) -> None:
        """A security blocker needs `force_override`, and every issue, a blocker
        included, `confirm_migration`."""
        blockers = [
            warning
            for warning, code in zip(validation.warnings, validation.warning_codes)
            if self._is_blocker_code(code)
        ]
        if blockers and not force_override:
            raise ValidationException(
                f"Migration blocked by security classification: {', '.join(blockers)}"
            )
        warnings = ", ".join(validation.warnings)
        if not validation.compatible and not confirm_migration:
            raise ValidationException(
                f"Migration has compatibility issues: {warnings}. "
                "Set confirm_migration=true to proceed anyway."
            )
        extra = {"migration_id": str(migration_id)}
        if blockers:
            self.logger.warning(
                "User force-overrode security classification blocker: %s",
                ", ".join(blockers),
                extra=extra | {"force_override": True},
            )
        if not validation.compatible:
            self.logger.warning(
                "User confirmed migration despite compatibility issues: %s",
                warnings,
                extra=extra,
            )

    @staticmethod
    def _ensure_not_already_migrated(from_model: Any, to_model: Any) -> None:
        """A migrated model is closed for good: nothing can use it any more, so
        what is moved to it would stop working."""
        if getattr(from_model, "migrated_to_model_id", None) is not None:
            raise ValidationException(
                f"Source model '{from_model.name}' has already been migrated. "
                f"A model can only be migrated once."
            )
        if getattr(to_model, "migrated_to_model_id", None) is not None:
            raise ValidationException(
                f"Target model '{to_model.name}' has already been migrated. "
                f"Choose a model that is still in use."
            )

    async def _insufficient_classification(
        self, from_model_id: UUID, to_model: Any, tenant_id: UUID
    ) -> tuple[str, str] | None:
        """The blocker's (message, code) when spaces holding the source model
        would refuse the target for its classification, else None. Shared by
        subclass compat checks.

        Those spaces can require different levels, so the text and the code
        name the target's own classification ("none" without one).
        """
        target = to_model.security_classification
        spaces = await self._count_spaces_refusing(from_model_id, target, tenant_id)
        if spaces == 0:
            return None
        verb = "space requires" if spaces == 1 else "spaces require"
        message = (
            f"{spaces} {verb} a security classification, and the target model has none"
            if target is None
            else f"{spaces} {verb} a higher security classification than the "
            f"target model has ({target.name})"
        )
        return (
            message,
            f"security_classification_insufficient:{spaces}:"
            f"{target.name if target else 'none'}",
        )

    async def _count_spaces_refusing(
        self,
        from_model_id: UUID,
        target: "SecurityClassification | None",
        tenant_id: UUID,
    ) -> int:
        """Count spaces holding the source model that could not use the target.

        `SecurityClassification.is_greater_than` in SQL: no requirement applies
        while the organization has classifications turned off, and any of them,
        the lowest at level 0 too, is more than a model without one.
        """
        from eneo.database.tables.security_classifications_table import (
            SecurityClassification as SecurityClassifications,
        )
        from eneo.database.tables.spaces_table import Spaces
        from eneo.database.tables.tenant_table import Tenants

        link = self._spaces_link_table
        link_fk = getattr(link, self._fk_column)
        stmt = (
            select(func.count(Spaces.id))
            .select_from(Spaces)
            .join(link, link.space_id == Spaces.id)
            .join(
                SecurityClassifications,
                SecurityClassifications.id == Spaces.security_classification_id,
            )
            .join(Tenants, Tenants.id == Spaces.tenant_id)
            .where(
                link_fk == from_model_id,
                Spaces.tenant_id == tenant_id,
                Tenants.security_enabled,
            )
        )
        if target is not None:
            stmt = stmt.where(
                SecurityClassifications.security_level > target.security_level
            )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def _count_affected_entities(
        self, from_model_id: UUID, entity_types: list[str], tenant_id: UUID
    ) -> int:
        total_count = 0
        for entity_type in entity_types:
            total_count += await self._count_entities_by_type(
                entity_type, from_model_id, tenant_id
            )
        return total_count

    async def _count_entities_by_type(
        self, entity_type: str, model_id: UUID, tenant_id: UUID
    ) -> int:
        if entity_type == "spaces":
            return await self._count_spaces(model_id, tenant_id)

        if entity_type not in self._entity_table_map:
            self.logger.warning(f"Entity type {entity_type} not in entity table map")
            return 0

        table = self._entity_table_map[entity_type]
        tenant_condition = self._build_tenant_filter_condition(
            table, entity_type, tenant_id
        )
        stmt = (
            select(func.count())
            .select_from(table)
            .where(
                and_(
                    getattr(table, self._fk_column) == model_id,
                    tenant_condition,
                )
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def _count_spaces(self, model_id: UUID, tenant_id: UUID) -> int:
        from eneo.database.tables.spaces_table import Spaces

        link = self._spaces_link_table
        link_fk = getattr(link, self._fk_column)
        stmt = (
            select(func.count(link.space_id))
            .select_from(link)
            .join(Spaces, link.space_id == Spaces.id)
            .where(and_(link_fk == model_id, Spaces.tenant_id == tenant_id))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def _migrate_references(
        self,
        from_model_id: UUID,
        to_model_id: UUID,
        entity_types: list[str],
        tenant_id: UUID,
    ) -> dict[str, int]:
        results: dict[str, int] = {}
        for entity_type in entity_types:
            results[entity_type] = await self._migrate_entity_type(
                entity_type, from_model_id, to_model_id, tenant_id
            )
        results["total"] = sum(results.values())

        # `migrated_to_model_id` is a one-way latch. Full migrations usually
        # clear everything in one call; deliberate partial API calls may clear
        # the source over several calls. Latch only when no migratable surface
        # still references the source.
        if not await self._has_remaining_source_references(from_model_id, tenant_id):
            await self._mark_source_migrated(from_model_id, to_model_id)
        return results

    def _build_tenant_filter_condition(
        self, table: Any, entity_type: str, tenant_id: UUID
    ) -> ColumnElement[bool]:
        from eneo.database.tables.users_table import Users

        if entity_type in {"apps", "questions"}:
            return table.tenant_id == tenant_id
        elif entity_type in {"assistants", "services"}:
            return table.user_id.in_(
                select(Users.id).where(Users.tenant_id == tenant_id)
            )
        elif entity_type in {"assistant_templates", "app_templates"}:
            # Templates carry their own tenant_id and soft-delete marker. Scope
            # strictly to this tenant and skip soft-deleted rows so a migration
            # never counts or rebinds another tenant's or an already-deleted
            # template. Keep in sync with the usage service's copy.
            return and_(
                table.tenant_id == tenant_id,
                table.deleted_at.is_(None),
            )
        elif entity_type == "spaces":
            return table.tenant_id == tenant_id
        else:
            self.logger.warning(
                f"Unknown entity type for tenant filtering: {entity_type}"
            )
            return true()

    async def _check_partial_migrations(
        self, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> None:
        """A partial move reserves its destination until the source closes.

        At execution this query runs *after* locking both models. A → B and
        B → C share B's lock, so the second decision sees the first commit.
        Read the history and the retirement markers in the same snapshot.
        """
        model = self._model_table
        history = self.history_repo.table
        rows = await self.session.execute(
            select(model.id, model.migrated_to_model_id, history.to_model_id)
            .select_from(model)
            .outerjoin(
                history,
                and_(
                    history.from_model_id == model.id,
                    history.tenant_id == tenant_id,
                    model.migrated_to_model_id.is_(None),
                    model.deleted_at.is_(None),
                    history.status == "completed",
                    # Older attempts with repeated entity types could report
                    # zero moves even when the initial count was positive.
                    or_(history.migrated_count > 0, history.affected_count > 0),
                ),
            )
            .where(
                model.tenant_id == tenant_id,
                or_(
                    model.migrated_to_model_id.is_not(None),
                    history.to_model_id.is_not(None),
                ),
            )
            .distinct()
        )
        retired: dict[UUID, UUID] = {}
        partial: list[tuple[UUID, UUID]] = []
        for source, successor, destination in rows:
            if successor is not None:
                retired[source] = successor
            elif destination is not None:
                partial.append((source, destination))

        # Earlier releases could retire B while A → B was unfinished. Only
        # accept an explicit choice of B's live successor. If the move was
        # reversed back to A, there is no longer a separate target to honour.
        pending: dict[UUID, set[UUID]] = {}
        for source, destination in partial:
            visited: set[UUID] = set()
            while destination in retired and destination not in visited:
                visited.add(destination)
                destination = retired[destination]
            if destination != source:
                pending.setdefault(source, set()).add(destination)

        expected = pending.get(from_model_id)
        if expected and expected != {to_model_id}:
            raise ValidationException(
                "Source model has completed partial migration history to a "
                "different target. Complete the migration to its current target first."
            )

        if self._continues_existing_cycle(pending, from_model_id, to_model_id):
            return
        for source, destinations in pending.items():
            if from_model_id in destinations:
                raise ValidationException(
                    "This model is the target of an unfinished migration from "
                    f"'{source}'. Finish that migration before moving this model."
                )

    @staticmethod
    def _continues_existing_cycle(
        pending: dict[UUID, set[UUID]], source: UUID, target: UUID
    ) -> bool:
        """Let an old A → B → A finish one existing leg, never start a new one."""
        if pending.get(source) != {target}:
            return False
        seen: set[UUID] = set()
        while target not in seen:
            if target == source:
                return True
            seen.add(target)
            next_targets = pending.get(target)
            if not next_targets or len(next_targets) != 1:
                return False
            (target,) = next_targets
        return False

    async def _has_remaining_source_references(
        self, from_model_id: UUID, tenant_id: UUID
    ) -> bool:
        remaining = await self._count_affected_entities(
            from_model_id, list(self._migratable_entity_types), tenant_id
        )
        return remaining > 0

    async def _mark_source_migrated(
        self, from_model_id: UUID, to_model_id: UUID
    ) -> None:
        """Close the source, and let the target take over as the default.

        Nothing new may start on a migrated model, so the organisation's
        default cannot stay on one.
        """
        model = self._model_table
        if await self.session.scalar(
            select(model.is_default).where(model.id == from_model_id)
        ):
            await self.session.execute(
                update(model).where(model.id == to_model_id).values(is_default=True)
            )
        await self.session.execute(
            update(model)
            .where(model.id == from_model_id)
            .values(migrated_to_model_id=to_model_id, is_default=False)
        )

    async def _migrate_entity_type(
        self, entity_type: str, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> int:
        if entity_type == "spaces":
            return await self._migrate_spaces(from_model_id, to_model_id, tenant_id)

        if entity_type not in self._entity_table_map:
            self.logger.warning(f"Entity type {entity_type} not in entity table map")
            return 0

        table: Any = self._entity_table_map[entity_type]
        tenant_condition = self._build_tenant_filter_condition(
            table, entity_type, tenant_id
        )

        special = self._special_entity_migrators()
        if entity_type in special:
            return await special[entity_type](
                from_model_id, to_model_id, tenant_id, table, tenant_condition
            )

        stmt = (
            update(table)
            .where(
                and_(
                    getattr(table, self._fk_column) == from_model_id,
                    tenant_condition,
                )
            )
            .values(**{self._fk_column: to_model_id})
        )
        result = await self.session.execute(stmt)
        migrated_count = affected_row_count(result)
        self.logger.info(
            f"Migrated {migrated_count} {entity_type} from {from_model_id} to {to_model_id}"
        )
        return migrated_count

    async def _migrate_spaces(
        self, from_model_id: UUID, to_model_id: UUID, tenant_id: UUID
    ) -> int:
        from sqlalchemy.dialects.postgresql import insert

        from eneo.database.tables.spaces_table import Spaces

        link = self._spaces_link_table
        link_fk_col = self._fk_column
        link_fk = getattr(link, link_fk_col)

        spaces_with_source_stmt = (
            select(link.space_id)
            .select_from(link)
            .join(Spaces, link.space_id == Spaces.id)
            .where(and_(link_fk == from_model_id, Spaces.tenant_id == tenant_id))
        )
        result = await self.session.execute(spaces_with_source_stmt)
        space_ids = [row.space_id for row in result.fetchall()]
        if not space_ids:
            return 0

        for space_id in space_ids:
            insert_stmt = insert(link).values(
                **{"space_id": space_id, link_fk_col: to_model_id}
            )
            insert_stmt = insert_stmt.on_conflict_do_nothing()
            await self.session.execute(insert_stmt)

        delete_stmt = delete(link).where(
            and_(link_fk == from_model_id, link.space_id.in_(space_ids))
        )
        delete_result = await self.session.execute(delete_stmt)
        migrated_count = affected_row_count(delete_result)
        self.logger.info(
            f"Migrated {migrated_count} space associations from {from_model_id} to {to_model_id}"
        )
        return migrated_count
