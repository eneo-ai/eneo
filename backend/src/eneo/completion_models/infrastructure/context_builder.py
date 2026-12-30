import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from enum import Flag, auto
from typing import (
    Any,
    Collection,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    cast,
)
from uuid import UUID

from typing_extensions import override

from eneo.ai_models.completion_models.completion_model import (
    Context,
    FunctionDefinition,
    Message,
    MessageToolCall,
    function_definition_to_tool,
)
from eneo.completion_models.domain.ambient_context import AmbientContext
from eneo.completion_models.domain.skill_activation import (
    SKILL_ACTIVATION_TOOL_NAME,
)
from eneo.completion_models.infrastructure.message_payload import (
    build_turn_messages,
    countable_messages,
)
from eneo.completion_models.infrastructure.static_prompts import (
    ATTACHED_FILE_REFERENCES_INSTRUCTION,
    HALLUCINATION_GUARD,
    LEFT_OUT_FILES_NOTE,
    LEFT_OUT_NOTE,
    LEFT_OUT_PICTURES_NOTE,
    SHOW_REFERENCES_PROMPT,
    TOOL_DELIVERABLE_INSTRUCTION,
    TOOL_NAMING_INSTRUCTION,
    TRANSCRIPTION_PROMPT,
    TURN_TIME_INSTRUCTION,
    UNANSWERED_NOTE,
)
from eneo.completion_models.infrastructure.table_selection import parse_table_selection
from eneo.files.file_models import File, FileType
from eneo.files.model_file_references import file_handle, model_file_references
from eneo.info_blobs.info_blob import SourceMetadataEntry
from eneo.info_blobs.source_metadata import format_source_metadata_lines
from eneo.questions.question import Question, ToolCallInfo
from eneo.sessions.session import SessionInDB
from eneo.tokens.token_utils import (
    count_image_tokens_from_blob,
    count_message_tokens,
    count_tokens,
    count_tool_tokens,
)

logger = logging.getLogger(__name__)


class Refusal(Flag):
    """What the provider has refused a turn for so far, when a new context is
    built for it. Both can happen, one after the other."""

    NONE = 0
    TOO_LONG = auto()
    # What the request says or holds: a content filter, a picture of a kind the
    # model does not take. Providers seldom tell which part of it.
    OTHER = auto()


class _Limits(NamedTuple):
    """How many tokens the texts of a stored turn share when it is sent again.

    A note stands in for each one that has no room. None is no limit, and 0
    leaves every one of them out.
    """

    # The question, its files and what the tools were asked.
    asked: int | None = None
    # What the tools returned.
    returned: int | None = None
    # Whether the files that came with the question are named, or only mentioned.
    names_files: bool = True


# In the outline of a turn, and in the gist of it. What a person types is seldom
# longer than the first. Documents, pasted pages and what tools looked up are.
_OUTLINE_TOKENS = 500
_GIST_TOKENS = 100


class _Room:
    """Takes texts for as long as they fit together, see `_Limits`."""

    def __init__(self, tokens: int | None, model_name: str) -> None:
        super().__init__()
        self._left = tokens
        self._closed = tokens == 0
        self._model_name = model_name

    def takes(self, text: str, instead: str = LEFT_OUT_NOTE) -> bool:
        """Whether the text fits next to the earlier ones, and so takes its part.

        What is no longer than what would be told ``instead`` always does, so
        that a turn never gets longer when something is left out of it.
        """
        if self._left is None or not text:
            return True
        if self._closed:
            return False
        tokens = count_tokens(text, self._model_name)
        if tokens > max(self._left, count_tokens(instead, self._model_name)):
            return False
        self._left -= tokens
        return True

    def shown(self, text: str, instead: str = LEFT_OUT_NOTE) -> str:
        return text if self.takes(text, instead) else instead


def replayable_tool_call_id(step: ToolCallInfo) -> str | None:
    # Skill activations are rebuilt from the turn's own runtime.
    if step.result is None or step.mcp_tool_name == SKILL_ACTIVATION_TOOL_NAME:
        return None
    return step.tool_call_id or None


def history_may_contain_uploads(history: Sequence[Question]) -> bool:
    """A model can quote an upload or a replayable tool result without a file handle."""
    return any(
        turn.files
        or any(
            step.upload_free_reference_ids is None
            and replayable_tool_call_id(step) is not None
            for step in turn.tool_calls or ()
        )
        for turn in history
    )


def _replayable_tool_calls(
    tool_calls: Optional[list[ToolCallInfo]],
    file_reference_urls: Optional[dict[UUID, str]],
    generated_files: Sequence[File],
    asked: _Room,
    returned: _Room,
) -> list[MessageToolCall]:
    """Filter persisted tool calls down to those that can be replayed to the LLM.

    Replayable means the call has a stable id to pair with a result and a
    concrete result payload. Denied calls are included — the result there is
    the denial JSON, which lets the model see both the attempted invocation and
    that the user refused it. Pending calls and legacy rows persisted before
    `result` was captured have no payload and fall back to text-only replay.

    The emitted `tool_name` is the prefixed MCP identifier (what the LLM sees
    on the current turn's tool registration) — we prefer `mcp_tool_name` and
    fall back to the split `tool_name` for legacy rows that predate this field.

    Images the call generated are named in `result` only by placeholder. When
    an authorized reference exists for one, its stable handle is appended
    here so the model can hand the image back
    to an image tool on a later turn.

    `generated_files` are the turn's generated files, among which a reader may
    have saved versions of a document the call made; the newest such version
    is named as current so the model revises the reader's text, not its own.
    """
    if not tool_calls:
        return []
    tool_made = {
        file_id for tc in tool_calls for file_id in (tc.generated_file_ids or [])
    }
    revisions = current_user_revisions(tool_made, generated_files)
    replayable: list[MessageToolCall] = []
    for tc in tool_calls:
        call_id = replayable_tool_call_id(tc)
        if call_id is None:
            continue
        # Legacy URLs become credential-free handles on replay, too.
        arguments = model_file_references(tc.arguments, file_reference_urls or {})
        if not asked.takes(json.dumps(arguments)):
            arguments = None
        replayable.append(
            MessageToolCall(
                tool_call_id=call_id,
                tool_name=tc.mcp_tool_name or tc.tool_name,
                arguments=cast("dict[str, object] | None", arguments),
                result=_with_generated_image_references(
                    tc, file_reference_urls, revisions, returned
                ),
            )
        )
    return replayable


def current_user_revisions(
    tool_generated_ids: Collection[UUID], generated_files: Sequence[File]
) -> dict[UUID, UUID]:
    """For each file a tool made this turn, the newest version a reader saved of it.

    A reader's version is a generated file of the turn that revises another
    and that no tool call produced. Versions chain (a version of a version);
    the head, revised by no other version, is current. Only files that have a
    current version other than themselves are returned. Cycles cannot be made
    through the API but are guarded against anyway.
    """
    tool_made = set(tool_generated_ids)
    next_version: dict[UUID, UUID] = {}
    created: dict[UUID, Any] = {}
    for file in generated_files:
        if file.revises_file_id is None or file.id in tool_made:
            continue
        # Two versions of the same base: the later save is the one kept.
        earlier = next_version.get(file.revises_file_id)
        if earlier is not None and created[earlier] >= file.created_at:
            continue
        next_version[file.revises_file_id] = file.id
        created[file.id] = file.created_at
    current: dict[UUID, UUID] = {}
    for root in tool_made:
        head = root
        seen = {root}
        while (
            following := next_version.get(head)
        ) is not None and following not in seen:
            seen.add(following)
            head = following
        if head != root:
            current[root] = head
    return current


def _outcome(call: ToolCallInfo) -> str:
    """What is told of a call whose result is left out: how it went.

    Without it the model could take the call for done, do the same thing twice,
    or ask again for what the reader has said no to.
    """
    status = call.result_status or ("denied" if call.approved is False else None)
    if status is None:
        return LEFT_OUT_NOTE
    return json.dumps({"status": status, "result": LEFT_OUT_NOTE})


_GENERATED_PLACEHOLDER = re.compile(r"\[(Image|File) (\d+) \(")


def _with_generated_image_references(
    tc: ToolCallInfo,
    file_reference_urls: Optional[dict[UUID, str]],
    revisions: Mapping[UUID, UUID],
    returned: _Room,
) -> str:
    """The persisted result plus one reference line per generated file.

    Labels follow the "[Image N ...]" and "[File N ...]" placeholders the
    result already carries: they appear in the order the files were persisted
    for this call, so the n-th placeholder names the n-th generated file. A
    file a reader has since edited gets a second line naming the current
    version, so a later revision starts from the reader's text. The lines are
    the same when there is no room for the result itself.
    """
    persisted = model_file_references(tc.result or "", file_reference_urls or {})
    result = returned.shown(persisted, instead=_outcome(tc))
    if not tc.generated_file_ids or not file_reference_urls:
        return result
    labels = [
        f"{kind} {number}" for kind, number in _GENERATED_PLACEHOLDER.findall(persisted)
    ]

    def label(position: int) -> str:
        # Results persisted before documents existed carry image placeholders
        # only, which the list covers; fall back to the old numbering anyway.
        return labels[position] if position < len(labels) else f"Image {position + 1}"

    lines: list[str] = []
    for position, file_id in enumerate(tc.generated_file_ids):
        if file_id not in file_reference_urls:
            continue
        lines.append(f"File reference for {label(position)}: {file_handle(file_id)}")
        current = revisions.get(file_id)
        if current is not None and current in file_reference_urls:
            lines.append(
                f"User-edited revision of {label(position)} (current version): "
                f"{file_handle(current)}"
            )
    if not lines:
        return result
    return "\n".join([result, *lines]) if result else "\n".join(lines)


def _image_files_tokens(images: list[File], model_name: str) -> int:
    """Image cost depends on pixel dimensions alone — price straight from the
    stored blobs instead of building base64 payloads just to count them."""
    return sum(count_image_tokens_from_blob(image.blob, model_name) for image in images)


def count_attachment_tokens(
    text_files: list[File], image_files: list[File], model_name: str = ""
) -> int:
    """Tokens a set of attachments adds to a request.

    Text files are inlined into the user message; image files ride along as
    image_url blocks priced by the provider's image-token formula.
    """
    text = build_files_string(text_files, model_name=model_name)
    return count_tokens(text, model_name) + _image_files_tokens(image_files, model_name)


def _with_last_line(text: str, line: str) -> str:
    return f"{text}\n\n{line}" if text else line


def _turn_days(session: Optional[SessionInDB], ambient: AmbientContext) -> list[date]:
    """The local day each stored turn was sent, oldest first.

    A turn stored without a time takes the day of the turn before it, or today
    when it is the first.
    """
    days: list[date] = []
    day = ambient.today
    for turn in session.questions if session is not None else []:
        if turn.created_at is not None:
            day = ambient.local_date(turn.created_at)
        days.append(day)
    return days


def _is_unanswered(turn: Question) -> bool:
    """The provider refused the question or failed, or the reader stopped the
    answer before its first word."""
    return not turn.answer and not turn.generated_files


def _ways_to_replay(turn: Question, refused: Refusal) -> list[_Limits]:
    """How a stored turn can be sent again, in the order to try until it fits.

    Each leaves out more than the one before it.
    """
    unanswered = _is_unanswered(turn)
    unwanted = Refusal.OTHER in refused

    def limits(tokens: int | None, *, names_files: bool = True) -> _Limits:
        # The provider took what was asked in a turn that has an answer. What a
        # tool returned can still have ended that answer: the turn does not tell.
        return _Limits(
            asked=0 if unwanted and unanswered else tokens,
            returned=0 if unwanted else tokens,
            names_files=names_files,
        )

    if Refusal.TOO_LONG not in refused:
        return [limits(None)]
    # Whatever came with a question, it must not stop the next one.
    shortened = [limits(_OUTLINE_TOKENS), limits(_GIST_TOKENS, names_files=False)]
    return shortened if unanswered else [limits(None), *shortened]


def _turn_tokens(
    question: str,
    answer: str | None,
    images: list[File],
    tool_calls: list[MessageToolCall],
    model_name: str,
) -> int:
    """Count one Q&A turn in the same shape the adapter replays it."""
    turn = build_turn_messages(
        question=question, answer=answer, images=[], tool_calls=tool_calls
    )
    return count_message_tokens(
        countable_messages(turn), model_name
    ) + _image_files_tokens(images, model_name)


# Share of the context window reserved for knowledge chunks in inject mode
# (history is capped to the remainder). Inject mode is the legacy path and the
# fallback for models without tool calling; tool mode retrieves on demand and
# enforces the same share as an aggregate admission cap on tool results
# (see _ToolResultBudget in the tenant model adapter).
MIN_PERCENTAGE_KNOWLEDGE = 0.5


class _InfoBlobChunkLike(Protocol):
    text: str
    chunk_no: int
    info_blob_id: UUID
    info_blob_title: str | None

    @property
    def info_blob_source_metadata(self) -> Sequence[SourceMetadataEntry]: ...


class _InformationChunkLike(Protocol):
    id: UUID
    title: str
    content: str

    @property
    def source_metadata(self) -> Sequence[SourceMetadataEntry]: ...


def _source_header(
    title: str | None, source_id: UUID, source_metadata: Sequence[SourceMetadataEntry]
) -> str:
    """The attribution line(s) a source carries in the prompt.

    Source properties follow the title so the model can tell a policy from a
    meeting note and say so, in the same words retrieval matched on and the
    reference UI shows.
    """
    header = "source_title: {}, source_id: {}".format(title, str(source_id)[:8])
    properties = format_source_metadata_lines(source_metadata)
    if properties:
        header += "\nsource_properties: " + "; ".join(properties)
    return header


USER_FILES_PREAMBLE = (
    "Below are files uploaded by the user. "
    "You should act like you can see the files themselves, "
    "and not reveal the specific formatting "
    "you see below:"
)
ASSISTANT_FILES_PREAMBLE = (
    "Below are files attached to this assistant by its author. "
    "You should act like you can see the files themselves, "
    "and not reveal the specific formatting "
    "you see below:"
)


def build_files_string(
    files: list[File], model_name: str = "", preamble: str = USER_FILES_PREAMBLE
) -> str:
    if not files:
        return ""

    blocks: list[str] = []
    for file in files:
        header = f"FILE: {file.name}"
        if file.mimetype:
            header = f"{header} ({file.mimetype})"
        # Sent whole, never silently truncated: attachments that don't fit the
        # model's window are rejected up front (see attachment_token_ceiling).
        blocks.append(f"{header}\n{file.text or ''}")

    files_string = "\n\n---\n\n".join(blocks)
    return f"{preamble}\n\n{files_string}"


def _file_reference_entries(
    files: list[File], file_reference_urls: dict[UUID, str]
) -> list[str]:
    return [
        json.dumps(
            {
                "kind": "image" if file.file_type == FileType.IMAGE else "document",
                "filename": file.name,
                "mimetype": file.mimetype,
                "size_bytes": file.size,
                "file_ref": file_handle(file.id),
            }
        )
        for file in files
        if file.id in file_reference_urls
    ]


def build_assistant_file_references_string(
    files: list[File], file_reference_urls: dict[UUID, str]
) -> str:
    """Reference entries for persistent attachments marked "open with tool".

    Rendered on the current user message (never the system prompt: the signed
    urls change every request and would defeat prompt caching there) with a
    preamble that tells the model these are the author's standing files, not
    something the user just uploaded. Behavioral rules live in
    ATTACHED_FILE_REFERENCES_INSTRUCTION.
    """
    entries = _file_reference_entries(files, file_reference_urls)
    if not entries:
        return ""
    references = "\n".join(entries)
    return (
        "Files attached to this assistant by its author (one JSON entry per "
        "file). They are available on every turn of this conversation, not "
        "only when the user mentions them. Their raw bytes are NOT in this "
        'prompt; each "url" is a signed file reference for tools that accept '
        "a URL input.\n\n"
        f"{references}"
    )


def build_file_references_string(
    files: list[File], file_reference_urls: dict[UUID, str]
) -> str:
    """Surface credential-free handles for attached files to the model.

    The proxy resolves these into URLs for whichever MCP tool consumes them. Only files present in
    ``file_reference_urls`` (those with a durably stored original) get an
    entry; the rest keep relying on the inlined text from
    ``build_files_string``.
    """
    entries = _file_reference_entries(files, file_reference_urls)
    if not entries:
        return ""

    references = "\n".join(entries)
    # Mechanics only: the behavioral rules (never judge readability from the
    # reference, never ask for re-upload, read_file as fallback, images go to image
    # tools) live in ATTACHED_FILE_REFERENCES_INSTRUCTION, stated once in the
    # system prompt. This block repeats per message with referenced files,
    # history included.
    return (
        "Files in this message (one JSON entry per file). Their raw bytes are "
        "NOT in this prompt; pass file_ref in the tool's URL input. "
        "Eneo resolves it before execution; do not construct URLs or tokens.\n\n"
        f"{references}"
    )


@dataclass
class ChunkGrouping:
    id: UUID
    title: str
    start_chunk: int
    end_chunk: int
    content: str
    chunk_count: int
    relevance_score: float = 0.0
    source_metadata: list[SourceMetadataEntry] = field(
        default_factory=list[SourceMetadataEntry]
    )


class _Prompt:
    def __init__(
        self,
        version: int = 1,
        model_name: str = "",
        has_tools: bool = False,
        has_file_references: bool = False,
        date_line: str | None = None,
        turn_times: bool = False,
    ):
        super().__init__()
        self.prompt: str | None = None
        self.date_line: str | None = date_line
        self.turn_times: bool = turn_times
        self.knowledge: str | None = None
        self.knowledge_catalog: str | None = None
        self.attachments: str | None = None
        self._knowledge_tokens: int = 0
        self.version: int = version
        self.model_name: str = model_name
        self.has_tools: bool = has_tools
        self.has_file_references: bool = has_file_references

    @override
    def __str__(self):
        components: list[str] = []

        if self.prompt:
            components.append(self.prompt)

        # Tools are advertised on this request, so teach the model how to name
        # them before it composes an answer. Grouped with the other instructions
        # ahead of the data blocks below.
        if self.has_tools:
            components.append(TOOL_NAMING_INSTRUCTION)
            components.append(TOOL_DELIVERABLE_INSTRUCTION)

        # Attached-file reference entries render in the messages; state the
        # tool-arbitration rule once here instead of per message. Meaningless
        # without tools to pass a url to, hence the has_tools gate.
        if self.has_file_references and self.has_tools:
            components.append(ATTACHED_FILE_REFERENCES_INSTRUCTION)

        # The times themselves ride on the user messages; this only explains
        # the line that carries them.
        if self.turn_times:
            components.append(TURN_TIME_INSTRUCTION)

        # Last of the instructions and ahead of the data blocks: it changes
        # once a day, so the text before it stays byte-identical across days.
        if self.date_line:
            components.append(self.date_line)

        # Add references prompt if knowledge exists, but only for version 2
        if self.knowledge and self.version == 2:
            components.append(SHOW_REFERENCES_PROMPT)

        # Add hallucination guard for version 1 knowledge
        if self.knowledge and self.version == 1:
            components.append(HALLUCINATION_GUARD)

        if self.knowledge:
            components.append(self.knowledge)

        if self.knowledge_catalog:
            components.append(self.knowledge_catalog)

        if self.attachments:
            components.append(self.attachments)

        return "\n\n".join(components)

    @staticmethod
    def _common_overlap(text1: str, text2: str) -> int:
        # Cache the text lengths to prevent multiple calls.
        text1_length = len(text1)
        text2_length = len(text2)
        # Eliminate the null case.
        if text1_length == 0 or text2_length == 0:
            return 0
        # Truncate the longer string.
        if text1_length > text2_length:
            text1 = text1[-text2_length:]
        elif text1_length < text2_length:
            text2 = text2[:text1_length]
        # Quick check for the worst case.
        if text1 == text2:
            return min(text1_length, text2_length)

        # Start by looking for a single character match
        # and increase length until no match is found.
        best = 0
        length = 1
        while True:
            pattern = text1[-length:]
            found = text2.find(pattern)
            if found == -1:
                return best
            length += found
            if text1[-length:] == text2[:length]:
                best = length
                length += 1

    def _join_overlapping_text(self, chunks: list[_InfoBlobChunkLike]) -> str:
        if not chunks:
            return ""

        result_string = chunks[0].text

        for i in range(1, len(chunks)):
            prev_chunk = chunks[i - 1].text
            current_chunk = chunks[i].text

            overlap = self._common_overlap(prev_chunk, current_chunk)

            result_string = f"{result_string}{current_chunk[overlap:]}"

        return result_string

    def _reconstruct_and_order_chunks(
        self,
        chunks: list[_InfoBlobChunkLike],
        max_tokens: int,
    ) -> str:
        selected: list[_InfoBlobChunkLike] = []
        chunk_numbers: dict[UUID, set[int]] = {}
        header_tokens: dict[UUID, int] = {}
        estimated_tokens = 0
        overflow_rendered = False
        for chunk in chunks:
            numbers = chunk_numbers.setdefault(chunk.info_blob_id, set())
            if chunk.info_blob_id not in header_tokens:
                header = (
                    _source_header(
                        chunk.info_blob_title,
                        chunk.info_blob_id,
                        chunk.info_blob_source_metadata,
                    )
                    if self.version == 2
                    else ""
                )
                header_tokens[chunk.info_blob_id] = count_tokens(
                    f'"""{header}\n"""\n', self.model_name
                )
            # Adding a chunk creates a group, extends one, or joins two.
            # Repeated chunk numbers split a coherent group in the renderer.
            group_delta = (
                1
                if chunk.chunk_no in numbers
                else 1
                - int(chunk.chunk_no - 1 in numbers)
                - int(chunk.chunk_no + 1 in numbers)
            )
            candidate_tokens = (
                estimated_tokens
                + count_tokens(chunk.text, self.model_name)
                + group_delta * header_tokens[chunk.info_blob_id]
            )
            if candidate_tokens > max_tokens:
                # Summing chunk bodies is conservative when they overlap. Only
                # render at the boundary, rather than tokenizing every prefix
                # of a potentially very large retrieval candidate set. A chunk
                # that does not fit is left out and the loop goes on, because
                # a cheaper chunk further down the ranking may still fit. Once
                # a rendering has shown an overflow, that verdict holds until
                # the selection changes: later rejections come from the
                # estimate alone, so the list is never rendered once per
                # rejected chunk, and an accepted chunk reopens the boundary
                # check, so overlap and shared headers keep being credited.
                if overflow_rendered:
                    continue
                candidate = self._render_reconstructed_chunks([*selected, chunk])
                candidate_tokens = count_tokens(candidate, self.model_name)
                if candidate_tokens > max_tokens:
                    overflow_rendered = True
                    continue
            selected.append(chunk)
            numbers.add(chunk.chunk_no)
            estimated_tokens = candidate_tokens
            overflow_rendered = False

        # Tokenization at joined boundaries can differ from the running sum.
        # The stored cost and final admission always use the actual rendering.
        while selected:
            rendered = self._render_reconstructed_chunks(selected)
            used_tokens = count_tokens(rendered, self.model_name)
            if used_tokens <= max_tokens:
                self._knowledge_tokens = used_tokens
                return rendered
            selected.pop()
        self._knowledge_tokens = 0
        return ""

    def _render_reconstructed_chunks(self, chunks: list[_InfoBlobChunkLike]) -> str:
        # Create a dictionary to store chunk indices
        chunk_indices = {id(chunk): i for i, chunk in enumerate(chunks)}

        # Group chunks by info_blob
        chunks_by_info_blob: dict[UUID, list[_InfoBlobChunkLike]] = {}
        for chunk in chunks:
            if chunks_by_info_blob.get(chunk.info_blob_id) is None:
                chunks_by_info_blob[chunk.info_blob_id] = []
            chunks_by_info_blob[chunk.info_blob_id].append(chunk)

        # Process each document
        chunk_groupings: list[ChunkGrouping] = []
        grouping_scores: defaultdict[int, float] = defaultdict(float)

        for doc_id, doc_chunks in chunks_by_info_blob.items():
            # Sort chunks by their order in the original document
            doc_chunks.sort(key=lambda x: x.chunk_no)

            # Group coherent chunks
            coherent_groups: list[list[_InfoBlobChunkLike]] = []
            current_group: list[_InfoBlobChunkLike] = [doc_chunks[0]]

            for i in range(1, len(doc_chunks)):
                if doc_chunks[i].chunk_no == current_group[-1].chunk_no + 1:
                    current_group.append(doc_chunks[i])
                else:
                    coherent_groups.append(current_group)
                    current_group = [doc_chunks[i]]

            coherent_groups.append(current_group)

            # Process each coherent group as a separate document
            for group in coherent_groups:
                full_text = self._join_overlapping_text(group)

                chunk_grouping = ChunkGrouping(
                    id=doc_id,
                    title=group[0].info_blob_title or "",
                    start_chunk=group[0].chunk_no,
                    end_chunk=group[-1].chunk_no,
                    content=full_text,
                    chunk_count=len(group),
                    source_metadata=list(group[0].info_blob_source_metadata),
                )

                # Calculate score based on the position of chunks in the original input
                score = sum(1.0 / (chunk_indices[id(chunk)] + 1) for chunk in group)
                grouping_scores[id(chunk_grouping)] = score

                chunk_groupings.append(chunk_grouping)

        # Add scores to documents and sort by score
        for grouping in chunk_groupings:
            grouping.relevance_score = grouping_scores[id(grouping)]

        chunk_groupings.sort(key=lambda x: x.relevance_score, reverse=True)

        if self.version == 1:
            return "\n".join(
                f'"""{chunk_grouping.content}"""' for chunk_grouping in chunk_groupings
            )

        elif self.version == 2:
            return self._create_information_string(information_chunks=chunk_groupings)

        raise ValueError(f"Unsupported prompt version: {self.version}")

    @staticmethod
    def _create_information_string(
        information_chunks: Sequence[_InformationChunkLike] | None = None,
    ) -> str:
        if information_chunks is None:
            information_chunks = []
        if not information_chunks:
            return ""

        return "\n".join(
            '"""{}\n{}"""'.format(
                _source_header(chunk.title, chunk.id, chunk.source_metadata),
                chunk.content,
            )
            for chunk in information_chunks
        )

    @property
    def num_tokens(self) -> int:
        # The prompt is sent as a system message (when non-empty), so count it
        # as one — message scaffolding included.
        prompt_text = str(self)
        if not prompt_text:
            return 0
        return count_message_tokens(
            [{"role": "system", "content": prompt_text}], self.model_name
        )

    def add_prompt(self, prompt: str, transcription: bool) -> None:
        if transcription and not prompt:
            prompt = TRANSCRIPTION_PROMPT

        self.prompt = prompt

    def add_knowledge_catalog(self, catalog: str) -> None:
        self.knowledge_catalog = catalog or None

    def add_knowledge(
        self, chunks: Sequence[_InfoBlobChunkLike], max_tokens: int
    ) -> None:
        if not chunks:
            return

        chunk_list = list(chunks)
        self.knowledge = self._reconstruct_and_order_chunks(
            chunks=chunk_list,
            max_tokens=max_tokens,
        )

    def add_attachments(self, files: list[File]) -> None:
        self.attachments = build_files_string(
            files=files, model_name=self.model_name, preamble=ASSISTANT_FILES_PREAMBLE
        )

    def get_tokens_of_knowledge(self) -> int:
        return self._knowledge_tokens

    def add_best_source(self, chunks: Sequence[_InfoBlobChunkLike]) -> None:
        """The first source and its instructions are required even on a retry."""
        if chunks:
            self.knowledge = self._render_reconstructed_chunks([chunks[0]])
            self._knowledge_tokens = count_tokens(self.knowledge, self.model_name)


class ContextBuilder:
    def _build_input(
        self,
        input_str: str,
        files: list[File] | None = None,
        transcription_inputs: list[str] | None = None,
        model_name: str = "",
        file_reference_urls: dict[UUID, str] | None = None,
        inline_file_text: bool = True,
        room: _Room | None = None,
        names_files: bool = True,
    ) -> str:
        if files is None:
            files = []
        if transcription_inputs is None:
            transcription_inputs = []
        # Only TEXT files inline; images ride as vision parts but still get a
        # reference entry below so an image tool can take them as input.
        # When the assistant has inlining disabled, files whose original is
        # reachable via a signed URL are represented by that URL only (skips the
        # extracted text — e.g. a large CSV that would blow the context window).
        # Files without a URL are always inlined so the model still sees them.
        selection = parse_table_selection(input_str)
        text_files = self._get_files_by_type(files, FileType.TEXT)
        if (
            selection
            and file_reference_urls
            and selection.file_id in file_reference_urls
        ):
            # A coordinate selection must be queried, not answered from the preview
            # or an inlined dump of the original file.
            text_files = [file for file in text_files if file.id != selection.file_id]
            input_str += (
                "\n\nSelected table rows (file reference for table tools):\n"
                + json.dumps(selection.reference(), ensure_ascii=False)
            )
        if not inline_file_text and file_reference_urls:
            text_files = [f for f in text_files if f.id not in file_reference_urls]
        if room is not None:
            # Not before: the whole question decides which files go with their text.
            inlined = {file.id for file in text_files}
            input_str = room.shown(input_str.rstrip())
            # The model is told of no other files, so they take no room.
            files = [
                file
                for file in files
                if file.id in inlined or file.id in (file_reference_urls or {})
            ]
            if files and not names_files:
                input_str = _with_last_line(input_str, LEFT_OUT_FILES_NOTE)
                files = []
            files = [f.model_copy(update={"name": room.shown(f.name)}) for f in files]
            text_files = [
                file.model_copy(update={"text": room.shown(file.text or "")})
                for file in files
                if file.id in inlined
            ]
        if text_files:
            files_string = build_files_string(text_files, model_name=model_name)
            input_str = f"{files_string}\n\n{input_str}"

        # Append fetchable signed URLs (minted fresh per request, so history
        # turns get working URLs too). The model keeps any inlined text above
        # and additionally gets a reference it can hand to a URL-accepting tool.
        if file_reference_urls:
            references_string = build_file_references_string(files, file_reference_urls)
            if references_string:
                input_str = f"{references_string}\n\n{input_str}"

        if transcription_inputs:
            # For now, transcription is only available for apps,
            # which means that we don't have to worry about what
            # happens with follow-up questions.
            transcription_string = "\n".join(
                map(lambda t: f'transcription: ""{t}""', transcription_inputs)
            )
            input_str = f"{transcription_string}\n\n{input_str}"

        return input_str.strip()

    def _replay_turn(
        self,
        turn: Question,
        *,
        latest: bool,
        limits: _Limits,
        model_name: str,
        vision: bool,
        file_reference_urls: dict[UUID, str] | None,
        inline_file_text: bool,
    ) -> Message:
        """A stored turn as the model is sent it again.

        Where there is a limit to what was asked, its pictures are left out too.
        The model is still told that something was asked, that files or pictures
        came with it, which tools ran and how that went.
        """
        asked = _Room(limits.asked, model_name)
        # History can contain images (e.g. after a model switch) — never
        # replay them to a model without vision. Generated images replay
        # only from the latest turn: that keeps "change this image" flows
        # working, while older ones are already described to the model by
        # the placeholder text in their replayed tool results.
        images = self._get_files_by_type(turn.files, FileType.IMAGE) if vision else []
        generated_images = (
            self._get_files_by_type(turn.generated_files, FileType.IMAGE)
            if vision and latest and limits.returned is None
            else []
        )
        # History replays each turn's files through the same inline-vs-URL
        # rules as the current turn: URL-only files must not have their
        # text re-inlined on follow-ups.
        question = self._build_input(
            turn.question,
            turn.files,
            model_name=model_name,
            file_reference_urls=file_reference_urls,
            inline_file_text=inline_file_text,
            room=asked if limits.asked is not None else None,
            names_files=limits.names_files,
        )
        if limits.asked is not None:
            if images:
                question = _with_last_line(question, LEFT_OUT_PICTURES_NOTE)
                images = []
            # Nothing but files that this model is never shown. Providers refuse
            # a message without content.
            question = question or LEFT_OUT_NOTE
        return Message(
            question=question,
            answer=UNANSWERED_NOTE if _is_unanswered(turn) else turn.answer,
            images=images,
            generated_images=generated_images,
            tool_calls=_replayable_tool_calls(
                turn.tool_calls,
                file_reference_urls,
                generated_files=turn.generated_files,
                asked=asked,
                returned=_Room(limits.returned, model_name),
            ),
        )

    @staticmethod
    def _get_files_by_type(files: list[File], file_type: FileType) -> list[File]:
        return [file for file in files if file.file_type == file_type]

    def _build_messages(
        self,
        session: Optional[SessionInDB],
        max_tokens: int,
        min_len: int = 3,
        model_name: str = "",
        vision: bool = True,
        file_reference_urls: dict[UUID, str] | None = None,
        inline_file_text: bool = True,
        ambient: AmbientContext | None = None,
        turn_days: Sequence[date] | None = None,
        refused: Refusal = Refusal.NONE,
    ) -> tuple[list[Message], int]:
        """The earlier turns that fit, newest kept first when the budget runs out.

        With ``ambient`` and ``turn_days`` (the day each stored turn was sent),
        a turn sent on another day than the one before it ends with a line
        naming its day, so a conversation resumed later shows its age. The
        oldest turn replayed is measured against today instead: one held on a
        single day carries no such line at all.

        The newest turns are replayed whole even if they do not fit, since the
        count is an estimate. That changes once the provider has ``refused``
        them. If it was for their length, a question without an answer and one
        that does not fit are replayed in outline, or in gist when not even that
        fits. The history ends where the gist and the answer do not fit: after
        the newest turn at the earliest, as the new question can be about it. If
        it was for anything else, nothing written in a question without an
        answer is sent again, nor what tools returned in any turn.
        """
        if session is None:
            return [], 0

        always_kept = 1 if Refusal.TOO_LONG in refused else min_len + 1
        messages: list[Message] = []
        total_tokens = 0
        turns = session.questions
        oldest_question = ""
        oldest_tokens = 0

        for turns_back, turn in enumerate(reversed(turns)):
            marker: str | None = None
            if ambient is not None and turn_days is not None:
                index = len(turns) - 1 - turns_back
                day_before = turn_days[index - 1] if index > 0 else ambient.today
                if turn_days[index] != day_before:
                    marker = ambient.sent_marker(turn_days[index])

            ways = _ways_to_replay(turn, refused)
            while True:
                message = self._replay_turn(
                    turn,
                    latest=turns_back == 0,
                    limits=ways.pop(0),
                    model_name=model_name,
                    vision=vision,
                    file_reference_urls=file_reference_urls,
                    inline_file_text=inline_file_text,
                )
                unmarked_question = message.question
                if marker is not None:
                    message.question = _with_last_line(unmarked_question, marker)
                message_tokens = _turn_tokens(
                    question=message.question,
                    answer=message.answer,
                    images=message.images + message.generated_images,
                    tool_calls=message.tool_calls,
                    model_name=model_name,
                )
                fits = total_tokens + message_tokens <= max_tokens
                if fits or not ways:
                    break

            if not fits and len(messages) >= always_kept:
                break

            messages.insert(0, message)
            total_tokens += message_tokens
            oldest_question = unmarked_question
            oldest_tokens = message_tokens

        # Turns were dropped for space, so the oldest one left was measured
        # against a turn the model never sees. Measure it against today.
        dropped = len(turns) - len(messages)
        if ambient is not None and turn_days is not None and messages and dropped:
            day = turn_days[dropped]
            if (day != turn_days[dropped - 1]) != (day != ambient.today):
                oldest = messages[0]
                question = (
                    _with_last_line(oldest_question, ambient.sent_marker(day))
                    if day != ambient.today
                    else oldest_question
                )
                messages[0] = oldest.model_copy(update={"question": question})
                total_tokens += (
                    _turn_tokens(
                        question=question,
                        answer=oldest.answer,
                        images=oldest.images + oldest.generated_images,
                        tool_calls=oldest.tool_calls,
                        model_name=model_name,
                    )
                    - oldest_tokens
                )

        return messages, total_tokens

    def build_context(
        self,
        input_str: str,
        *,
        max_tokens: int,
        model_name: str = "",
        files: list[File] | None = None,
        prompt: str = "",
        prompt_files: list[File] | None = None,
        transcription_inputs: list[str] | None = None,
        info_blob_chunks: Sequence[_InfoBlobChunkLike] | None = None,
        session: Optional[SessionInDB] = None,
        version: int = 1,
        mcp_tools: list[FunctionDefinition] | None = None,
        extra_tool_dicts: list[dict[str, Any]] | None = None,
        vision: bool = True,
        file_reference_urls: dict[UUID, str] | None = None,
        inline_file_text: bool = True,
        knowledge_catalog: str = "",
        url_only_prompt_file_ids: Collection[UUID] = (),
        ambient: AmbientContext | None = None,
        turn_times: bool = False,
        refused: Refusal = Refusal.NONE,
    ) -> Context:
        """The turn as the model is sent it.

        ``refused`` tells what the provider has refused it for. That can lie in
        the conversation: a question it refused before, or more text than it
        takes in. The new context does without either, so that one refusal does
        not stop every question after it.
        """
        if files is None:
            files = []
        if prompt_files is None:
            prompt_files = []
        if transcription_inputs is None:
            transcription_inputs = []
        if info_blob_chunks is None:
            info_blob_chunks = []
        if mcp_tools is None:
            mcp_tools = []
        tokens_used = 0

        # Create the input, count the tokens. The current question is sent as
        # a user message carrying both the text and any attached images, so it
        # is counted in exactly that shape.
        _input_string = self._build_input(
            input_str=input_str,
            files=files,
            transcription_inputs=transcription_inputs,
            model_name=model_name,
            file_reference_urls=file_reference_urls,
            inline_file_text=inline_file_text,
        )
        # Persistent attachments marked "open with tool" render as reference
        # entries on the current message, before any per-message files, and
        # their text is withheld from the system prompt below. Placed ahead of
        # the token count so the block is budgeted like the rest of the input.
        if url_only_prompt_file_ids and file_reference_urls:
            attachment_references = build_assistant_file_references_string(
                [f for f in prompt_files if f.id in url_only_prompt_file_ids],
                file_reference_urls,
            )
            if attachment_references:
                _input_string = f"{attachment_references}\n\n{_input_string}"
        # A chat turn ends with the time it was sent, and with its date when
        # the turn before it was sent on another day. Ahead of the token count
        # so the line is budgeted like the rest of the input.
        turn_days: list[date] | None = None
        if ambient is not None and turn_times:
            turn_days = _turn_days(session, ambient)
            day_before = turn_days[-1] if turn_days else ambient.today
            _input_string = _with_last_line(
                _input_string,
                ambient.time_tail(state_day=day_before != ambient.today),
            )
        # Attachment images (prompt_files) travel with every request, the same
        # way attachment text does — they ride on the current user message.
        # Pages rendered from a URL-only attachment stay out, like its text.
        current_images: list[File] = []
        if vision:
            current_images = self._get_files_by_type(files, FileType.IMAGE)
            seen_image_ids = {file.id for file in current_images}
            current_images += [
                file
                for file in self._get_files_by_type(prompt_files, FileType.IMAGE)
                if file.id not in seen_image_ids
                and file.parent_file_id not in url_only_prompt_file_ids
            ]
        tokens_used_input = count_message_tokens(
            [{"role": "user", "content": _input_string}], model_name
        ) + _image_files_tokens(current_images, model_name)
        tokens_used += tokens_used_input

        # Tool definitions occupy context space too — count them up front so
        # the history and knowledge budgets shrink accordingly. extra_tool_dicts
        # carries definitions merged later by the adapter (MCP proxy tools).
        functions: list[FunctionDefinition] = list(mcp_tools)

        tool_dicts: list[dict[str, Any]] = [
            function_definition_to_tool(func_def) for func_def in functions
        ]
        if extra_tool_dicts:
            tool_dicts.extend(extra_tool_dicts)
        tokens_used += count_tool_tokens(tool_dicts, model_name)

        # Create the necessary parts of the prompt.
        # Add the tokens used.
        _prompt = _Prompt(
            version=version,
            model_name=model_name,
            has_tools=bool(tool_dicts),
            has_file_references=bool(file_reference_urls),
            date_line=ambient.date_line() if ambient is not None else None,
            turn_times=turn_days is not None,
        )
        _prompt.add_prompt(
            prompt=prompt,
            transcription=bool(transcription_inputs),
        )
        _prompt.add_attachments(
            files=[
                file
                for file in self._get_files_by_type(prompt_files, FileType.TEXT)
                if file.id not in url_only_prompt_file_ids
            ]
        )
        # Tool-mode knowledge: a token-cheap catalog of searchable sources; the
        # content itself stays behind the knowledge-MCP search tool.
        _prompt.add_knowledge_catalog(knowledge_catalog)
        # A source also changes the instructions in the system message. Count
        # that message as it will be sent, including on the smallest retry.
        _prompt.add_best_source(info_blob_chunks)
        prompt_tokens = _prompt.num_tokens
        best_source_tokens = _prompt.get_tokens_of_knowledge()
        required_tokens = tokens_used + prompt_tokens

        # Create the messages. When knowledge chunks are present, half of the
        # budget is reserved for them. When there are no chunks the full
        # remaining budget goes to history.
        history_share = 1 - MIN_PERCENTAGE_KNOWLEDGE
        if Refusal.TOO_LONG in refused:
            # Of a smaller budget the required parts can take more than half.
            # What is left after them is shared with the other sources instead.
            shared = history_share if len(info_blob_chunks) > 1 else 1
            max_tokens_messages = int((max_tokens - required_tokens) * shared)
        else:
            shared = history_share if info_blob_chunks else 1
            # The first source already belongs to the knowledge share.
            max_tokens_messages = int(max_tokens * shared) - (
                required_tokens - best_source_tokens
            )
        messages, tokens_used_messages = self._build_messages(
            session=session,
            max_tokens=max_tokens_messages,
            min_len=3,
            model_name=model_name,
            vision=vision,
            file_reference_urls=file_reference_urls,
            inline_file_text=inline_file_text,
            ambient=ambient,
            turn_days=turn_days,
            refused=refused,
        )
        tokens_used += tokens_used_messages

        # Local counting is an estimate. Do not reject a request solely because
        # it crosses the configured limit: provider tokenization is authoritative
        # and may accept it. The required parts are sent all the same, so the
        # provider can decide.
        remaining = max_tokens - tokens_used - prompt_tokens
        if remaining < 0 and not refused:
            logger.warning(
                "Estimated context exceeds configured model limit: "
                "%d estimated tokens vs %d configured tokens; sending request "
                "to provider for authoritative validation",
                tokens_used + prompt_tokens,
                max_tokens,
            )

        # Reconstruct the sources together so overlapping chunks share space.
        if remaining > 0 and len(info_blob_chunks) > 1:
            _prompt.add_knowledge(
                info_blob_chunks, max_tokens=best_source_tokens + remaining
            )
            prompt_tokens = _prompt.num_tokens

        return Context(
            input=_input_string,
            prompt=str(_prompt),
            messages=messages,
            images=current_images,
            token_count=tokens_used + prompt_tokens,
            required_token_count=required_tokens,
            function_definitions=functions,
        )
