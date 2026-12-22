"""When retention may be called complete: the readback after a restore.

The readback runs every registered task, round after round, with the workers
stopped. It is complete when every step of every required task has finished a
pass that began, in this readback, after the newest removal anywhere. A
removal can make other work due (a removed question can leave its session
empty), and a pass that resumed a cursor from before the readback never read
the rows before it, so neither counts.

Anything that leaves due work in place fails it at once: a task without a
report (it raised), a claim another execution holds, an execution that did not
end as succeeded or partial, an error, or blocked work. A blocked reason the
task declares as not due (any longer, or yet) does not.

Every round runs against the time the readback started, with traffic and
workers stopped. Each task spends its own budget. In a round without removals,
each task with open steps must advance a cursor or finish a still-needed pass.
Finishing a previously covered pass again can starve the steps that follow it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from eneo.data_retention.application.retention_runner import RetentionRunReport
from eneo.data_retention.domain.retention import RetentionJobOutcome

_ENDED = frozenset({RetentionJobOutcome.SUCCEEDED, RetentionJobOutcome.PARTIAL})


class RetentionReadbackFailed(Exception):
    def __init__(self, reasons: Sequence[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = tuple(reasons)


@dataclass(slots=True)
class _StepPasses:
    # The run in which the current pass began; None for one resumed from
    # before the readback.
    begun: int | None = None
    # The run in which the newest finished pass began.
    finished_from: int | None = None


class RetentionReadback:
    def __init__(self, required: Iterable[str]) -> None:
        self._required = tuple(required)
        self._passes: dict[tuple[str, str], _StepPasses] = {}
        self._runs = 0
        self._last_removal = 0

    def add_round(self, reports: Sequence[RetentionRunReport]) -> bool:
        """Take reports in serial execution order, so later runs see earlier removals."""
        reasons = self._failures(reports)
        if reasons:
            raise RetentionReadbackFailed(reasons)
        last_removal = self._last_removal
        progressed: set[str] = set()
        for report in reports:
            self._runs += 1
            if any(report.disposed.values()):
                self._last_removal = self._runs
            for step, done in report.steps.items():
                if done is None:
                    continue
                key = (report.task, step)
                if (done.finished and not self._covered(key)) or (
                    not done.finished and done.ended_at != done.started_at
                ):
                    progressed.add(report.task)

                passes = self._passes.setdefault(key, _StepPasses())
                if done.started_at is None:
                    passes.begun = self._runs
                if done.finished:
                    passes.finished_from, passes.begun = passes.begun, None

        # A removal can invalidate passes in any task, even one that ran earlier.
        if self._last_removal != last_removal:
            return False
        open_steps = [
            (report.task, step)
            for report in reports
            if report.task in self._required
            for step in report.steps
            if not self._covered((report.task, step))
        ]
        stalled = [
            f"{task}.{step}: no progress"
            for task, step in open_steps
            if task not in progressed
        ]
        if stalled:
            raise RetentionReadbackFailed(stalled)
        return not open_steps

    def _covered(self, key: tuple[str, str]) -> bool:
        passes = self._passes.get(key)
        return (
            passes is not None
            and passes.finished_from is not None
            and passes.finished_from > self._last_removal
        )

    def _failures(self, reports: Sequence[RetentionRunReport]) -> list[str]:
        by_task = {report.task: report for report in reports}
        reasons: list[str] = []
        for name in self._required:
            report = by_task.get(name)
            if report is None:
                reasons.append(f"{name}: no report; the task raised, see the log")
                continue
            if report.outcome is None:
                reasons.append(f"{name}: held by another execution; stop the workers")
                continue
            if report.outcome not in _ENDED or report.error_code is not None:
                ending = report.outcome.value
                if report.error_code is not None:
                    ending += f" ({report.error_code.value})"
                reasons.append(f"{name}: {ending}")
            blocked = sorted(
                f"{key} {count}"
                for key, count in report.blocked.items()
                if count and key.rpartition(".")[2] not in report.not_due
            )
            if blocked:
                reasons.append(f"{name}: blocked {', '.join(blocked)}")
        return reasons
