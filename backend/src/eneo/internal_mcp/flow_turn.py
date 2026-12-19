"""Keep flow proposals and historical evidence scoped to one assistant turn."""

from typing import Any, Literal, cast
from uuid import UUID

EDIT_MODE_TOOLS = frozenset(
    {
        "update_flow_settings",
        "update_step",
        "update_steps",
        "contract_from_example",
        "add_step",
        "move_step",
        "remove_step",
        "publish_flow",
        "apply_flow_suggestions",
        "dismiss_flow_suggestion",
    }
)
"""The tools ``_call`` refuses outside edit mode. A turn in Fråga mode does not
offer them, so the model never calls what would be refused."""


def _is_read(tool: str) -> bool:
    return tool.startswith("read_") or tool == "check_run_json"


def _uuid(value: object) -> str | None:
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


class FlowTurn:
    """One per proxy and bound flow. The stateless tool server cannot remember
    which historical steps the model saw in earlier rounds of this turn.
    """

    def __init__(self) -> None:
        self._revisions: dict[str, int | None] = {}
        self._next_pages: dict[str, tuple[int, int]] = {}
        self._final_pages: dict[str, tuple[int, int, str]] = {}
        self._missing_step = False
        self._unidentified_read = False
        self._removed: set[str] = set()
        self._intent: Literal["open", "acting", "proposing", "sketch_requested"] = (
            "open"
        )

    def prefer_sketch(self) -> None:
        """Reserve a proposal before any parallel flow calls can start."""
        if self._intent == "open":
            self._intent = "proposing"

    def refusal(
        self, tool: str, arguments: dict[str, Any], *, reading_run: bool = False
    ) -> str | None:
        """Check round conflicts and earlier reads before approval and at dispatch."""
        if reading_run and tool in EDIT_MODE_TOOLS:
            return "Read the run before editing the draft in a separate round."
        if tool == "sketch_flow":
            if self._intent == "acting":
                return (
                    "An action was already attempted. Offer a sketch in a new message."
                )
            if self._intent == "sketch_requested":
                return "Only one proposal per message. Do not retry."
        elif self._intent in ("proposing", "sketch_requested") and not _is_read(tool):
            return "This message is for a sketch only. Wait for a new request to act."
        return self._draft_refusal(tool, arguments)

    def begin_call(self, tool: str, arguments: dict[str, Any]) -> str | None:
        refusal = self.refusal(tool, arguments)
        if refusal:
            return refusal
        if tool == "sketch_flow":
            self._intent = "sketch_requested"
        elif not _is_read(tool):
            self._intent = "acting"
        return None

    def begin_read(self, arguments: dict[str, Any] | None) -> None:
        if arguments is None or (run := _uuid(arguments.get("run_id"))) is None:
            # No later summary can prove it belongs to an unidentified request.
            self._unidentified_read = True
            return
        if arguments.get("section") == "all":
            self._revisions.setdefault(run, None)
        else:
            self._revisions[run] = None

    def record_result(
        self, tool: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> None:
        if result.get("is_error"):
            if tool == "sketch_flow":
                self._intent = "proposing"
            return
        raw = result.get("structured_content")
        if not isinstance(raw, dict):
            return
        facts = cast(dict[str, object], raw)
        revision = facts.get("draft_revision")
        if type(revision) is not int:
            return

        if tool == "remove_step":
            # A requested deletion is expected to disappear on the next read.
            step = _uuid(arguments.get("step_id"))
            if step and arguments.get("expected_revision") == revision - 1:
                self._removed.add(step)
            return
        if tool != "read_run" or arguments.get("section") == "all":
            return

        run = _uuid(arguments.get("run_id"))
        missing = facts.get("missing_step_ids")
        if run is None or facts.get("run_id") != run or not isinstance(missing, list):
            return
        if any(
            not isinstance(step_id, str) or step_id not in self._removed
            for step_id in cast(list[object], missing)
        ):
            self._missing_step = True
        # A moved step may be on a later page. The server validates the
        # continuation against the run and draft. Here we also require no gaps.
        offset = facts.get("offset")
        if type(offset) is not int or offset != arguments.get("offset", 0):
            return
        next_offset = facts.get("next_offset")
        final = next_offset is None and "next_offset" in facts
        if not final and (type(next_offset) is not int or next_offset <= offset):
            return
        continuation = arguments.get("continuation")
        # A restart supersedes the completed summary. Replaying a middle page
        # consumes neither the next expected offset nor the saved final page.
        if offset == 0:
            self._final_pages.pop(run, None)
        elif self._next_pages.get(run) != (revision, offset):
            if final and self._final_pages.get(run) == (revision, offset, continuation):
                self._revisions[run] = revision
            return
        if type(next_offset) is int:
            self._next_pages[run] = (revision, next_offset)
            return
        self._next_pages.pop(run, None)
        self._revisions[run] = revision
        if offset and isinstance(continuation, str) and continuation:
            self._final_pages[run] = (revision, offset, continuation)

    def _draft_refusal(self, tool: str, arguments: dict[str, Any]) -> str | None:
        if tool not in EDIT_MODE_TOOLS:
            return None
        if self._missing_step:
            return (
                "Draft edit refused. An original run step no longer exists. "
                "Do not retry this turn. Ask the person to name the current step. "
                "On their reply edit that step from read_flow without rereading the old run."
            )
        # Dismissing a suggestion uses its own fingerprint, not a draft revision.
        if tool == "dismiss_flow_suggestion":
            return None
        if self._unidentified_read:
            return (
                "Draft edit refused. A requested run could not be identified. "
                "Do not retry this turn. Ask the person which run or current step they mean."
            )
        if any(
            revision is None or revision != arguments.get("expected_revision")
            for revision in self._revisions.values()
        ):
            return (
                "Draft edit refused. Read all pages of each run summary from "
                "offset 0 at the current revision. If unavailable, ask the person to "
                "name the current step and edit from read_flow on their reply."
            )
        return None
