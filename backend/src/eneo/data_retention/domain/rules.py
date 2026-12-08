"""What an organisation can choose to remove, and what removes it.

Every rule has one disposition: a registered task that removes the roots the
rule selects, by the period chosen on the rule's levels, or an exemption that
says why no task removes them. The registration check compares this
vocabulary with the registered tasks.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from eneo.policy_levels import LevelSetting, PolicyLevel, Resolved, resolve


class RetentionRule(StrEnum):
    CONVERSATION_HISTORY = "conversation_history"
    WIDGET_CONVERSATIONS = "widget_conversations"
    FLOW_RUN_HISTORY = "flow_run_history"
    FLOW_RUN_INPUT_FILES = "flow_run_input_files"


@dataclass(frozen=True, slots=True)
class RuleTask:
    """Removed by the registered task `task`, by the period chosen on `levels`
    (outermost first); a bounding level caps every level inside it."""

    task: str
    levels: tuple[PolicyLevel, ...]
    bounding: frozenset[PolicyLevel] = frozenset()


@dataclass(frozen=True, slots=True)
class RuleExemption:
    """Declared, and removed by no registered task, for this reason. An
    exemption that something else removes by a chosen period declares the
    levels and caps of that period, like a task."""

    reason: str
    levels: tuple[PolicyLevel, ...] = ()
    bounding: frozenset[PolicyLevel] = frozenset()


RETENTION_RULES: Mapping[str, RuleTask | RuleExemption] = MappingProxyType(
    {
        # Questions with an owner Assistant, and App runs, by their creation.
        RetentionRule.CONVERSATION_HISTORY: RuleTask(
            task="conversations.history",
            levels=(
                PolicyLevel.ORGANIZATION,
                PolicyLevel.SPACE,
                PolicyLevel.ASSISTANT_OR_APP,
            ),
        ),
        RetentionRule.WIDGET_CONVERSATIONS: RuleExemption(
            "Each widget's own nightly job removes its conversations, held to "
            "the organisation's widget policy."
        ),
        # Terminal Flow runs, by their end (or their creation). The space's
        # time is the cap; a flow may choose a shorter one. The organisation
        # is no level here: an empty space gives its flows no time, even when
        # the organisation keeps a conversation time, so no conversation
        # setting makes a run removable without a space administrator's
        # choice. A personal space has no writer for its time, so its flows in
        # practice have only the flow level; a value stored outside the API
        # caps them, as it caps conversations. The task removes only runs that
        # started while their shared space had a time, and only while it has
        # one; an administrator's explicit purge selects by the period alone.
        RetentionRule.FLOW_RUN_HISTORY: RuleTask(
            task="flows.run_history",
            levels=(PolicyLevel.SPACE, PolicyLevel.FLOW),
            bounding=frozenset({PolicyLevel.SPACE, PolicyLevel.FLOW}),
        ),
        # Files uploaded to a flow's runs, by their upload. Only the flow
        # chooses, in hours, and the choice reaches the files it already has.
        # The runs stay until their own time; a file never used by a run goes
        # by the same time.
        RetentionRule.FLOW_RUN_INPUT_FILES: RuleTask(
            task="flows.run_input_files",
            levels=(PolicyLevel.FLOW,),
        ),
    }
)


def rule_task(rule: RetentionRule) -> RuleTask:
    disposition = RETENTION_RULES[rule]
    if not isinstance(disposition, RuleTask):
        raise ValueError(f"No registered task removes {rule.value}.")
    return disposition


def rule_chain(rule: RetentionRule) -> RuleTask | RuleExemption:
    """The rule's levels and caps, whether a task or an explicit action removes
    by them. Refuses a rule that declares no period."""
    disposition = RETENTION_RULES[rule]
    if not disposition.levels:
        raise ValueError(f"No period is chosen for {rule.value}.")
    return disposition


class RetentionExceedsSpaceError(Exception):
    """A period longer than the cap where it is written.

    The cap is in days. `cap_origin` is the level that chose it, also when an
    inner level inherits it: a space without its own period passes on its
    organisation's, so the origin is the organisation (`Resolved.bound_origin`).
    """

    code = "retention_exceeds_space"
    CAP_ORIGINS = frozenset(
        {PolicyLevel.ORGANIZATION, PolicyLevel.SPACE, PolicyLevel.FLOW}
    )

    def __init__(self, *, cap_days: int, cap_origin: PolicyLevel) -> None:
        if cap_origin not in self.CAP_ORIGINS:
            raise ValueError(f"No retention cap comes from {cap_origin.value}.")
        super().__init__(
            "The retention period is longer than the limit that applies here."
        )
        self.context: dict[str, object] = {
            "cap_days": cap_days,
            "cap_origin": cap_origin.value,
        }


class RetentionTimeChangedError(Exception):
    """A change of a retention time made against a time no longer stored.

    The caller sent the time it saw beside the new one, and another change has
    replaced it since, so nothing is written. The context carries the time
    stored now in days, or None when none is set, so the caller can decide
    again against it.
    """

    code = "retention_time_changed"

    def __init__(self, *, current_days: int | None) -> None:
        super().__init__(
            "The retention time was changed by someone else. Check it and save again."
        )
        self.context: dict[str, object] = {"current_days": current_days}


def fewer_days(candidate: int, current: int) -> bool:
    return candidate < current


def resolve_period(
    rule: RetentionRule, chosen: Mapping[PolicyLevel, int | None]
) -> Resolved[int]:
    """The period in days that applies, and the level that chose it."""
    chain = rule_chain(rule)
    return resolve(
        [LevelSetting(level, chosen.get(level)) for level in chain.levels],
        stricter=fewer_days,
        bounding=chain.bounding,
    )
