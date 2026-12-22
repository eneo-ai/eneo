# pyright: basic
"""Thin session-bound tools over the adopted flow core's authorized operations."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal, cast
from uuid import UUID

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    WithJsonSchema,
    with_config,
)
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated, NotRequired, Required, TypedDict

from eneo.flows.domain.step_kinds import (
    STEP_KIND_DESCRIPTIONS,
    FlowStepKind,
    StepKindValues,
    step_kind_takes,
    step_kind_value_names,
)
from eneo.internal_mcp.constants import FLOWS_SERVER_NAME
from eneo.internal_mcp.flow_turn import EDIT_MODE_TOOLS
from eneo.internal_mcp.foundation import (
    build_ephemeral_server,
    default_page_cap,
    internal_tool_context,
)
from eneo.main.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
    UnauthorizedException,
)

if TYPE_CHECKING:
    from eneo.assistants.api.assistant_models import AssistantPublic
    from eneo.flows.api.flow_models import FlowPublic, FlowStepPublic
    from eneo.flows.application.flow_authoring_chat import AuthoringChatBinding
    from eneo.flows.domain.flow import Flow
    from eneo.flows.domain.flow_suggestion_model import FlowSuggestion
    from eneo.flows.infrastructure.flow_repo import StoredAssistantPrompt

logger = logging.getLogger(__name__)

mcp = FastMCP(
    name="Eneo Flows",
    stateless_http=True,
    instructions="Configure the flow bound to this chat.",
)

# The MCP annotations of the tools. Reading tools change nothing. Draft edits
# change only the draft, gated by edit mode. A tool that acts beyond the
# draft (starts, retries or cancels a run, decides a review, publishes)
# declares destructiveHint, and the chat asks the person before each call.
_READS = ToolAnnotations(readOnlyHint=True)
_EDITS_DRAFT = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
_ACTS = ToolAnnotations(readOnlyHint=False, destructiveHint=True)


def _tool(annotations: ToolAnnotations, *, appendix: str = "", closed: bool = False):
    """Register a flow tool. Its description is its docstring without the
    source's indentation, then ``appendix``: the model reads every
    description in every round.

    The tool server checks the arguments before the tool runs, and its
    refusal would repeat each value it rejects; a credential sent in a wrongly
    shaped argument would be written back into the conversation. The check
    here names the argument and leaves its value out, as the tools' own
    refusals do. ``closed`` refuses an argument the tool does not have instead
    of dropping it."""

    def register(fn):
        registered = mcp.tool(
            annotations=annotations,
            description=inspect.cleandoc(fn.__doc__ or "") + appendix,
        )(fn)
        # The SDK hands out no registered tool but through its manager.
        tool = mcp._tool_manager.get_tool(fn.__name__)
        assert tool is not None
        checked = tool.fn_metadata.arg_model
        config = ConfigDict(checked.model_config)
        config["hide_input_in_errors"] = True
        if closed:
            config["extra"] = "forbid"
            tool.parameters["additionalProperties"] = False
        tool.fn_metadata = tool.fn_metadata.model_copy(
            update={
                "arg_model": type(
                    checked.__name__, (checked,), {"model_config": config}
                )
            }
        )
        return registered

    return register


# The two reads update_step shows the model; the tests hold them to the step
# rules (save and publish), so the chat never learns a shape the flow refuses.
INPUT_BINDINGS_EXAMPLES: dict[str, dict[str, Any]] = {
    "fields": {
        "source_refs": [
            {
                "step_ref": "step_1",
                "output": "structured",
                "field_path": "beslut",
                "label": "Beslut",
            },
            {
                "step_ref": "step_1",
                "output": "structured",
                "field_path": "datum",
                "label": "Datum",
            },
        ]
    },
    "text": {"source_refs": [{"step_ref": "step_1", "output": "text"}]},
}
# A json step whose input is exactly two fields of step 1's json result, with
# the input_contract the step rules derive for them.
JSON_READ_EXAMPLE: dict[str, Any] = {
    "input_type": "json",
    "input_bindings": INPUT_BINDINGS_EXAMPLES["fields"],
    "input_contract": {
        "type": "object",
        "properties": {"beslut": {"type": "string"}, "datum": {"type": "string"}},
        "additionalProperties": False,
        "required": ["beslut", "datum"],
    },
}


def _closed_schema(shape: Any) -> dict[str, Any]:
    """The JSON schema of ``shape`` with its definitions inlined, for an
    argument the tool validates itself: the model reads the closed shape in
    the tool's schema, and a refusal names a wrong key without repeating the
    value sent with it, as the arguments' own validation would."""
    schema = TypeAdapter(shape).json_schema()
    definitions = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(definitions[node["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(value) for key, value in node.items()}
        if isinstance(node, list):
            return [inline(value) for value in node]
        return node

    return inline(schema)


def _example(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# What a step reads, said once, where a change to a step is described
# (input_binding_contract_rules owns the keys; step_definition_parser the
# input_contract rule).
_INPUT_BINDINGS_SHAPE = (
    "\ninput_bindings sets what the step reads; its input_source is then not"
    " read. It takes question (the input as text with {{ }} references)"
    " and/or source_refs, reads appended after question. For exact layout,"
    " use question alone. A source_ref has step_ref"
    ' ("step_N"), output ("text": the step\'s whole text; "structured":'
    " its json result, with field_path naming one field of its"
    ' output_contract, dotted for a nested field: "sak.diarienummer"),'
    " label (written before the value) and, in a compose_text step,"
    ' item_template ("{titel}: {text}" for each item of a list field).'
    " Text bindings render null as blank. If the step needs the entire previous"
    " JSON, omit input_bindings in add_step. To select two fields from a larger result: "
    + _example(INPUT_BINDINGS_EXAMPLES["fields"])
    + ". A step that reads the whole text of step 1: "
    + _example(INPUT_BINDINGS_EXAMPLES["text"])
    + ". With input_type json and only structured refs (each with field_path;"
    " no question and no item_template), the step's input is exactly those"
    " fields and needs an input_contract equal to them: "
    + _example(JSON_READ_EXAMPLE)
    + ". With other input_bindings send no input_contract; a json step without"
    " input_bindings may keep its own."
)


# How the audit entries of a change made through the chat name their origin.
AUTHORING_CHAT_ORIGIN = "authoring_chat"
_CHAT_AUDIT = {"origin": AUTHORING_CHAT_ORIGIN}

_STALE_REVISION_MESSAGE = (
    "The draft changed since you read it. Read the flow again with read_flow "
    "and reapply only your own change on top of what is there."
)


def _page_size() -> int:
    """The characters of a value one page carries."""
    return max(1, min(4000, default_page_cap() // 4))


def _serialized(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _page_json(page: dict[str, Any]) -> str:
    """Measure and send the same compact envelope, without coercing metadata."""
    return json.dumps(page, ensure_ascii=False, separators=(",", ":"))


def _page(
    flow_id: UUID, revision: int | None, serialized: str, offset: int, end: int
) -> dict[str, Any]:
    return {
        "flow_id": str(flow_id),
        "draft_revision": revision,
        "offset": offset,
        "total_chars": len(serialized),
        "next_offset": end if end < len(serialized) else None,
        "content": serialized[offset:end],
    }


def page_result(
    value: Any,
    *,
    flow_id: UUID,
    offset: int = 0,
    revision: int | None = None,
    bind_pages: bool = False,
    continuation: str | None = None,
    page_metadata: dict[str, Any] | None = None,
) -> CallToolResult:
    if offset < 0:
        raise BadRequestException("offset must be non-negative.")
    serialized = _serialized(value)
    if offset > len(serialized):
        raise BadRequestException(
            "offset is beyond this value; read again from offset 0 after a change."
        )
    end = min(len(serialized), offset + _page_size())
    page = _page(flow_id, revision, serialized, offset, end)
    cap = default_page_cap()
    text = _page_json(page)
    # Definition pages may be joined across fresh reads. A version
    # alone misses changes in derived values (e.g. the available templates).
    if bind_pages and (offset or end < len(serialized) or len(text) > cap):
        fingerprint = hashlib.sha256(
            f"{flow_id}:{revision}:{serialized}".encode()
        ).hexdigest()[:16]
        if offset and continuation != fingerprint:
            raise BadRequestException(
                "Missing or stale continuation. Discard earlier pages and restart the read at offset 0."
            )
        page["continuation"] = fingerprint
        text = _page_json(page)
    while len(text) > cap and end > offset:
        end = offset + (end - offset) // 2
        page.update(content=serialized[offset:end], next_offset=end)
        text = _page_json(page)
    if bind_pages and (len(text) > cap or page["next_offset"] == offset):
        raise BadRequestException(
            "The tool output limit is too small to return a page."
        )
    identity: dict[str, Any] = {"flow_id": str(flow_id), "draft_revision": revision}
    if page_metadata is not None:
        identity.update(page_metadata, offset=offset, next_offset=page["next_offset"])
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=identity,
    )


@dataclass(frozen=True)
class _DraftReceipt:
    """A draft change must be confirmed in one response. Only reads can page."""

    expected_revision: int
    revision: int
    value: dict[str, Any]
    reported: dict[UUID, set[str]] = field(default_factory=dict)
    order_change: tuple[int | None, int | None] | None = None
    comparison_incomplete: bool = False
    cards: list[dict[str, Any]] = field(default_factory=list)


async def _call(
    ctx: Context,
    operation: Callable[..., Awaitable[CallToolResult | _SavedEdits | _DraftReceipt]],
    *,
    editing: bool = False,
    changes_draft: bool = False,
    stale_message: str = _STALE_REVISION_MESSAGE,
) -> CallToolResult:
    """Run ``operation`` for the chat's flow in one authoring transaction.
    ``editing`` requires edit mode; ``changes_draft`` (which implies it)
    also reports new suggestions and what stands between the draft and
    publishing, with the receipt checked before commit.
    """
    from eneo.flows.application.flow_authoring_chat import (
        load_authoring_chat,
        require_authoring_edit,
        scoped_request,
    )
    from eneo.flows.application.flow_authoring_operations import (
        authoring_transaction,
    )
    from eneo.flows.flow_api_error_code import FlowApiErrorCode

    try:
        # Refusals are caught outside the transaction so failed writes roll
        # back; the change's audit entries are logged once it has committed.
        async with internal_tool_context(ctx, transactional=False) as scope:
            if scope.session_id is None:
                raise NotFoundException("Flow authoring chat not found.")
            try:
                async with authoring_transaction(scope.container):
                    chat = await load_authoring_chat(
                        scope.container,
                        session_id=scope.session_id,
                        assistant_id=scope.assistant_id,
                        lock=editing or changes_draft,
                    )
                    if editing or changes_draft:
                        await require_authoring_edit(scope.container, chat)
                    request = scoped_request(chat.space_id)
                    before = (
                        await _draft_review(scope.container, chat.flow_id)
                        if changes_draft
                        else None
                    )
                    outcome = await operation(scope.container, chat, request)
                    if isinstance(outcome, CallToolResult):
                        if changes_draft and not outcome.isError:
                            raise TypeError("Draft changes must return a receipt.")
                        return outcome
                    after = (
                        await _draft_review(scope.container, chat.flow_id)
                        if before
                        else None
                    )
                    if (
                        before is None
                        or after is None
                        or before.flow.draft_revision != outcome.expected_revision
                        or after.flow.draft_revision != outcome.revision
                    ):
                        before = after = None
                    receipt = (
                        _edit_receipt(outcome, before, after)
                        if isinstance(outcome, _SavedEdits)
                        else outcome
                    )
                    blockers = await _publish_blockers(scope.container, chat.flow_id)
                    return _draft_result(chat.flow_id, receipt, before, after, blockers)
            except BadRequestException as exc:
                if exc.code != FlowApiErrorCode.STALE_REVISION:
                    raise
                # The editor's refusal tells a person to reload the page; the
                # model gets the revision to read the draft again at.
                return _refusal(
                    stale_message,
                    code=FlowApiErrorCode.STALE_REVISION.value,
                    current_revision=await _current_revision(scope),
                )
    except (
        BadRequestException,
        ConflictException,
        NotFoundException,
        UnauthorizedException,
        ValidationError,
    ) as exc:
        return _error_result(exc)


def _refusal(
    message: str, *, code: str | None, errors: Any = None, **fields: Any
) -> CallToolResult:
    """A refusal the model reads: its message, its code, the fields the core's
    models reject (``errors``) and any further ``fields``."""
    return CallToolResult(
        isError=True,
        content=[
            TextContent(
                type="text",
                text=json.dumps(
                    {"message": message, "code": code, "errors": errors, **fields},
                    default=str,
                ),
            )
        ],
    )


class _Refused(BadRequestException):
    """A tool's own refusal that tells the model more than its message:
    ``fields`` stand beside the message and the code, as ``_refusal`` takes
    them. Raised, so the call's transaction rolls back like any refusal."""

    def __init__(self, message: str, *, code: str, **fields: Any):
        super().__init__(message, code=code)
        self.fields = fields


# The most rejected fields, or templates of the flow, a refusal lists.
MAX_LISTED = 10


def _error_result(
    exc: BadRequestException
    | ConflictException
    | NotFoundException
    | UnauthorizedException
    | ValidationError,
) -> CallToolResult:
    """The refusal of a tool call that raised ``exc``. A refused read
    (``input_bindings``) also names the keys the step rules take, as
    ``invalid_message`` names a step's fields."""
    from eneo.flows.input_binding_contract_rules import (
        FLOW_INPUT_BINDING_UNSUPPORTED_KEY,
        SOURCE_REF_KEYS,
        SUPPORTED_INPUT_BINDING_KEYS,
    )

    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False, include_context=False)
        return _refusal(invalid_message(errors), code=None, errors=errors)
    if isinstance(exc, _Refused):
        return _refusal(str(exc), code=exc.code, **exc.fields)
    code = getattr(exc, "code", None)
    message = str(exc)
    # The code also covers reads the rules cannot resolve; only a refusal
    # that names an unsupported key is about the shape.
    if code == FLOW_INPUT_BINDING_UNSUPPORTED_KEY and (
        "unsupported key" in message.lower()
        or "unsupported input_bindings key" in message.lower()
    ):
        message += (
            " input_bindings takes "
            + " and ".join(sorted(SUPPORTED_INPUT_BINDING_KEYS))
            + "; a source_ref takes "
            + ", ".join(sorted(SOURCE_REF_KEYS))
            + ", as update_step describes them. Correct the read and make the"
            " call again."
        )
    return _refusal(message, code=code)


async def _current_revision(scope: Any) -> int | None:
    """The draft revision of the chat's flow now, read in a transaction of
    its own after a refused change has rolled back; None when it cannot be
    read, which is logged by its kind only."""
    from eneo.flows.application.flow_authoring_chat import (
        load_authoring_chat,
        scoped_request,
    )
    from eneo.flows.application.flow_authoring_operations import get_flow

    try:
        async with cast(AsyncSession, scope.container.session()).begin():
            chat = await load_authoring_chat(
                scope.container,
                session_id=scope.session_id,
                assistant_id=scope.assistant_id,
            )
            flow = await get_flow(
                chat.flow_id, scoped_request(chat.space_id), scope.container
            )
            return flow.draft_revision
    except Exception as exc:  # noqa: BLE001 - the refusal is reported either way
        logger.warning(
            "The draft revision could not be read after a stale change",
            extra={"error_type": type(exc).__name__},
        )
        return None


# What a step's own fields are not: the core gives a step its identity and place.
_STEP_IDENTITY_FIELDS = frozenset({"id", "assistant_id", "step_order"})


def _step_fields() -> list[str]:
    """The fields a step's configuration takes, as the core's model has them."""
    from eneo.flows.api.flow_models import FlowEditorStepPatch

    return [
        name
        for name in FlowEditorStepPatch.model_fields
        if name not in _STEP_IDENTITY_FIELDS
    ]


def invalid_message(errors: Any) -> str:
    """The refusal of a configuration the core's models reject. A field the
    core does not have is named, with the fields a step takes when it stood
    in a step and the shape of an assistant when it stood in one, so the
    model corrects the call and makes it again."""
    message = "The submitted configuration is invalid."
    unknown = [
        tuple(error.get("loc", ()))
        for error in errors
        if error.get("type") == "extra_forbidden"
    ]
    if not unknown:
        return message
    names = ", ".join(dict.fromkeys(str(loc[-1]) for loc in unknown if loc))
    message += (
        f" It names {names}, which is not a field here: leave it out and make"
        " the call again."
    )
    if any({"configuration", "changes"} & set(loc) for loc in unknown):
        message += (
            " A step is described by these fields and no other: "
            + ", ".join(_step_fields())
            + "."
        )
    if any({"assistant", "assistants"} & set(loc) for loc in unknown):
        message += (
            " An assistant takes only its own fields: its instruction is"
            ' {"prompt": {"text": "..."}}.'
        )
    return message


@dataclass(frozen=True)
class _DraftReview:
    flow: Flow
    prompts: dict[UUID, StoredAssistantPrompt]
    suggestions: tuple[FlowSuggestion, ...]


async def _draft_review(container, flow_id: UUID) -> _DraftReview | None:
    """The draft's static suggestions and its steps, read in a savepoint of
    the change's transaction, without those the flow's editors dismissed;
    None when they cannot be computed. A failure is logged by its kind only
    and never fails the change."""
    from eneo.flows.application.flow_suggestion_dismissals import (
        shown_flow_suggestions,
    )
    from eneo.flows.application.flow_suggestion_service import flow_suggestions

    try:
        async with cast(AsyncSession, container.session()).begin_nested():
            flow = await container.flow_service().get_flow(flow_id)
            prompts = await container.flow_service().get_flow_assistant_prompts(flow)
            suggestions = flow_suggestions(flow, prompts=prompts)
            return _DraftReview(
                flow,
                prompts,
                await shown_flow_suggestions(container, flow, suggestions),
            )
    except Exception as exc:  # noqa: BLE001 - the change must not depend on it
        logger.warning(
            "Flow suggestions could not be computed around a chat change",
            extra={"flow_id": str(flow_id), "error_type": type(exc).__name__},
        )
        return None


def _add_introduced(
    page: dict[str, Any], before: _DraftReview | None, after: _DraftReview | None
) -> None:
    """Report new suggestions only when both sides could be read."""
    from eneo.flows.application.flow_suggestion_service import (
        MAX_REPORTED_INTRODUCED,
        introduced_suggestions,
        suggestion_summary,
    )

    if before is None or after is None:
        return
    steps, suggestions = after.flow.steps, after.suggestions
    introduced = [
        suggestion_summary(suggestion, steps)
        for suggestion in introduced_suggestions(before.suggestions, suggestions)
    ]
    page["introduced_suggestions"] = introduced[:MAX_REPORTED_INTRODUCED]
    page["suggestion_count"] = len(suggestions)


# The most publish blockers one change result lists; the count says how many
# there are.
MAX_REPORTED_PUBLISH_BLOCKERS = 10
_CUT_BLOCKERS_NOTE = (
    'Only the first publish blockers are listed; read_flow section "blockers" '
    "lists them all."
)
_UNREAD_BLOCKERS_NOTE = (
    "The change is saved, but its publish blockers could not be read now; "
    'read_flow section "blockers" reads them again.'
)


async def _publish_blockers(container, flow_id: UUID) -> list[dict[str, Any]] | None:
    """What publish would refuse the draft for now (``FlowService
    .publish_blockers``), each in short with its step by order and name, read
    in a savepoint of the caller's transaction, the same refusal met twice
    listed once; None when it cannot be computed. A failure is logged by its
    kind only and never fails the change."""
    try:
        async with cast(AsyncSession, container.session()).begin_nested():
            service = container.flow_service()
            flow = await service.get_flow(flow_id)
            refusals = await service.publish_blockers(flow)
    except Exception as exc:  # noqa: BLE001 - the change must not depend on it
        logger.warning(
            "Publish blockers could not be computed after a chat change",
            extra={"flow_id": str(flow_id), "error_type": type(exc).__name__},
        )
        return None
    names = {step.step_order: step.user_description for step in flow.steps}
    blockers: list[dict[str, Any]] = []
    for refusal in refusals:
        context = refusal.context or {}
        blocker: dict[str, Any] = {
            "code": context.get("issue_code") or refusal.code,
            "message": str(refusal),
        }
        order = getattr(refusal, "step_order", None) or context.get("step_order")
        if isinstance(order, int):
            blocker["step"] = {"step_order": order, "name": names.get(order)}
        if blocker not in blockers:
            blockers.append(blocker)
    return blockers


def _draft_result(
    flow_id: UUID,
    receipt: _DraftReceipt,
    before: _DraftReview | None,
    after: _DraftReview | None,
    blockers: list[dict[str, Any]] | None,
) -> CallToolResult:
    """Build the complete receipt once, with separate budgets for text and card."""
    from eneo.flows.application.flow_authoring_reads import (
        MAX_CHANGED_FIELDS,
        saved_change_fields,
    )

    preview: dict[str, Any] = {}
    if receipt.comparison_incomplete or not before or not after:
        preview["changes_complete"] = False
    if before and after:
        additional = saved_change_fields(
            before.flow,
            after.flow,
            before.prompts,
            after.prompts,
            sorted(_step_fields()),
            receipt.reported,
            order_reported=receipt.order_change is not None,
        )
        if additional:
            preview["also_changed"] = additional[:MAX_CHANGED_FIELDS]
            if len(additional) > MAX_CHANGED_FIELDS:
                preview["changes_complete"] = False

    # A shorter model receipt must not hide an available card preview.
    serialized = _serialized(receipt.value | preview)
    if "also_changed" in preview and len(serialized) > _page_size():
        serialized = _serialized(receipt.value | {"changes_complete": False})
    if receipt.order_change is not None:
        previous, current = receipt.order_change
        if previous != current:
            preview["order_change"] = {"before": previous, "after": current}
    if receipt.cards:
        preview["changes"] = receipt.cards
    if len(serialized) > _page_size():
        raise BadRequestException(_RECEIPT_TOO_LARGE)
    page = _page(flow_id, receipt.revision, serialized, 0, len(serialized))
    _add_introduced(page, before, after)
    if blockers is None:
        page["publish_blockers"] = page["publish_blocker_count"] = None
        page["publish_blockers_complete"] = False
        page["publish_blockers_note"] = _UNREAD_BLOCKERS_NOTE
    else:
        page["publish_blockers"] = blockers[:MAX_REPORTED_PUBLISH_BLOCKERS]
        page["publish_blocker_count"] = len(blockers)
    return CallToolResult(
        content=[TextContent(type="text", text=_within_page_cap(page))],
        structuredContent={
            "flow_id": str(flow_id),
            "draft_revision": receipt.revision,
            **preview,
        },
    )


_RECEIPT_TOO_LARGE = (
    "The tool output limit is too small to confirm this save. "
    "The change was rolled back. Try a smaller edit."
)


def _within_page_cap(page: dict[str, Any]) -> str:
    """The one owner of a change result's page budget, run once both the
    introduced suggestions and the publish blockers are on the page. Optional
    content gives way, last item first, until the serialised page fits: the
    introduced suggestions, then the listed blockers, then the blockers note.
    suggestion_count, publish_blocker_count and publish_blockers_complete
    always stay, and the flag and note always describe the list as cut.

    The introduced suggestions are a hint and carry no completeness flag of
    their own: suggestion_count says how many the draft has, and
    read_flow_suggestions returns them all. The mandatory content and the
    counters must fit before the transaction can commit."""
    cap = default_page_cap()

    def describe_blockers() -> None:
        listed = page.get("publish_blockers")
        if listed is None:
            return  # unread: the flag and its note are set where it was read
        complete = len(listed) == page["publish_blocker_count"]
        page["publish_blockers_complete"] = complete
        if complete:
            page.pop("publish_blockers_note", None)
        else:
            page["publish_blockers_note"] = _CUT_BLOCKERS_NOTE

    describe_blockers()
    while len(text := _page_json(page)) > cap:
        if page.get("introduced_suggestions"):
            page["introduced_suggestions"].pop()
        elif page.get("publish_blockers"):
            page["publish_blockers"].pop()
            describe_blockers()
        elif "publish_blockers_note" in page:
            del page["publish_blockers_note"]
        else:
            raise BadRequestException(_RECEIPT_TOO_LARGE)
    return text


async def _call_runtime(
    ctx: Context, operation: Callable[..., Awaitable[CallToolResult]]
) -> CallToolResult:
    from eneo.flows.application.flow_authoring_chat import (
        load_authoring_chat_with_access,
        scoped_request,
    )

    try:
        async with internal_tool_context(
            ctx, transactional=False, with_upload_admission=True
        ) as scope:
            if scope.session_id is None:
                raise NotFoundException("Flow authoring chat not found.")
            async with cast(AsyncSession, scope.container.session()).begin():
                chat, access = await load_authoring_chat_with_access(
                    scope.container,
                    session_id=scope.session_id,
                    assistant_id=scope.assistant_id,
                )
                request = scoped_request(chat.space_id)
            return await operation(scope.container, access.flow, request)
    except (
        BadRequestException,
        ConflictException,
        NotFoundException,
        UnauthorizedException,
        ValidationError,
    ) as exc:
        return _error_result(exc)


def _runtime_result(value: Any, *, flow_id: UUID, offset: int = 0) -> CallToolResult:
    from starlette.responses import Response

    if isinstance(value, Response):
        payload = json.loads(bytes(value.body))
        result = page_result(payload, flow_id=flow_id, offset=offset)
        result.isError = value.status_code >= 400
        return result
    payload = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    result = page_result(payload, flow_id=flow_id, offset=offset)
    if isinstance(payload, dict) and "id" in payload:
        result.structuredContent = {"flow_id": str(flow_id), "run_id": payload["id"]}
    return result


FlowSection = Literal[
    "overview", "steps", "settings", "blockers", "all", "published_json"
]


async def _transcription_offer(container, space_id: UUID) -> dict[str, Any] | None:
    """What the flow's space offers for transcription
    (``flow_authoring_reads.transcription_offer``); None when it cannot be
    read, which is logged by its kind only and never fails the read."""
    from eneo.flows.application.flow_authoring_reads import transcription_offer

    try:
        async with cast(AsyncSession, container.session()).begin_nested():
            space = await container.space_service().get_space(space_id)
        return transcription_offer(space)
    except Exception as exc:  # noqa: BLE001 - the flow is read either way
        logger.warning(
            "The space's transcription offer could not be read for the flow chat",
            extra={"space_id": str(space_id), "error_type": type(exc).__name__},
        )
        return None


# What the overview says of a step besides its reads.
_OVERVIEW_STEP_FIELDS = frozenset(
    {
        "id",
        "step_order",
        "assistant_id",
        "user_description",
        "input_source",
        "input_type",
        "output_mode",
        "output_type",
    }
)


def _step_overview(step: Any) -> dict[str, Any]:
    """A step in short, as the overview gives it: what it reads and gives,
    the fields its result declares and whether a person reviews it."""
    from eneo.flows.application.flow_authoring_reads import output_fields
    from eneo.flows.domain.runtime_input import parse_runtime_input_config

    item = {
        key: value
        for key, value in step.model_dump(mode="json").items()
        if key in _OVERVIEW_STEP_FIELDS
    }
    try:
        upload = parse_runtime_input_config(step.input_config)
    except BadRequestException:
        item["upload_unreadable"] = True
    else:
        if upload.enabled:
            item["upload_required"] = upload.required
            item["configured_max_files"] = upload.max_files
    item["output_fields"] = output_fields(step.output_contract)
    item["review"] = step.review_policy is not None
    return item


async def _saved_reads(container, saved: Any) -> tuple[dict[int, Any], Any]:
    """What each step of the saved draft reads, by step order, and the
    prompts of its assistants."""
    from eneo.flows.application.flow_authoring_reads import step_reads_summary

    prompts = await container.flow_service().get_flow_assistant_prompts(saved)
    return step_reads_summary(saved, prompts), prompts


def _cut(text: str | None, limit: int = 80) -> str | None:
    """Display text in an answer that must stay small; read_flow gives it whole."""
    return text if text is None or len(text) <= limit else text[:limit] + "…"


def _template_id(output_config: Any) -> str:
    """The template a Word step's output_config names; "" when it names none."""
    if not isinstance(output_config, dict):
        return ""
    return str(output_config.get("template_asset_id") or "").strip()


async def _flow_templates(
    container, flow_id: UUID, *, whole_names: bool = False
) -> dict[str, str]:
    """The Word templates the flow has, the last changed first: each id with
    its file name, cut short unless ``whole_names``. A refusal and the answer
    to an addition must stay small; read_flow pages."""
    assets = await container.flow_template_asset_service().list_assets(flow_id=flow_id)
    return {
        str(asset.id): asset.name if whole_names else cast(str, _cut(asset.name))
        for asset in assets
    }


def _listed_templates(templates: dict[str, str]) -> list[dict[str, str]]:
    """The first of ``templates`` for a refusal, each by its id and file name;
    read_flow lists them all."""
    return [
        {"id": template_id, "name": name}
        for template_id, name in list(templates.items())[:MAX_LISTED]
    ]


def _step_reads(
    step: Any, reads: dict[int, Any], templates: dict[str, str]
) -> dict[str, Any]:
    """What ``step`` reads and talks to, as the overview gives it: its
    connections, a Word step's template (its id, and its file name when it is
    among ``templates``; None while the step waits for one) and fields, and
    its reads (see ``_saved_reads``)."""
    from eneo.flows.application.flow_authoring_reads import (
        step_connections,
        word_fields,
    )

    # The services the step talks to, never their secrets.
    item: dict[str, Any] = {
        "connections": step_connections(step.model_dump(mode="json"))
    }
    if step.output_mode == "template_fill":
        template_id = _template_id(step.output_config)
        item["word_template"] = (
            {"id": template_id, "name": templates.get(template_id)}
            if template_id
            else None
        )
        item["word_fields"] = word_fields(step.output_config)
    item.update(reads.get(step.step_order, {}))
    return item


async def _read_definition_page(
    ctx: Context,
    render: Callable[..., Awaitable[Any]],
    offset: int,
    continuation: str | None,
) -> CallToolResult:
    async def operation(container, chat, request):
        from eneo.flows.application.flow_authoring_operations import get_flow_definition
        from eneo.flows.flow_api_error_code import FlowApiErrorCode

        # READ COMMITTED may see a writer commit between header, steps and
        # prompts. A fresh scalar check lets readers avoid locking the editor.
        for _ in range(2):
            flow, saved = await get_flow_definition(chat.flow_id, request, container)
            value = await render(container, chat, request, flow, saved)
            current = await container.flow_repo().definition_version(
                flow_id=flow.id, tenant_id=container.user().tenant_id
            )
            if current == (flow.draft_revision, flow.published_version):
                return page_result(
                    value,
                    flow_id=flow.id,
                    offset=offset,
                    revision=flow.draft_revision,
                    bind_pages=True,
                    continuation=continuation,
                )
        return _refusal(
            "The flow changed while reading it. Discard earlier pages and restart the read at offset 0.",
            code=FlowApiErrorCode.STALE_REVISION.value,
            current_revision=current[0],
        )

    return await _call(ctx, operation)


@_tool(_READS)
async def read_flow(
    ctx: Context,
    section: FlowSection = "overview",
    steps: list[int] | None = None,
    offset: int = 0,
    continuation: str | None = None,
) -> CallToolResult:
    """Read "published_json" for the current publication's version, check_references,
    check_keys and json_reads by step. All other sections describe the saved draft.
    "overview" (default): name, run form fields,
    steps, input_source/type, output_mode/type, output_fields, review,
    reads and readers (references and where used), form fields read,
    word_fields (bindings and gaps), word_template: its id, null while
    missing. In edit mode also word_templates: id and file name.
    "steps": full steps including prompt and reads. Limit either with
    steps=[1, 3] (step numbers). Read unreadable steps in full to fix.
    "settings": flow without steps, including metadata_json, retention and
    permissions. Settings and overview include transcription_offer by name.
    "blockers": all current publish blockers. "all": full definition.
    Follow next_offset with continuation until next_offset is null."""

    async def render(container, chat, request, flow, saved):
        from eneo.flows.application.flow_authoring_reads import run_form_fields

        if section == "published_json":
            from eneo.flows.application.flow_authoring_reads import (
                published_json_summary,
            )
            from eneo.flows.published_runtime import load_published_definition

            if flow.published_version is None:
                raise BadRequestException(
                    "No published version. Use overview for draft reads."
                )
            definition = await load_published_definition(
                flow_version_repo=container.flow_version_repo(),
                flow_id=flow.id,
                version=flow.published_version,
                tenant_id=container.user().tenant_id,
            )
            return published_json_summary(definition, flow.published_version)

        if section == "all":
            value: Any = flow.model_dump(mode="json")
        elif section == "settings":
            value = flow.model_dump(mode="json", exclude={"steps"})
            offer = await _transcription_offer(container, chat.space_id)
            if offer is not None:
                value["transcription_offer"] = offer
        elif section == "blockers":
            blockers = await _publish_blockers(container, chat.flow_id)
            if blockers is None:
                raise BadRequestException(
                    "The publish blockers could not be read now; try again."
                )
            value = {
                "publish_blockers": blockers,
                "publish_blocker_count": len(blockers),
            }
        else:
            orders = {step.step_order for step in flow.steps}
            if steps is not None and (missing := sorted(set(steps) - orders)):
                raise BadRequestException(
                    f"No step {', '.join(map(str, missing))}; the flow has "
                    f"{len(orders)} step(s), numbered from 1."
                )
            chosen = [
                step for step in flow.steps if steps is None or step.step_order in steps
            ]
            reads, prompts = await _saved_reads(container, saved)
            templates = {}
            if (
                chat.editing
                and flow.published_version is None
                and flow.permissions.can_edit
            ):
                templates = await _flow_templates(
                    container, chat.flow_id, whole_names=True
                )
            items: list[dict[str, Any]] = []
            for step in chosen:
                if section == "overview":
                    item = _step_overview(step)
                else:
                    item = step.model_dump(mode="json")
                    prompt = prompts.get(step.assistant_id)
                    item["prompt"] = prompt.text if prompt is not None else None
                item.update(_step_reads(step, reads, templates))
                items.append(item)
            value = {
                "name": flow.name,
                "published_version": flow.published_version,
                "steps": items,
            }
            if section == "overview":
                value["description"] = flow.description
                value["can_edit"] = flow.permissions.can_edit
                value["run_form_fields"] = run_form_fields(flow.metadata_json)
                if templates:
                    # Every template, so that one no step uses can be chosen;
                    # the pages carry a long list.
                    value["word_templates"] = [
                        {"id": template_id, "name": name}
                        for template_id, name in templates.items()
                    ]
                offer = await _transcription_offer(container, chat.space_id)
                if offer is not None:
                    value["transcription_offer"] = offer
        return value

    return await _read_definition_page(ctx, render, offset, continuation)


@_tool(_EDITS_DRAFT)
async def update_flow_settings(
    ctx: Context, expected_revision: int, changes: dict[str, Any]
) -> CallToolResult:
    """Change the flow's name, description or metadata_json; what changes
    leaves out keeps its saved value. metadata_json is merged into the saved
    one key by key: a top-level key you send replaces that key whole (send
    its full value, for example the whole form_schema), a key sent as null is
    removed, and keys you leave out are kept. To rename a run form field,
    send the new form_schema in metadata_json with form_field_renames
    ({"old name": "new name"}): the steps' reads of the field follow it. A
    field a step reads cannot be removed."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_models import FlowEditorUpdateRequest
        from eneo.flows.application.flow_authoring_operations import (
            apply_editor_update,
            get_flow,
        )

        if set(changes) - _SETTINGS_FIELDS:
            raise BadRequestException(
                "Only name, description, metadata_json and form_field_renames "
                "can be changed here."
            )
        definition = changes
        if isinstance(changes.get("metadata_json"), dict):
            saved = await get_flow(chat.flow_id, request, container)
            definition = _merged_settings(changes, saved.metadata_json)
        flow = await apply_editor_update(
            chat.flow_id,
            request,
            FlowEditorUpdateRequest.model_validate(
                {"expected_revision": expected_revision, "definition": definition}
            ),
            container,
            audit_context=_CHAT_AUDIT,
        )
        return _DraftReceipt(expected_revision, flow.draft_revision, {"saved": True})

    return await _call(ctx, operation, changes_draft=True)


@_tool(_READS)
async def read_step_assistant(
    ctx: Context,
    step_id: UUID,
    offset: int = 0,
    section: Literal["settings", "models"] = "settings",
    continuation: str | None = None,
) -> CallToolResult:
    """For prompt alone use read_flow section "steps". Here "settings"
    gives saved step assistant values. Before changing the step model use
    "models" for current model, saved values, space models meeting the
    step's classification, supported settings and omitted_saved_settings
    (stored but filtered at runtime). Pass continuation with next_offset."""

    async def render(container, chat, request, flow, saved):
        from eneo.flows.api.flow_assistant_router import get_flow_assistant
        from eneo.flows.application.flow_authoring_reads import step_model_choice

        step = next((item for item in flow.steps if item.id == step_id), None)
        if step is None:
            raise NotFoundException("Step not found.")
        assistant = await get_flow_assistant(
            id=chat.flow_id,
            assistant_id=step.assistant_id,
            request=request,
            container=container,
        )
        value = assistant.model_dump(
            mode="json",
            include={
                "id": True,
                "completion_model": {"id", "name", "nickname"},
                "completion_model_kwargs": True,
            },
        )
        value["step_id"] = step_id
        if section == "models":
            models = await container.flow_service().qualifying_step_models(
                flow=saved, step_id=step_id
            )
            value["qualifying_models"] = [
                step_model_choice(model, assistant.completion_model_kwargs)
                for model in models
            ]
        else:
            value.update(
                _public_fields(
                    assistant,
                    {
                        "name",
                        "description",
                        "attachments",
                        "groups",
                        "websites",
                        "integration_knowledge_list",
                        "logging_enabled",
                        "insight_enabled",
                        "data_retention_days",
                        "icon_id",
                    },
                )
            )
            value.update(
                assistant.model_dump(
                    mode="json", include={"prompt": {"text", "description"}}
                )
            )
        return value

    return await _read_definition_page(ctx, render, offset, continuation)


def require_safe_model_configuration(
    changes: dict[str, Any], saved: dict[str, Any]
) -> None:
    """Never let a model send a credential or retarget a retained credential.

    The auth mode and the fields beside its secret (a header name, a username)
    are configuration the model writes; the token, key or password is entered
    in the editor. A config that declares a mode with its credential empty
    passes, one that carries a value or a stored credential's sentinel does
    not."""
    from eneo.flows.http_transport import (
        HTTP_CONFIG_KEYS,
        HttpAuthoredConfig,
        contains_secret_sentinel,
    )
    from eneo.flows.http_transport.authored_config import (
        HttpAuthApiKey,
        HttpAuthBasicAuth,
        HttpAuthBearer,
    )

    def present(value: Any) -> bool:
        return value not in (None, "", {}, [])

    def holds_credential(authored: HttpAuthoredConfig) -> bool:
        match authored.auth:
            case HttpAuthBearer(token=secret):
                pass
            case HttpAuthApiKey(key=secret):
                pass
            case HttpAuthBasicAuth(password=secret):
                pass
            case _:
                secret = ""
        return present(secret) or any(
            header.secret and present(header.value)
            for header in authored.custom_headers
        )

    def declares_credential(value: dict[str, Any]) -> bool:
        # Read without the core model, for configs it refuses: any auth field
        # besides the mode and its public companions, or a header with a value.
        auth = value.get("auth")
        if isinstance(auth, dict):
            if any(
                present(item)
                for key, item in auth.items()
                if key not in ("mode", "type", "header_name", "username")
            ):
                return True
        elif auth not in (None, "", "none"):
            return True
        headers = value.get("custom_headers")
        return isinstance(headers, list) and any(
            isinstance(header, dict) and present(header.get("value"))
            for header in headers
        )

    def contains_credential(value: Any) -> bool:
        if contains_secret_sentinel(value):
            return True
        if isinstance(value, dict):
            if "auth" in value or "custom_headers" in value:
                try:
                    authored = HttpAuthoredConfig.model_validate(
                        {
                            key: item
                            for key, item in value.items()
                            if key in HTTP_CONFIG_KEYS
                        }
                    )
                except ValidationError:
                    # A malformed config without credentials goes on to the
                    # core, whose refusal names the fields to fix.
                    if declares_credential(value):
                        return True
                else:
                    if holds_credential(authored):
                        return True
            return any(
                (
                    key.lower()
                    in {
                        "headers",
                        "credentials",
                        "password",
                        "token",
                        "api_key",
                        "authorization",
                    }
                    and present(item)
                )
                or contains_credential(item)
                for key, item in value.items()
            )
        return isinstance(value, list) and any(
            contains_credential(item) for item in value
        )

    for key in ("input_config", "output_config"):
        if key in changes and (
            contains_credential(changes[key]) or contains_credential(saved.get(key))
        ):
            raise BadRequestException(
                "A credential never passes the chat: declare the auth mode with its "
                "token, key or password left empty for the person to enter in the "
                "flow editor, and leave a configuration that holds a stored "
                "credential to the editor."
            )


def _check_compose_bindings(
    changes: Mapping[str, Any], saved: Mapping[str, Any], step_order: int
) -> None:
    """Catch two mistakes in chat-authored compositions before saving.

    Match {label} only as a whole line or after a plain heading on that
    line. Braces inside prose and JSON may be part of the desired text.
    """
    from eneo.flows.flow_variable_definitions import (
        PREVIOUS_STEP_TEXT_ALIAS,
        variable_path_segments,
    )
    from eneo.flows.input_binding_contract_rules import (
        InputBindingContractError,
        question_binding,
        source_ref_bindings,
    )
    from eneo.flows.variable_resolver import (
        iter_template_expressions,
        runtime_step_alias,
    )

    if changes.get("output_mode", saved.get("output_mode")) != "compose_text":
        return
    bindings = changes.get("input_bindings")
    question = question_binding(bindings)
    if question is None or bindings == saved.get("input_bindings"):
        return
    try:
        refs = source_ref_bindings(bindings)
    except InputBindingContractError:
        return  # The editor reports the malformed source and its field.
    if not refs:
        return

    reads = set()
    for expression in iter_template_expressions(question):
        path = variable_path_segments(expression)
        if path == [PREVIOUS_STEP_TEXT_ALIAS] and step_order > 1:
            path = [runtime_step_alias(step_order - 1), "output", "text"]
        reads.add("{{ " + ".".join(path) + " }}")
    placeholders = {
        match[1]
        for line in question.splitlines()
        if (match := re.fullmatch(r"(?:[\w -]+:\s*)?\{([\w -]+)\}", line.strip()))
    }
    for index, ref in enumerate(refs):
        if ref.output != "text" or ref.item_template is not None:
            continue
        if ref.label in placeholders:
            problem = "A single-braced label in question stays literal."
        elif ref.template_expression() in reads:
            problem = "This text would appear twice, even if labelled."
        else:
            continue
        raise BadRequestException(
            f"Step {step_order}, input_bindings.source_refs[{index}]. {problem} "
            "source_refs append text after question. Use {{ step_N.output.text }} "
            "in question, repeating it there only if requested. Omit the "
            "corresponding source_refs and keep distinct ones. Retry the full request."
        )


@_tool(_EDITS_DRAFT, appendix=_INPUT_BINDINGS_SHAPE, closed=True)
async def update_step(
    ctx: Context,
    expected_revision: int,
    step_id: UUID,
    changes: dict[str, Any] | None = None,
    assistant_changes: dict[str, Any] | None = None,
) -> CallToolResult:
    """Patch a step and/or its assistant in one revision. Pass changes and
    assistant_changes as separate arguments. Use the flow's own field names;
    input_config and output_config are each replaced whole (long material:
    input_config.long_material), except that a Word step keeps its template when
    output_config leaves template_asset_id out: only output_config null removes
    it. Renaming the step (user_description) rewrites
    the reads of its old name in every step. When other steps share the step's
    assistant, the step gets its own copy with assistant_changes and the others
    keep theirs; the result names the step's assistant_id. assistant_changes
    takes the assistant's own fields, for example {"prompt": {"text": "Sammanfatta brevet."}};
    an instruction is always prompt.text. A change that reaches several steps
    goes in one update_steps call instead."""

    async def operation(container, chat, request):
        edit = {
            "step_id": step_id,
            "changes": changes,
            "assistant_changes": assistant_changes,
        }
        return await _save_edits(
            container, chat, request, expected_revision, [edit], single=True
        )

    return await _call(ctx, operation, changes_draft=True)


def _saved_step(flow: Any, step_id: UUID) -> Any:
    step = next((item for item in flow.steps if item.id == step_id), None)
    if step is None:
        raise NotFoundException("Step not found.")
    return step


async def _assistant_values(
    container, request, flow_id: UUID, step: Any, assistant_changes: Any
) -> dict[str, Any] | None:
    """Read fields the existing batch prompt lookup does not cover."""
    if not assistant_changes or not (keys := set(assistant_changes) - {"prompt"}):
        return None
    from eneo.flows.api.flow_assistant_router import get_flow_assistant

    if "completion_model" in keys:
        keys.add("completion_model_kwargs")
    assistant = await get_flow_assistant(
        id=flow_id, assistant_id=step.assistant_id, request=request, container=container
    )
    return _public_fields(assistant, keys)


def _public_fields(assistant: AssistantPublic, keys: set[str]) -> dict[str, Any]:
    values = assistant.model_dump(mode="json", include=keys)
    # A relation can carry the full resources. Changes refer to their IDs.
    for key in ("attachments", "groups", "websites", "integration_knowledge_list"):
        if isinstance(values.get(key), list):
            values[key] = [
                {"id": item.get("id")} for item in values[key] if isinstance(item, dict)
            ]
    return {key: values[key] for key in sorted(keys) if key in values}


@dataclass
class _StepEdit:
    """The editor patch and the public values read before applying it."""

    step_edits: list[dict[str, Any]]
    assistants: list[dict[str, Any]]
    before: dict[str, Any]
    assistant_id: UUID
    assistant_before: dict[str, Any] | None
    assistant_after: dict[str, Any] | None = None


@dataclass(frozen=True)
class _SavedEdits:
    """The public result plus the context for an in-transaction receipt."""

    expected_revision: int
    updated: FlowPublic
    edits: dict[UUID, _StepEdit]
    single: bool = False
    fixes: dict[str, list[str]] | None = None

    @property
    def revision(self) -> int:
        return self.updated.draft_revision


def _step_receipt(
    step: FlowStepPublic,
    edit: _StepEdit,
    before: _DraftReview | None,
    after: _DraftReview | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Only explicitly edited fields carry values. An automatic reset of a
    connection, for instance, should not expose its old address."""
    from eneo.flows.application.flow_authoring_reads import step_changes

    current = step.model_dump(mode="json", include=set(edit.before))
    previous = dict(edit.assistant_before or {})
    assistant = dict(edit.assistant_after or {})
    if (
        before
        and after
        and edit.assistants
        and "prompt" in edit.assistants[0]["changes"]
    ):
        # The batch reads used for suggestions already hold both prompts.
        old = before.prompts.get(edit.assistant_id)
        new = after.prompts.get(step.assistant_id)
        previous["prompt"] = old.text if old else None
        assistant["prompt"] = new.text if new else None
    # The card keeps a preview. The model can ask for the saved instruction
    # when needed without receiving every instruction again on every edit.
    card = step_changes(edit.before, current, previous, assistant, card=True)
    model = step_changes(edit.before, current, None, None)
    model.extend(
        {"field": item["field"]}
        for item in card
        if item["field"].startswith("assistant.")
    )
    return card, model


def _receipt_size(value: dict[str, Any]) -> int:
    """Reserve room to flag a missing or oversized comparison before saving."""
    return len(_serialized(value | {"changes_complete": False}))


def _fit_receipt(page: dict[str, Any]) -> dict[str, Any]:
    """A write has no second page. Shed previews before identities. Never
    lose which suggestions were applied or skipped, even on a short page."""
    limit = _page_size()
    if _receipt_size(page) <= limit:
        return page
    compact: dict[str, Any] = {"saved": True, "changes_complete": False}
    if "applied" in page:
        compact.update(applied=page["applied"], skipped=page["skipped"])
    elif "step_id" in page:
        compact.update(step_id=page["step_id"], assistant_id=page["assistant_id"])
    elif "steps" in page:
        compact["steps"] = [
            {"step_id": step["step_id"], "assistant_id": step["assistant_id"]}
            for step in page["steps"]
        ]
        if len(_serialized(compact)) > limit:
            del compact["steps"]
            compact["step_orders"] = [step["step_order"] for step in page["steps"]]
    return compact


def _edit_receipt(
    saved: _SavedEdits, before: _DraftReview | None, after: _DraftReview | None
) -> _DraftReceipt:
    from eneo.flows.application.flow_authoring_reads import MAX_CHANGED_FIELDS

    page: dict[str, Any] = {"saved": True}
    incomplete = False
    cards: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    by_id = {step.id: step for step in saved.updated.steps}
    reported: dict[UUID, set[str]] = {}
    for step_id, edit in saved.edits.items():
        step = by_id[step_id]
        card, changes = _step_receipt(step, edit, before, after)
        if edit.assistants:
            keys = set(edit.assistants[0]["changes"]) - {"prompt"}
            if not keys.issubset(edit.assistant_before or {}) or not keys.issubset(
                edit.assistant_after or {}
            ):
                incomplete = True
        if len(card) > MAX_CHANGED_FIELDS:
            incomplete = True
        shown = card[:MAX_CHANGED_FIELDS]
        reported[step_id] = {field["field"] for field in shown}
        cards.append(
            {
                "step_id": str(step_id),
                "step_order": step.step_order,
                "name": step.user_description,
                "fields": shown,
            }
        )
        entry = {
            "step_id": str(step_id),
            "assistant_id": str(step.assistant_id),
            "changes": changes[:MAX_CHANGED_FIELDS],
        }
        if not saved.single:
            entry.update(step_order=step.step_order, name=step.user_description)
        steps.append(entry)
    if saved.fixes is not None:
        page.update(saved.fixes)
    elif saved.single:
        page.update(steps[0])
    else:
        page["steps"] = steps
    return _DraftReceipt(
        saved.expected_revision,
        saved.revision,
        _fit_receipt(page),
        reported=reported,
        comparison_incomplete=incomplete,
        cards=cards,
    )


async def with_word_template(
    container, flow_id: UUID, changes: dict[str, Any], saved: dict[str, Any]
) -> dict[str, Any]:
    """``changes`` as they are saved on a Word step that has a template. A
    change replaces output_config whole and only the person uploads a
    template, so an output_config object that names no template (the
    bindings alone, say) keeps the saved one: the save refills the template's
    field names from its id and publish reads the rest. null removes the
    template on purpose, and so does another output_mode. Another template
    replaces the step's when the flow has it, and is refused otherwise."""
    from eneo.flows.flow_api_error_code import FlowApiErrorCode

    if (changes.get("output_mode") or saved.get("output_mode")) != "template_fill":
        return changes
    sent = changes.get("output_config")
    kept = _template_id(saved.get("output_config"))
    if not isinstance(sent, dict) or not kept:
        return changes
    named = _template_id(sent)
    if not named:
        return {**changes, "output_config": {**sent, "template_asset_id": kept}}
    if named != kept:
        templates = await _flow_templates(container, flow_id)
        if named not in templates:
            raise _Refused(
                "output_config names a Word template the flow does not have. To"
                " keep the step's template, leave template_asset_id out; to use"
                " another, name one of the flow's (templates); output_config"
                " null removes the template.",
                code=FlowApiErrorCode.TEMPLATE_NOT_ACCESSIBLE.value,
                templates=_listed_templates(templates),
            )
    return changes


async def _step_edit(
    container,
    flow_id: UUID,
    step: Any,
    changes: dict[str, Any] | None,
    assistant_changes: dict[str, Any] | None,
    assistant_before: dict[str, Any] | None = None,
) -> _StepEdit:
    step_id = step.id
    changes = changes or {}
    # An empty assistant change changes nothing; sent on, it would still give
    # a step that shares its assistant a copy of its own.
    if assistant_changes == {}:
        assistant_changes = None
    if not changes and assistant_changes is None:
        raise BadRequestException(f"The edit of step {step_id} changes nothing.")
    if "assistant_changes" in changes:
        raise BadRequestException(
            f"Step {step.step_order}: put assistant_changes beside changes, "
            "not inside it. Keep step fields in changes and retry the full request."
        )
    if "review" in changes:
        raise BadRequestException(
            f"Step {step.step_order}: omit changes.review. For a saved step use "
            'changes.review_policy with mode "edit" or "view", or null to remove '
            "review. Retry the full request."
        )
    fields = set(_step_fields())
    if set(changes) - fields:
        raise BadRequestException(
            "Use a step configuration field; step identity and order cannot be changed here."
        )
    saved = step.model_dump(mode="json", include=fields)
    require_safe_model_configuration(changes, saved)
    _check_compose_bindings(changes, saved, step.step_order)
    changes = await with_word_template(container, flow_id, changes, saved)
    return _StepEdit(
        step_edits=[{"step_id": str(step_id), "changes": changes}] if changes else [],
        before={key: saved.get(key) for key in changes},
        assistant_id=step.assistant_id,
        assistant_before=assistant_before,
        assistants=(
            []
            if assistant_changes is None
            else [
                {
                    "assistant_id": str(step.assistant_id),
                    "step_id": str(step_id),
                    "changes": assistant_changes,
                }
            ]
        ),
    )


_SETTINGS_FIELDS = frozenset(
    {"name", "description", "metadata_json", "form_field_renames"}
)


def _merged_settings(
    settings: dict[str, Any], saved_metadata: Mapping[str, Any] | None
) -> dict[str, Any]:
    """``settings`` with its metadata_json laid over the saved metadata key by
    key: a top-level key sent replaces the saved key, a key sent as null
    removes it, and saved keys it leaves out are kept. The core replaces the
    saved metadata with the one an update sends, so a model that sends only
    the key it changes would otherwise drop the rest."""
    merged = dict(saved_metadata or {})
    for key, value in settings["metadata_json"].items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return {**settings, "metadata_json": merged}


@with_config(ConfigDict(extra="forbid"))
class StepEdit(TypedDict, total=False):
    """One saved step's part of update_steps; a part left out is unchanged."""

    step_id: Required[UUID]
    changes: Annotated[
        dict[str, Any],
        Field(description="The step's fields to change, as update_step takes them."),
    ]
    assistant_changes: Annotated[
        dict[str, Any],
        Field(description="The assistant's own fields, as update_step takes them."),
    ]


@_tool(_EDITS_DRAFT)
async def update_steps(
    ctx: Context,
    expected_revision: int,
    edits: Annotated[
        list[dict[str, Any]],
        WithJsonSchema({"type": "array", "items": _closed_schema(StepEdit)}),
    ],
    settings: dict[str, Any] | None = None,
) -> CallToolResult:
    """Change several saved steps, and optionally the flow's settings, in one
    revision: everything is saved or nothing. Each edit is {"step_id": ...,
    "changes": {...}, "assistant_changes": {...}} with the fields update_step
    takes (either part may be left out); a step appears once. settings takes
    what update_flow_settings takes, its metadata_json merged into the saved
    one key by key the same way. Use it when one change reaches several
    steps: when a step's result changes, the steps that read it (readers in
    read_flow) get their new instructions in the same call, so the flow is
    never saved half-changed. A refusal names what to fix and saves nothing.
    The result lists the saved steps with their assistant ids."""

    async def operation(container, chat, request):
        return await _save_edits(
            container, chat, request, expected_revision, edits, settings
        )

    return await _call(ctx, operation, changes_draft=True)


async def _save_edits(
    container,
    chat,
    request,
    expected_revision: int,
    edits: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
    *,
    single: bool = False,
) -> _SavedEdits:
    from eneo.flows.api.flow_models import FlowEditorUpdateRequest
    from eneo.flows.application.flow_authoring_operations import (
        apply_editor_update,
        get_flow,
    )

    if not edits and not settings:
        raise BadRequestException("Send at least one edit or a settings change.")
    if settings and set(settings) - _SETTINGS_FIELDS:
        raise BadRequestException(
            "Only name, description, metadata_json and form_field_renames "
            "can be changed in settings."
        )
    flow = await get_flow(chat.flow_id, request, container)
    step_edits: list[dict[str, Any]] = []
    assistants: list[dict[str, Any]] = []
    edited: dict[UUID, _StepEdit] = {}
    for edit in edits:
        if set(edit) - {"step_id", "changes", "assistant_changes"}:
            raise BadRequestException(
                "An edit has step_id, changes and assistant_changes only."
            )
        try:
            step_id = UUID(str(edit.get("step_id")))
        except ValueError:
            raise BadRequestException("Each edit needs a step_id.") from None
        if step_id in edited:
            raise BadRequestException("A step appears once per call.")
        step = _saved_step(flow, step_id)
        before = await _assistant_values(
            container, request, chat.flow_id, step, edit.get("assistant_changes")
        )
        part = await _step_edit(
            container,
            chat.flow_id,
            step,
            edit.get("changes"),
            edit.get("assistant_changes"),
            before,
        )
        step_edits.extend(part.step_edits)
        assistants.extend(part.assistants)
        edited[step_id] = part
    definition = settings or {}
    if isinstance(definition.get("metadata_json"), dict):
        definition = _merged_settings(definition, flow.metadata_json)
    # Reuse the editor's saved public assistants, keyed by their final IDs.
    # Prompt edits alone already have a single batch read on either side.
    capture = any(part.assistant_before is not None for part in edited.values())
    saved_assistants: dict[UUID, AssistantPublic] = {}

    def record(assistant: AssistantPublic) -> None:
        saved_assistants[assistant.id] = assistant

    updated = await apply_editor_update(
        chat.flow_id,
        request,
        FlowEditorUpdateRequest.model_validate(
            {
                "expected_revision": expected_revision,
                "definition": definition,
                "step_edits": step_edits,
                "assistants": assistants,
            }
        ),
        container,
        audit_context=_CHAT_AUDIT,
        on_assistant_updated=record if capture else None,
    )
    for step_id, part in edited.items():
        if part.assistant_before is not None:
            assistant_id = _saved_step(updated, step_id).assistant_id
            part.assistant_after = _public_fields(
                saved_assistants[assistant_id], set(part.assistant_before)
            )
    return _SavedEdits(expected_revision, updated, edited, single)


_EXAMPLE_PROBLEMS = {
    "syntax": "The example is not valid JSON.",
    "not_object": "The example must be a JSON object with the fields the step gives.",
    "no_fields": "The example has no fields.",
    "inexact_number": (
        "A number in the example cannot be held exactly; round it or write it as text."
    ),
    "too_large": "The example is too large; keep it to the fields the step gives.",
}


@_tool(_EDITS_DRAFT)
async def contract_from_example(
    ctx: Context, expected_revision: int, step_id: UUID, example: str
) -> CallToolResult:
    """Save output_type json and a contract from one example object. All keys
    are required. Values set types (numbers as number, lists by first item).
    The example is not saved. Notes flag empty or mixed lists and nulls.
    variable false means a later step cannot reference that name. word false
    means a Word field cannot use it. Large results give counts instead of
    all fields. Follow in_full to check the saved contract."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_models import FlowEditorUpdateRequest
        from eneo.flows.application.flow_authoring_operations import (
            apply_editor_update,
            get_flow,
        )
        from eneo.flows.domain.contract_from_example import (
            ExampleProblemError,
        )
        from eneo.flows.domain.contract_from_example import (
            contract_from_example as read_example,
        )
        from eneo.flows.flow_validators import template_bound_path_ok

        try:
            reading = read_example(example)
        except ExampleProblemError as error:
            raise BadRequestException(_EXAMPLE_PROBLEMS[error.problem]) from error
        flow = await get_flow(chat.flow_id, request, container)
        edit = await _step_edit(
            container,
            chat.flow_id,
            _saved_step(flow, step_id),
            {"output_type": "json", "output_contract": reading.contract},
            None,
        )
        updated = await apply_editor_update(
            chat.flow_id,
            request,
            FlowEditorUpdateRequest.model_validate(
                {
                    "expected_revision": expected_revision,
                    "definition": {},
                    "step_edits": edit.step_edits,
                    "assistants": [],
                }
            ),
            container,
            audit_context=_CHAT_AUDIT,
        )
        fields = [
            {
                "name": item.name,
                "type": item.schema.get("type"),
                "variable": item.variable,
                "word": item.variable
                and template_bound_path_ok(reading.contract, (item.name,)),
            }
            for item in reading.fields
        ]
        # The saved contract cannot tell us whether the example had mixed
        # lists. Keep every note even if the full list of fields cannot fit.
        receipt: dict[str, Any] = {
            "saved": True,
            "step_id": str(step_id),
            "fields": fields,
            "notes": list(reading.notes),
        }
        if _receipt_size(receipt) > _page_size():
            del receipt["fields"]
            order = _saved_step(updated, step_id).step_order
            limits = {
                f"not_{key}": [item["name"] for item in fields if not item[key]]
                for key in ("variable", "word")
            }
            receipt.update(
                changes_complete=False,
                field_count=len(fields),
                not_variable_count=len(limits["not_variable"]),
                not_word_count=len(limits["not_word"]),
                in_full=f'read_flow section="steps" steps=[{order}] gives the saved contract.',
            )
            # One invalid reference may matter even if a long list of fields
            # unsuitable for Word cannot fit. Never give a partial list.
            for key, names in limits.items():
                if names and len(_serialized(receipt | {key: names})) <= _page_size():
                    receipt[key] = names
        return _DraftReceipt(
            expected_revision,
            updated.draft_revision,
            receipt,
            reported={step_id: {"output_type", "output_contract"}},
        )

    return await _call(ctx, operation, changes_draft=True)


# The kinds the chat offers and adds. The step that sends the run's result
# is set up by a person in the editor, who chooses where the result goes; the
# chat neither sees nor adds it.
_CHAT_STEP_KINDS: Final = tuple(
    kind for kind in FlowStepKind if kind is not FlowStepKind.SEND_RUN_RESULT
)


def _chat_step_kind(kind: FlowStepKind) -> FlowStepKind:
    if kind not in _CHAT_STEP_KINDS:
        raise ValueError("The chat does not add this kind of step.")
    return kind


ChatStepKind = Annotated[
    FlowStepKind,
    AfterValidator(_chat_step_kind),
    WithJsonSchema(
        {"type": "string", "enum": [kind.value for kind in _CHAT_STEP_KINDS]}
    ),
]


def _kinds_appendix() -> str:
    """Each kind the chat adds, what it does and the values it takes, from
    their owner."""

    def takes(kind: FlowStepKind) -> str:
        required, choices, optional = step_kind_value_names(kind)
        parts = [f"needs {', '.join(required)}"] if required else []
        if choices:
            parts.append(f"exactly one of {', '.join(choices)}")
        if optional:
            parts.append(f"may take {', '.join(optional)}")
        return "; ".join(parts) or "takes no values"

    return (
        "\nThe kinds: "
        + "; ".join(
            f"{kind.value} ({STEP_KIND_DESCRIPTIONS[kind]}): {takes(kind)}"
            for kind in _CHAT_STEP_KINDS
        )
        + "."
    )


@_tool(_EDITS_DRAFT, appendix=_kinds_appendix(), closed=True)
async def add_step(
    ctx: Context,
    expected_revision: int,
    name: str,
    kind: ChatStepKind,
    values: Annotated[
        dict[str, Any] | None,
        WithJsonSchema({"anyOf": [_closed_schema(StepKindValues), {"type": "null"}]}),
    ] = None,
    position: int | None = None,
    settings: dict[str, Any] | None = None,
) -> CallToolResult:
    """Add one step of a kind with a new assistant, in one revision: last, or
    at `position` (1 is first). The flow builds the step for its place: a
    step put first reads the run's input, and the step that was first then
    reads the new step (hand_over in the result); the steps after it keep
    their reads. values takes what the kind needs and nothing else, and a
    value the kind does not use is refused; instruction is the step's
    instruction to its model. read_step_kinds says which kinds may stand at a
    place and why the others may not. settings takes what
    update_flow_settings takes and is saved in the same revision, so a step
    that reads a run form field is added together with the field (the whole
    form_schema in metadata_json); everything is saved or nothing. A
    send_http step needs its url: ask for the address before adding it. A
    saved step is changed with update_step, never by a kind."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_definition_access import (
            require_flow_current_definition_access,
        )
        from eneo.flows.application.flow_authoring_operations import (
            apply_editor_update,
        )
        from eneo.flows.application.flow_step_kinds import (
            editor_update,
            insertion_change,
        )
        from eneo.flows.domain.contract_from_example import ExampleProblemError
        from eneo.flows.domain.step_kinds import check_step_kind_values

        if settings and set(settings) - _SETTINGS_FIELDS:
            raise BadRequestException(
                "Only name, description, metadata_json and form_field_renames "
                "can be changed in settings."
            )
        step_kind = FlowStepKind(kind)
        try:
            chosen = StepKindValues.model_validate(values or {})
        except ValidationError as error:
            # Where each value was wrong and what it takes, never what was sent.
            errors = error.errors(include_input=False, include_context=False)
            raise _Refused(
                f"{invalid_message(errors)} {step_kind_takes(step_kind)}",
                code="flow_step_kind_values_invalid",
                errors=errors[:MAX_LISTED],
            ) from None
        check_step_kind_values(step_kind, chosen)
        templates: dict[str, str] = {}
        if step_kind is FlowStepKind.TEMPLATE:
            templates = await _flow_templates(container, chat.flow_id)
            chosen = _word_step_values(chosen, templates)
        flow = (
            await require_flow_current_definition_access(
                request, container, flow_id=chat.flow_id
            )
        ).flow
        places = len(flow.steps) + 1
        place = places if position is None else _index_at(position, places) + 1
        try:
            change = insertion_change(flow, step_kind, position=place, values=chosen)
        except ExampleProblemError as error:
            raise BadRequestException(_EXAMPLE_PROBLEMS[error.problem]) from error
        require_safe_model_configuration(change.configuration, {})
        _check_compose_bindings(change.configuration, {}, place)
        # A change cannot be read on from an offset: when the page cannot
        # carry even the least this addition answers with, nothing is saved.
        orders = {step.id: step.step_order for step in flow.steps}
        least = _least_receipt(
            UUID(int=0),
            place,
            [
                {
                    "step_id": str(step_id),
                    # Numbered as after the step is added before it.
                    "step_order": orders[step_id] + (orders[step_id] >= place),
                    "changes": changes,
                }
                for step_id, changes in change.step_edits
            ],
        )
        if (size := _receipt_size(least)) > _page_size():
            # A page is a quarter of the page cap, which is half the limit.
            raise BadRequestException(
                "The step was not added: this server's limit on a tool's "
                "answer is too small for the answer to an addition, which "
                "cannot be read in parts. MCP_TOOL_OUTPUT_MAX_CHARS must be at "
                f"least {size * 8}; say so to the person, an administrator "
                "sets it."
            )
        definition = settings or {}
        if isinstance(definition.get("metadata_json"), dict):
            definition = _merged_settings(definition, flow.metadata_json)
        updated = await apply_editor_update(
            chat.flow_id,
            request,
            editor_update(
                flow,
                change,
                expected_revision=expected_revision,
                position=place,
                name=name,
                assistant=(
                    {"prompt": {"text": chosen.instruction}}
                    if chosen.instruction
                    else None
                ),
                definition=definition,
            ),
            container,
            audit_context=_CHAT_AUDIT,
        )
        by_id = {step.id: step for step in updated.steps}
        added = next(step for step in updated.steps if step.step_order == place)
        saved = await container.flow_service().get_flow(chat.flow_id)
        reads, _prompts = await _saved_reads(container, saved)
        details = _step_overview(added) | _step_reads(added, reads, templates)
        # An array and an empty object both have no top-level fields. Return
        # the saved schema while it fits; a short receipt points to the step.
        if added.output_contract is not None:
            details["output_contract"] = added.output_contract
        return _DraftReceipt(
            expected_revision,
            updated.draft_revision,
            _addition_receipt(
                added,
                details,
                [
                    {
                        "step_id": str(step_id),
                        "step_order": by_id[step_id].step_order,
                        "name": _cut(by_id[step_id].user_description),
                        "changes": changes,
                    }
                    for step_id, changes in change.step_edits
                ],
            ),
            order_change=(None, added.step_order),
        )

    return await _call(ctx, operation, changes_draft=True)


def _word_step_values(
    values: StepKindValues, templates: dict[str, str]
) -> StepKindValues:
    """A new Word step's values with its template settled, in a flow that has
    ``templates``: the template the step names, else the flow's only one.
    With several the step must say which; with none it is saved and waits for
    the person's upload. Its bindings are an object either way, so what then
    blocks publishing is the missing template itself."""
    template_id = values.template_asset_id
    if template_id is None and len(templates) > 1:
        raise _Refused(
            f"The flow has {len(templates)} Word templates: say which one the"
            " step fills with template_asset_id (templates).",
            code="flow_step_kind_values_invalid",
            templates=_listed_templates(templates),
        )
    if template_id is None and templates:
        template_id = UUID(next(iter(templates)))
    return values.model_copy(
        update={"template_asset_id": template_id, "bindings": values.bindings or {}}
    )


# What the answer to an addition says of the step when its details do not fit:
# each of fixed size, a Word step's template with its file name cut short.
_RECEIPT_STEP_FIELDS = (
    "step_order",
    "input_source",
    "input_type",
    "output_mode",
    "output_type",
    "review",
    "word_template",
)


def _least_receipt(
    step_id: UUID, step_order: int, hand_over: list[dict[str, Any]]
) -> dict[str, Any]:
    """The least add_step answers with: that the step was saved, its id, each
    step it took over from (id, order and changes, never the name) and where
    to read the step in full. add_step sizes it before it saves."""
    return {
        "saved": True,
        "step_id": str(step_id),
        "hand_over": [
            {key: value for key, value in step.items() if key != "name"}
            for step in hand_over
        ],
        "in_full": f'read_flow section="steps" steps=[{step_order}]',
    }


def _addition_receipt(
    added: Any, details: dict[str, Any], hand_over: list[dict[str, Any]]
) -> dict[str, Any]:
    """What add_step answers with, whole in one page: a change cannot be read
    on from an offset. That the step was saved, its id and each step it took
    over from (id, order and changes, all of fixed size; an addition hands
    over from one step at most) are always there. What is only shown gives
    way until the answer fits a page: the step's details as the overview
    gives them and the names of the steps it took over from, cut short; else
    the step in short, of fixed size, and where to read it in full; else
    neither the step in short nor the names (``_least_receipt``, which
    add_step has made sure the page carries)."""
    receipt = {
        "saved": True,
        "step_id": str(added.id),
        "step": details,
        "hand_over": hand_over,
    }
    least = _least_receipt(added.id, added.step_order, hand_over)
    short = {
        **receipt,
        "step": {key: details[key] for key in _RECEIPT_STEP_FIELDS if key in details},
        "in_full": least["in_full"],
    }
    return next(
        (shape for shape in (receipt, short) if _receipt_size(shape) <= _page_size()),
        least,
    )


_STEP_KINDS_NOTE = (
    "This judges the place and the flow's structure with each kind's own "
    "configuration. The values add_step is given (an upload, reads, a review, "
    "a format) and what the space and the organisation allow (models, "
    "security classification, the transcription service, the real address of "
    "an HTTP step) are checked when the step is saved."
)


@_tool(_READS)
async def read_step_kinds(
    ctx: Context, position: int | None = None, offset: int = 0
) -> CallToolResult:
    """Read which kinds of step may stand at a place of the draft: `position`
    (1 is first), after the last step when left out. For each kind: allowed,
    or the refusals (code and message) the save would give it there; the
    values it needs and may take; the output_type it gives; review true when
    a person reviews it; and hand_over, the saved steps (by their order after
    the addition) adding it there would also change. Allowed is not yet
    saved: see the note. Follow next_offset until it is null."""

    async def operation(container, chat, request):
        import asyncio

        from eneo.flows.api.flow_definition_access import (
            require_flow_current_definition_access,
        )
        from eneo.flows.application.flow_step_kinds import step_kind_answer
        from eneo.flows.enums import FlowOutputType

        flow = (
            await require_flow_current_definition_access(
                request, container, flow_id=chat.flow_id
            )
        ).flow
        places = len(flow.steps) + 1
        place = places if position is None else _index_at(position, places) + 1
        stored = await container.flow_service().get_flow_assistant_prompts(flow)
        # Each kind judges the whole draft; off the event loop as the
        # editor's own read does.
        answer = await asyncio.to_thread(
            step_kind_answer,
            flow,
            prompts={
                assistant_id: prompt.text for assistant_id, prompt in stored.items()
            },
            positions=[place],
            step_ids=[],
        )
        orders = {step.id: step.step_order for step in flow.steps}
        kinds: list[dict[str, Any]] = []
        for option in answer.insertions[0].options:
            if option.kind not in _CHAT_STEP_KINDS:
                continue
            configuration = option.change.configuration
            item: dict[str, Any] = {
                "kind": option.kind.value,
                "allowed": option.allowed,
            }
            if not option.allowed:
                item["refusals"] = [
                    {
                        "code": refusal.issue_code or refusal.code,
                        "message": refusal.message,
                    }
                    for refusal in option.refusals
                ]
            required, choices, optional = step_kind_value_names(option.kind)
            if required:
                item["needs"] = required
            if choices:
                item["exactly_one_of"] = choices
            if optional:
                item["may_take"] = optional
            item["gives"] = FlowOutputType(configuration["output_type"]).value
            if configuration["review_policy"] is not None:
                item["review"] = True
            if option.change.step_edits:
                item["hand_over"] = [
                    # Numbered as after the step is added before it.
                    {"step_order": orders[step_id] + 1, "changes": changes}
                    for step_id, changes in option.change.step_edits
                ]
            kinds.append(item)
        return page_result(
            {"position": place, "kinds": kinds, "note": _STEP_KINDS_NOTE},
            flow_id=chat.flow_id,
            offset=offset,
            revision=flow.draft_revision,
        )

    return await _call(ctx, operation)


@_tool(_EDITS_DRAFT)
async def move_step(
    ctx: Context, expected_revision: int, step_id: UUID, position: int
) -> CallToolResult:
    """Move a saved step to `position` (1 is first). Reads of moved steps
    follow them; a move that leaves a step before a step it reads is refused."""

    async def operation(container, chat, request):
        from eneo.flows.application.flow_authoring_operations import get_flow

        flow = await get_flow(chat.flow_id, request, container)
        previous = _saved_step(flow, step_id).step_order
        ids = [step.id for step in flow.steps if step.id != step_id]
        ids.insert(_index_at(position, len(ids) + 1), step_id)
        return await _save_order(
            container,
            chat,
            request,
            expected_revision,
            ids,
            target=step_id,
            previous=previous,
        )

    return await _call(ctx, operation, changes_draft=True)


@_tool(_EDITS_DRAFT)
async def remove_step(
    ctx: Context, expected_revision: int, step_id: UUID
) -> CallToolResult:
    """Remove a saved step and its managed assistant. Refused while another
    step still reads it: ask the user what that read should use instead
    rather than emptying it to get the removal through."""

    async def operation(container, chat, request):
        from eneo.flows.application.flow_authoring_operations import get_flow

        flow = await get_flow(chat.flow_id, request, container)
        previous = _saved_step(flow, step_id).step_order
        ids = [step.id for step in flow.steps if step.id != step_id]
        return await _save_order(
            container,
            chat,
            request,
            expected_revision,
            ids,
            target=step_id,
            previous=previous,
        )

    return await _call(ctx, operation, changes_draft=True)


def _index_at(position: int, places: int) -> int:
    if not 1 <= position <= places:
        raise BadRequestException(f"position must be between 1 and {places}.")
    return position - 1


async def _save_order(
    container, chat, request, expected_revision, ids, *, target: UUID, previous: int
) -> _DraftReceipt:
    from eneo.flows.api.flow_models import FlowEditorUpdateRequest
    from eneo.flows.application.flow_authoring_operations import apply_editor_update

    updated = await apply_editor_update(
        chat.flow_id,
        request,
        FlowEditorUpdateRequest.model_validate(
            {
                "expected_revision": expected_revision,
                "definition": {},
                "step_order": [{"step_id": str(step_id)} for step_id in ids],
            }
        ),
        container,
        audit_context=_CHAT_AUDIT,
    )
    receipt: dict[str, Any] = {
        "saved": True,
        "steps": [
            {"step_id": str(step.id), "step_order": step.step_order}
            for step in updated.steps
        ],
    }
    current = _saved_step(updated, target).step_order if target in ids else None
    if _receipt_size(receipt) > _page_size():
        receipt = {
            "saved": True,
            "step_id": str(target),
            "step_count": len(updated.steps),
            "changes_complete": False,
            "in_full": "read_flow gives the saved order.",
        }
        if current is not None:
            receipt["step_order"] = current
        else:
            receipt["removed"] = True
    return _DraftReceipt(
        expected_revision,
        updated.draft_revision,
        receipt,
        order_change=(previous, current),
    )


@_tool(_ACTS)
async def publish_flow(ctx: Context, expected_revision: int) -> CallToolResult:
    """Publish the current revision after the user explicitly requests
    publication. The person confirms it in the chat before it happens; a
    denied call published nothing, so do not repeat it unless asked again."""

    async def operation(container, chat, request):
        from eneo.flows.application.flow_authoring_operations import (
            publish_flow as publish,
        )

        flow = await publish(
            chat.flow_id, request, container, expected_revision=expected_revision
        )
        return page_result(
            {"published_version": flow.published_version},
            flow_id=chat.flow_id,
            revision=flow.draft_revision,
        )

    return await _call(
        ctx,
        operation,
        editing=True,
        stale_message=(
            "The draft changed. This call did not publish it. Tell the person "
            "to review the changed draft. Stop and wait for a new explicit request "
            "before calling publish_flow again."
        ),
    )


@_tool(_READS)
async def read_tool_options(ctx: Context, offset: int = 0) -> CallToolResult:
    """Read the MCP tools a tool step may call unattended, and why others are
    refused, with pagination. It says nothing about HTTP steps: http_get and
    http_post need no tool option; their destination is checked when
    the step is saved and run."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_tool_options_router import list_flow_tool_options

        options = await list_flow_tool_options(
            id=chat.flow_id, request=request, container=container
        )
        return page_result(
            options.model_dump(mode="json"), flow_id=chat.flow_id, offset=offset
        )

    return await _call(ctx, operation)


@_tool(_READS)
async def read_flow_suggestions(
    ctx: Context,
    include_runs: bool = False,
    offset: int = 0,
    continuation: str | None = None,
) -> CallToolResult:
    """Optimize for the same result. Start with the definition. Preview
    fix.writes. With agreement apply patches via apply_flow_suggestions
    (fingerprints and draft_revision). Other fixes need agreed edits.
    dismissed_count counts hidden findings.

    With trace access, include_runs audits recent finished runs with attempts.
    Cite runs.counted and runs.left_out. Aggregates only. A finding's
    run_count can span versions. step_changed_since compares the draft with
    the highest version included. estimated_usage_tokens_per_run can cover
    fewer runs than run_count. Never add overlapping estimates.
    Distinguish duplicate reads from measured overlap, relays, context
    pressure, fallback and oversized reasoning.
    deterministic_candidate means most of the step's output was its input
    copied: a step without a model is worth trying when the step's own part is
    not needed. Works in view mode. Follow next_offset with continuation
    and the same include_runs."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_suggestions_router import (
            read_flow_suggestions_answer,
        )
        from eneo.flows.flow_access_policy import (
            FlowApiAction,
            user_can_perform_flow_action,
        )

        runs = 0
        note = None
        if include_runs:
            if user_can_perform_flow_action(container.user(), FlowApiAction.TRACE_VIEW):
                runs = MCP_MEASURED_RUNS
            else:
                note = _NO_TRACE_NOTE
        suggestions = await read_flow_suggestions_answer(
            id=chat.flow_id, request=request, runs=runs, container=container
        )
        # Every page already carries the flow and revision in its envelope.
        value = suggestions.model_dump(
            mode="json", exclude={"flow_id", "draft_revision"}
        )
        if (sample := value.get("runs")) is not None:
            # The request limit says nothing about how many runs exist.
            # The analysis attributes usage, but never measures savings.
            value["runs"] = {
                "counted": sample["counted"],
                "left_out": sample["left_out"],
                "savings": "unknown",
            }
        for item in value["items"]:
            if item["dismissed"] is None:
                del item["dismissed"]
            impact = item["impact"]
            if (usage := impact.pop("tokens_per_run", None)) is not None:
                impact["estimated_usage_tokens_per_run"] = usage
            fix = item["fix"]
            patch = fix.pop("patch", None)
            if patch:
                fix["writes"] = _suggestion_writes(patch)
            # A secondary option may contain the entire replacement prompt too.
            removal = item["params"].pop("remove_patch", None)
            if removal:
                item["params"]["remove_writes"] = _suggestion_writes(removal)
        if note is not None:
            value["note"] = note
        # A dismissal or a new run can change the list at the same revision.
        return page_result(
            value,
            flow_id=chat.flow_id,
            offset=offset,
            revision=suggestions.draft_revision,
            bind_pages=True,
            continuation=continuation,
        )

    return await _call(ctx, operation)


def _suggestion_writes(patch: dict[str, Any]) -> list[dict[str, Any]]:
    """Preview targets. The server rebuilds the actual values on application."""
    writes: list[dict[str, Any]] = []
    for group, prefix in (("step_edits", ""), ("assistants", "assistant.")):
        for edit in patch.get(group, []):
            writes.append(
                {
                    "step_id": edit["step_id"],
                    "fields": [prefix + field for field in sorted(edit["changes"])],
                }
            )
    if patch.get("definition"):
        writes.append({"settings": sorted(patch["definition"])})
    if "step_order" in patch:
        writes.append(
            {"remaining_steps": [entry["step_id"] for entry in patch["step_order"]]}
        )
    return writes


# How many runs ``read_flow_suggestions`` measures with ``include_runs``.
MCP_MEASURED_RUNS = 10
_NO_TRACE_NOTE = (
    "Numbers from past runs were not read: they need the permission to view "
    "flow traces, which this user does not have. These suggestions are from "
    "the definition alone."
)


@_tool(_EDITS_DRAFT)
async def apply_flow_suggestions(
    ctx: Context, fingerprints: list[str], expected_revision: int
) -> CallToolResult:
    """Apply the fixes of suggestions read_flow_suggestions reported, after the
    user agreed to them: only suggestions whose fix.kind is patch, named by
    fingerprint, with the draft_revision of that answer. All of them are
    applied or none; one call for every fix the user agreed to. Refused with
    flow_suggestion_stale when the draft no longer has one of them (read the
    suggestions again) and flow_suggestion_not_patchable for any other fix
    kind: propose that change and make it with update_step. The result lists
    the fingerprints applied, those an earlier fix of the call resolved
    (skipped) and the new draft_revision."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_suggestion_apply_models import (
            FlowSuggestionsApplyRequest,
        )
        from eneo.flows.application.flow_suggestion_apply import (
            apply_flow_suggestions as apply,
        )

        body = FlowSuggestionsApplyRequest.model_validate(
            {"fingerprints": fingerprints, "expected_revision": expected_revision}
        )
        result = await apply(
            chat.flow_id,
            request,
            fingerprints=body.fingerprints,
            expected_revision=body.expected_revision,
            container=container,
        )
        return _SavedEdits(
            expected_revision,
            result.flow,
            {},
            fixes={"applied": list(result.applied), "skipped": list(result.skipped)},
        )

    return await _call(ctx, operation, changes_draft=True)


@_tool(_EDITS_DRAFT)
async def dismiss_flow_suggestion(
    ctx: Context, fingerprint: str, code: str
) -> CallToolResult:
    """Hide one suggestion read_flow_suggestions reported, named by its
    fingerprint and code, only when the user asks to hide or ignore that
    suggestion; never on your own judgement. The suggestion is then left out
    for everyone who edits this flow until a change to the draft changes
    what it is about. It changes nothing of the flow itself. A suggestion
    from the definition is refused with flow_suggestion_stale when the draft
    no longer has it (read the suggestions again). Dismissing one again
    changes nothing. Edit mode only."""

    async def operation(container, chat, request):
        from pydantic import TypeAdapter

        from eneo.flows.api.flow_suggestion_dismissal_models import (
            FlowSuggestionDismissalRequest,
            SuggestionFingerprint,
        )
        from eneo.flows.application.flow_suggestion_dismissals import (
            dismiss_flow_suggestion as dismiss,
        )

        body = FlowSuggestionDismissalRequest.model_validate({"code": code})
        dismissal = await dismiss(
            chat.flow_id,
            request,
            fingerprint=TypeAdapter(SuggestionFingerprint).validate_python(fingerprint),
            code=body.code,
            container=container,
        )
        return page_result(
            {
                "dismissed": True,
                "fingerprint": dismissal.fingerprint,
                "code": dismissal.code,
            },
            flow_id=chat.flow_id,
        )

    return await _call(ctx, operation, editing=True)


@_tool(_READS, closed=True)
async def check_run_json(
    ctx: Context,
    expected_flow_version: int,
    json_input: dict[str, Any] | list[Any] | None = None,
    structured_input: dict[str, Any] | list[Any] | None = None,
) -> CallToolResult:
    """Check a fictional example without starting a run. Use only if read_flow
    section="published_json" reports check_references=true for this publication.
    For each check_keys entry pass json_input for json or structured_input for
    structured. Checks known nested references only. This does not validate
    pasted syntax, business rules, files or form answers.
    An unavailable check does not mean the example is invalid."""

    async def operation(container, chat, request):
        from eneo.flows.api.flow_run_contract_models import FlowRunJsonCheckRequest
        from eneo.flows.api.flow_upload_router import check_published_json
        from eneo.flows.application.flow_run_input_requirements import JSON_KEYS
        from eneo.flows.flow_api_error_code import FlowApiErrorCode
        from eneo.flows.flow_api_exceptions import FlowBadRequestException

        values = {"json": json_input, "structured": structured_input}
        check = FlowRunJsonCheckRequest.model_validate(
            {
                "expected_flow_version": expected_flow_version,
                "input_payload_json": {
                    k: v for k, v in values.items() if v is not None
                },
            }
        )
        try:
            await check_published_json(
                flow_id=chat.flow_id,
                request=request,
                check=check,
                container=container,
                for_run_form=True,
            )
        except FlowBadRequestException as exc:
            key = (exc.context or {}).get("field_name")
            if (
                exc.code != FlowApiErrorCode.INPUT_REQUIRED_FIELD_MISSING
                or key not in JSON_KEYS
            ):
                raise
            # A missing reference is an answer to the check, not a tool failure.
            outcome = (
                f"Missing required value in {key}. Compare with read_flow "
                'section="published_json" for this version. '
                "If correcting the example, call check_run_json once on the correction "
                "before answering."
            )
        else:
            outcome = "Known nested JSON references resolved. No run started."
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=f"Published version {expected_flow_version}: {outcome}",
                )
            ]
        )

    return await _call(ctx, operation)


@_tool(_ACTS)
async def run_flow(
    ctx: Context,
    expected_flow_version: int,
    idempotency_key: str,
    inputs: dict[str, Any],
    step_inputs: dict[str, Any] | None = None,
) -> CallToolResult:
    """Start a published flow only when asked. Reuse idempotency_key after an
    uncertain response. The person confirms the run in the chat before it
    starts; a denied call started nothing, so do not repeat it unless asked
    again."""

    async def operation(container, flow, request):
        from fastapi import BackgroundTasks

        from eneo.flows.api.flow_models import FlowRunCreateRequest
        from eneo.flows.api.flow_run_lifecycle_router import create_flow_run

        body = FlowRunCreateRequest.model_validate(
            {
                "expected_flow_version": expected_flow_version,
                "input_payload_json": inputs,
                "step_inputs": step_inputs,
            }
        )
        tasks = BackgroundTasks()
        result = await create_flow_run(
            id=flow.id,
            request=request,
            run_in=body,
            background_tasks=tasks,
            idempotency_key=idempotency_key,
            container=container,
        )
        # The core has committed its run/outbox before this existing dispatch.
        # FastAPI normally drains these tasks after the response; MCP must do it.
        await tasks()
        return _runtime_result(result, flow_id=flow.id)

    return await _call_runtime(ctx, operation)


@_tool(_ACTS)
async def retry_run(ctx: Context, run_id: UUID, idempotency_key: str) -> CallToolResult:
    """Start a failed run again from its failed step, on the same flow version
    with the same inputs, keeping the steps that completed before it. Only
    after the person has agreed, and only for a transient error (the run's
    error is retryable); a setting error is fixed in the flow instead.
    Refused when the run did not fail, when its version is no longer
    published, or when no step completed before the failure. Reuse
    idempotency_key after an uncertain response: the same key returns the
    run it already started. The person confirms the retry in the chat first;
    a denied call started nothing."""

    async def operation(container, flow, request):
        from fastapi import BackgroundTasks
        from starlette.responses import Response

        from eneo.flows.api.flow_run_retry_router import (
            retry_flow_run_from_failed_step,
        )

        tasks = BackgroundTasks()
        result = await retry_flow_run_from_failed_step(
            id=flow.id,
            run_id=run_id,
            request=request,
            response=Response(),
            background_tasks=tasks,
            idempotency_key=idempotency_key,
            container=container,
        )
        # The core has committed the run before this dispatch; MCP drains
        # the tasks FastAPI would drain after the response.
        await tasks()
        page = _runtime_result(result, flow_id=flow.id)
        if not isinstance(result, Response):
            # The new run, for the chat's run card.
            page.structuredContent = {
                "flow_id": str(flow.id),
                "run_id": str(result.run.id),
                "source_run_id": str(result.source_run_id),
                "created": result.created,
            }
        return page

    return await _call_runtime(ctx, operation)


RunSection = Literal["summary", "all"]


@_tool(_READS)
async def read_run(
    ctx: Context,
    run_id: UUID,
    section: RunSection = "summary",
    offset: int = 0,
    continuation: str | None = None,
) -> CallToolResult:
    """Read a run of this flow. The summary (the default) gives the run's
    status, timing, tokens, error and result in short, and each step in one
    line: its status, duration, tokens, whether its prompt was cut, its
    long-material coverage, its diagnostics, its error and its review's
    outcome. draft_step_order is its current position by identity, null
    if gone. Follow next_offset with continuation for more summary pages.
    open_review names a pending review and whether editing is allowed.
    "all" pages the full run detail. Both reads are audited."""

    async def operation(container, flow, request):
        from starlette.responses import Response

        from eneo.flows.api.flow_run_lifecycle_router import get_flow_run

        result = await get_flow_run(
            id=flow.id, run_id=run_id, request=request, container=container
        )
        if section == "all" or isinstance(result, Response):
            return _runtime_result(result, flow_id=flow.id, offset=offset)
        from eneo.flows.api.flow_run_steps_router import (
            get_flow_graph,
            list_flow_run_steps,
        )
        from eneo.flows.application.flow_authoring_reads import run_summary
        from eneo.flows.flow_api_error_code import FlowApiErrorCode

        steps = await list_flow_run_steps(
            id=flow.id, run_id=run_id, request=request, container=container
        )
        # The graph and checkpoint reads run on the chat's session, which does
        # not begin a transaction by itself as a request's session does.
        async with container.session().begin():
            graph = await get_flow_graph(
                id=flow.id, request=request, run_id=run_id, container=container
            )
            checkpoints = await container.flow_run_review_checkpoint_repo().list_review_checkpoints_for_run(
                run_id=run_id, tenant_id=container.user().tenant_id
            )
            # A writer can commit between loading the draft header and its steps.
            current = await container.flow_repo().definition_version(
                flow_id=flow.id, tenant_id=container.user().tenant_id
            )
            if current != (flow.draft_revision, flow.published_version):
                return _refusal(
                    "The draft changed. Read the run summary again from offset 0.",
                    code=FlowApiErrorCode.STALE_REVISION.value,
                    current_revision=current[0],
                )
        labels = {
            node.step_order: node.label
            for node in graph.nodes
            if node.step_order is not None
        }
        draft_orders = {step.id: step.step_order for step in flow.steps}
        summary = run_summary(
            result,
            steps,
            labels,
            checkpoints,
            draft_orders=draft_orders,
        )
        return page_result(
            summary,
            flow_id=flow.id,
            revision=flow.draft_revision,
            offset=offset,
            bind_pages=True,
            continuation=continuation,
            page_metadata={
                "run_id": str(run_id),
                # A missing step can be on a later page.
                "missing_step_ids": [
                    str(step.step_id)
                    for step in steps
                    if step.step_id not in draft_orders
                ],
            },
        )

    return await _call_runtime(ctx, operation)


@_tool(_ACTS)
async def cancel_run(ctx: Context, run_id: UUID) -> CallToolResult:
    """Cancel a run of this flow only when the user asks to cancel it. The
    person confirms it in the chat first; a denied call cancelled nothing."""

    async def operation(container, flow, request):
        from eneo.flows.api.flow_run_lifecycle_router import cancel_flow_run

        return _runtime_result(
            await cancel_flow_run(
                id=flow.id, run_id=run_id, request=request, container=container
            ),
            flow_id=flow.id,
        )

    return await _call_runtime(ctx, operation)


@_tool(_READS)
async def read_review(ctx: Context, run_id: UUID, offset: int = 0) -> CallToolResult:
    """Read the active review and its revision before proposing a review decision."""

    async def operation(container, flow, request):
        from eneo.flows.api.flow_run_review_router import (
            get_active_flow_run_review_checkpoint,
        )

        result = await get_active_flow_run_review_checkpoint(
            id=flow.id, run_id=run_id, request=request, container=container
        )
        return _runtime_result(result, flow_id=flow.id, offset=offset)

    return await _call_runtime(ctx, operation)


@_tool(_ACTS)
async def review_run(
    ctx: Context,
    run_id: UUID,
    checkpoint_id: UUID,
    expected_checkpoint_revision: int,
    action: Literal["approve", "reject", "edit", "resume", "approve_and_continue"],
    changes: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> CallToolResult:
    """Apply an explicitly requested review action using the current
    checkpoint revision. changes holds edited_value or rejection reason. The
    person confirms the decision in the chat first; a denied call decided
    nothing."""

    async def operation(container, flow, request):
        from fastapi import BackgroundTasks

        from eneo.flows.api import flow_run_review_router as review
        from eneo.flows.api.flow_models import (
            FlowRunReviewCheckpointApproveRequest,
            FlowRunReviewCheckpointEditRequest,
            FlowRunReviewCheckpointRejectRequest,
            FlowRunReviewCheckpointResumeRequest,
        )

        requests = {
            "approve": FlowRunReviewCheckpointApproveRequest,
            "reject": FlowRunReviewCheckpointRejectRequest,
            "edit": FlowRunReviewCheckpointEditRequest,
            "resume": FlowRunReviewCheckpointResumeRequest,
            "approve_and_continue": FlowRunReviewCheckpointApproveRequest,
        }
        handlers = {
            "approve": review.approve_flow_run_review_checkpoint,
            "reject": review.reject_flow_run_review_checkpoint,
            "edit": review.edit_flow_run_review_checkpoint,
            "resume": review.resume_flow_run_review_checkpoint,
            "approve_and_continue": review.approve_and_continue_flow_run_review_checkpoint,
        }
        body = requests[action].model_validate(
            {
                **(changes or {}),
                "expected_checkpoint_revision": expected_checkpoint_revision,
            }
        )
        kwargs: dict[str, Any] = dict(
            id=flow.id,
            run_id=run_id,
            checkpoint_id=checkpoint_id,
            request=request,
            review_in=body,
            container=container,
        )
        tasks = BackgroundTasks()
        if action in {"resume", "approve_and_continue"}:
            if not idempotency_key:
                raise BadRequestException(
                    "A stable idempotency_key is required when resuming a run."
                )
            kwargs.update(background_tasks=tasks, idempotency_key=idempotency_key)
        result = await handlers[action](**kwargs)
        await tasks()
        return _runtime_result(result, flow_id=flow.id)

    return await _call_runtime(ctx, operation)


@with_config(ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True))
class SketchStep(TypedDict):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    sources: Annotated[list[int], Field(min_length=1, max_length=20)]
    purpose: Annotated[
        str,
        Field(
            min_length=1,
            max_length=120,
            description="One short action, about 10 words.",
        ),
    ]
    review: NotRequired[
        Annotated[
            bool,
            Field(
                description=(
                    "Omit unless the user or flow requires a pause for human review "
                    "of this result. A handoff alone does not require review."
                )
            ),
        ]
    ]


_Sketch = Annotated[list[SketchStep], Field(min_length=1, max_length=20)]
_SKETCH = TypeAdapter(_Sketch)
# Keep display checks out of the model's JSON schema. The web client also
# checks saved results before rendering them (flow-sketch.ts).
_SKETCH_NAME = TypeAdapter(
    Annotated[
        str,
        Field(
            pattern=r"^[[\p{L}\p{M}\p{N} ,()'’-]--\p{Default_Ignorable_Code_Point}]+$"
        ),
    ]
)
# A purpose is a sentence, not a node identifier. Preserve punctuation in
# prose, rejecting markup, address delimiters and invisible characters.
_SKETCH_PURPOSE = TypeAdapter(
    Annotated[
        str,
        Field(
            pattern=r"^[[\p{L}\p{M}\p{N}\p{P} +]--[\p{Default_Ignorable_Code_Point}/\\@*_#\x60]]+$"
        ),
    ]
)
# Assistant aliases may be all letters. Other prefixed IDs contain a digit,
# unlike ordinary hyphenated words. Keep in sync with flow-sketch.ts.
_SKETCH_ID = re.compile(
    r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-f0-9]{16,}"
    r"|\b(?:s\d+|assistant-[a-z0-9-]+|(?:step|flow|tool|model)-[a-z-]*\d[a-z0-9-]*)\b",
    re.ASCII | re.IGNORECASE,
)


def _sketch_validation_message(exc: ValidationError) -> str:
    # Only expose known fields and their length limits, never submitted values.
    limits = []
    for error in exc.errors(include_input=False, include_context=False):
        if error["type"] != "string_too_long":
            continue
        match error["loc"]:
            case (int() as index, ("name" | "purpose") as field):
                limits.append(f"Step {index + 1}, {field}: {error['msg']}.")
    messages = limits[:MAX_LISTED]
    if len(messages) < exc.error_count():
        messages.append(
            "Use 1–20 steps with name (1–64 chars), sources (integer list), "
            "purpose (1–120 chars) and optional review (boolean)."
        )
    return " ".join(messages)


@_tool(_READS, closed=True)
async def sketch_flow(
    ctx: Context,
    steps: Annotated[list[dict[str, Any]], WithJsonSchema(_closed_schema(_Sketch))],
) -> CallToolResult:
    """Show an interactive unsaved workflow proposal when asked for a sketch,
    preview or flowchart. Never edit or run in the same turn. Ordered steps:
    sources are 0 for input or earlier step numbers starting at 1 (50 links total).
    Use unique short names. Set review=true on the result a person must
    check or edit, e.g. extract (review=true) then PDF. Omit steps just for
    entering input or confirming that result. Use one step for sections of
    one text. Show what is ready to share without assuming delivery.
    No personal data, IDs, links or secrets."""

    async def operation(container, chat, request):
        try:
            proposal = _SKETCH.validate_python(steps, strict=True)
        except ValidationError as exc:
            raise BadRequestException(_sketch_validation_message(exc)) from None
        names: set[str] = set()
        links = 0
        for number, step in enumerate(proposal, 1):
            name, purpose = step["name"], step["purpose"]
            key = " ".join(unicodedata.normalize("NFC", name).casefold().split())
            if key in names:
                raise BadRequestException(f"Step {number}: use a unique step name.")
            for label, text, validator in (
                ("name", name, _SKETCH_NAME),
                ("purpose", purpose, _SKETCH_PURPOSE),
            ):
                try:
                    validator.validate_python(text)
                except ValidationError:
                    raise BadRequestException(
                        f"Step {number}: use simple words in {label}, without links or markup."
                    ) from None
                if not text[0].isalnum() or _SKETCH_ID.search(text):
                    raise BadRequestException(
                        f"Step {number}: start {label} with a letter or digit and omit IDs."
                    )
            names.add(key)
            sources = step["sources"]
            links += len(sources)
            if (
                len(set(sources)) != len(sources)
                or min(sources) < 0
                or max(sources) >= number
            ):
                raise BadRequestException(
                    f"Step {number}: use each source once, 0 for input or an earlier step number."
                )
        if links > 50:
            raise BadRequestException("Use at most 50 source links in one sketch.")
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        "Sketch created. Nothing saved. Do not list the steps again. "
                        "Briefly explain the outcome and any assumptions about review or handoff."
                    ),
                )
            ],
            structuredContent={"steps": proposal},
        )

    return await _call(ctx, operation)


async def build_flows_mcp_server(
    *,
    token: str,
    tenant_id: UUID,
    binding: AuthoringChatBinding,
    sketch_enabled: bool = False,
):
    """Offer tools for this turn's flow state. Each call still checks live access."""
    excluded = set() if binding.editing else set(EDIT_MODE_TOOLS)
    if not sketch_enabled:
        excluded.add("sketch_flow")
    # The model can request read_flow and run_flow together, before it sees
    # the read result. Give it the authorized version in the initial offer.
    suffixes = {}
    if binding.published_version is None:
        excluded.add("check_run_json")
    if binding.published_version is not None:
        suffixes["check_run_json"] = suffixes["run_flow"] = (
            f"\nCurrent publication: use expected_flow_version={binding.published_version}. "
            "Ignore versions from earlier messages or runs."
        )
    elif binding.editing:
        suffixes["run_flow"] = (
            "\nUnpublished. No test run or run form exists for a draft. Only run "
            "in a separate round after publish_flow succeeds this turn. Use its "
            "returned published_version for expected_flow_version."
        )
    else:
        excluded.add("run_flow")
    return await build_ephemeral_server(
        mcp,
        name=FLOWS_SERVER_NAME,
        description="Configure the flow bound to this chat.",
        token=token,
        tenant_id=tenant_id,
        exclude_tools=excluded,
        tool_description_suffixes=suffixes,
        # Saved endpoints must outlive the chat. Runs take file IDs via the
        # run contract, never a temporary conversation download link.
        accepts_conversation_files=False,
    )
