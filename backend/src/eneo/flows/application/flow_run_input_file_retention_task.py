"""Files uploaded to a flow's runs go once the flow's time for them has passed.

Every five minutes, an upload that its flow's time in hours has made due is
removed with every use of it, one upload per savepoint. The runs that received
it stay until their own time, and their steps record when the file went. A file
no run has used goes by the same time. A file a run still has to read, or one
under a hold, is not taken.
"""

import logging
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from eneo.data_retention.application.retention_runner import (
    RetentionBatch,
    RetentionStep,
    RetentionStepResult,
)
from eneo.data_retention.application.retention_units import (
    RetentionEffects,
    RetentionUnitCandidate,
    RetentionUnitDisposition,
    RetentionUnitUsage,
    gather_retention_units,
)
from eneo.data_retention.domain.retention import RetentionKeyset
from eneo.data_retention.infrastructure.gallring_lock import (
    GallringSubject,
    acquire_shared,
)
from eneo.flows.application.flow_run_history_retention_task import is_run_failure
from eneo.flows.infrastructure.flow_retention_repo import FlowRetentionRepository
from eneo.flows.infrastructure.flow_run_history_purge_repo import (
    FlowInputFileRemoval,
    FlowRunHistoryPurgeRepository,
    FlowRunRemovalOutcome,
)
from eneo.observability.error_log import log_error

logger = logging.getLogger(__name__)

FLOW_RUN_INPUT_FILES_TASK = "flows.run_input_files"

# Blocked reasons: each leaves a due file in place and keeps the pass from
# being clean until it is resolved.
UNIT_EXCEEDS_BUDGET = "unit_exceeds_budget"
INPUT_FILE_FAILED = "input_file_failed"
INPUT_FILE_LOCKED = "input_file_locked"
# An observation: a run, a hold or a new time arrived after the selection.
NOT_REMOVABLE = "not_removable"


class FlowRunInputFileRetentionTask:
    name = FLOW_RUN_INPUT_FILES_TASK
    count_keys = frozenset(
        {
            "input_files_deleted",
            "input_file_bindings_deleted",
            "steps_marked",
            "live_transcripts_deleted",
            "roots_deleted",
            "files_deleted",
            "file_dependencies_deleted",
            "input_primary_bytes",
        }
    )
    observation_keys = frozenset({NOT_REMOVABLE})
    blocked_keys = frozenset(
        {UNIT_EXCEEDS_BUDGET, INPUT_FILE_FAILED, INPUT_FILE_LOCKED}
    )
    # A file it cannot remove stays due: a restore is not complete with it.
    not_due_keys: frozenset[str] = frozenset()

    def __init__(
        self,
        session: AsyncSession,
        *,
        now: datetime,
        family_rows: int,
        chunk_rows: int,
        execution_rows: int,
        execution_files: int,
        gather_seconds: float,
    ) -> None:
        self.session = session
        self.now = now
        self.selection = FlowRetentionRepository(session)
        self.purge = FlowRunHistoryPurgeRepository(session)
        self.family_rows = family_rows
        self.chunk_rows = chunk_rows
        self.gather_seconds = gather_seconds
        self.max_batch = max(chunk_rows, family_rows + 1)
        self.execution_files = execution_files
        # A file's whole room: the most a fresh call of this step can give.
        self.unit_rows = min(self.max_batch, execution_rows)
        self.unit_files = execution_files

    def steps(self) -> Sequence[RetentionStep]:
        return (
            RetentionStep(
                "input_files",
                self._input_files,
                max_batch=self.max_batch,
                max_files=self.execution_files,
            ),
        )

    async def has_due(self) -> bool:
        return await self.selection.has_input_file_due_for_removal(now=self.now)

    async def _input_files(self, batch: RetentionBatch) -> RetentionStepResult:
        # Before any selection: a change of a time or a hold commits before
        # this read or after this transaction.
        await acquire_shared(self.session, GallringSubject.FLOW_HISTORY)
        out = RetentionEffects()

        async def next_candidate(
            cursor: RetentionKeyset | None,
        ) -> RetentionUnitCandidate | None:
            found = await self.selection.next_input_file_due_for_removal(
                now=self.now,
                after=(cursor.at, cursor.id) if cursor is not None else None,
            )
            if found is None:
                return None
            at, file_id = found

            async def handle(rows: int, files: int) -> RetentionUnitUsage:
                return await self._remove(file_id, rows=rows, files=files, out=out)

            return RetentionKeyset(at=at, id=file_id), handle

        return await gather_retention_units(
            next_candidate,
            out,
            max_rows=batch.rows,
            max_files=batch.files,
            cursor=batch.cursor,
            chunk_rows=self.chunk_rows,
            gather_seconds=self.gather_seconds,
            deadline=batch.deadline,
        )

    async def _remove(
        self, file_id: UUID, *, rows: int, files: int, out: RetentionEffects
    ) -> RetentionUnitUsage:
        removal = await self.purge.purge_due_input_file(
            file_id,
            now=self.now,
            max_rows=rows,
            max_files=files,
            max_family_rows=self.family_rows,
        )
        usage = RetentionUnitUsage(rows=removal.rows, files=removal.files)
        match removal.outcome:
            case FlowRunRemovalOutcome.REMOVED:
                self._removed(removal, out)
            case FlowRunRemovalOutcome.NOT_PURGEABLE:
                out.add(None, NOT_REMOVABLE)
            case FlowRunRemovalOutcome.LOCKED:
                out.blocked[INPUT_FILE_LOCKED] += 1
            case FlowRunRemovalOutcome.SHORT if (
                rows < self.unit_rows or files < self.unit_files
            ):
                # Short of a file's whole room: retried in a fresh chunk.
                return RetentionUnitUsage(
                    rows=removal.rows,
                    files=removal.files,
                    disposition=RetentionUnitDisposition.DOES_NOT_FIT,
                )
            case FlowRunRemovalOutcome.SHORT | FlowRunRemovalOutcome.TOO_LARGE:
                out.blocked[UNIT_EXCEEDS_BUDGET] += 1
                # The id only: a file that stays until the limits are raised.
                logger.warning(
                    "Uploaded file %s has more uses than one removal can take; "
                    "it stays.",
                    file_id,
                )
            case FlowRunRemovalOutcome.REFUSED:
                self._failed(file_id, None, out)
            case FlowRunRemovalOutcome.FAILED:
                error = removal.error
                if error is not None and not is_run_failure(error):
                    # The id only: the runner reports how the pass ended.
                    logger.warning(
                        "Uploaded file %s could not be removed; the pass ends here.",
                        file_id,
                    )
                    raise error
                self._failed(file_id, error, out)
        return usage

    @staticmethod
    def _removed(removal: FlowInputFileRemoval, out: RetentionEffects) -> None:
        tenant = removal.tenant_id
        out.add(tenant, "input_files_deleted")
        out.add(tenant, "input_file_bindings_deleted", removal.bindings_deleted)
        out.add(tenant, "steps_marked", removal.steps_marked)
        out.add(tenant, "live_transcripts_deleted", removal.live_transcripts_deleted)
        out.add(tenant, "roots_deleted", removal.roots_deleted)
        out.add(tenant, "files_deleted", removal.files_deleted)
        out.add(tenant, "file_dependencies_deleted", removal.file_dependencies_deleted)
        out.add(tenant, "input_primary_bytes", removal.input_primary_bytes)

    @staticmethod
    def _failed(
        file_id: UUID, error: BaseException | None, out: RetentionEffects
    ) -> None:
        out.blocked[INPUT_FILE_FAILED] += 1
        if error is None:
            logger.error(
                "Uploaded file %s was kept: the file owner refused it.", file_id
            )
            return
        log_error(
            logger,
            logging.ERROR,
            "Uploaded file %s could not be removed",
            file_id,
            error=error,
        )
