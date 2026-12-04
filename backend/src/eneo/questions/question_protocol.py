from collections.abc import Iterable
from uuid import UUID

from eneo.assistants.inline_citations import normalize_citations
from eneo.info_blobs.info_blob import InfoBlobMetadata, InfoBlobPublicNoText
from eneo.logging import logging_protocol
from eneo.questions.answer_content import AnswerCitation, AnswerPart, AnswerSources
from eneo.questions.question import (
    ConsultationInfo,
    ConsultationParts,
    McpToolReferencePublic,
    Message,
    MessageLogging,
    MessageParts,
    Question,
    ToolAssistant,
    UseTools,
)


def to_question_public(question: Question) -> Message:
    assistants: list[ToolAssistant] = []

    # Add assistant if it exists
    if question.assistant_id and question.assistant_name:
        assistants.append(
            ToolAssistant(id=question.assistant_id, handle=question.assistant_name)
        )

    tools = UseTools(assistants=assistants)
    public_tool_calls = [
        tool_call.model_copy(update={"result": None, "structured_content": None})
        for tool_call in (question.tool_calls or [])
    ]

    answer = question.answer
    if question.service_id is None:
        visible = [blob.id for blob in question.info_blobs] + [
            ref.id for ref in question.mcp_tool_references
        ]
        # The saved legacy text already records which markers could be emitted.
        # Full IDs keep a read with fewer permissions from rebinding a hidden one.
        cited = (
            {
                part.source_id
                for part in question.answer_parts
                if isinstance(part, AnswerCitation)
            }
            if question.answer_parts is not None
            else None
        )
        answer = normalize_citations(answer, visible, cited_ids=cited)
    return Message(
        **question.model_dump(
            exclude={
                "references",
                "answer",
                "assistant_id",
                "assistant_name",
                "mcp_tool_references",
                "skill_activation",
                "tool_calls",
                "consultations",
                "num_tokens_question",
                "num_tokens_answer",
            }
        ),
        answer=answer,
        references=[
            InfoBlobPublicNoText(
                **blob.model_dump(),
                metadata=InfoBlobMetadata(**blob.model_dump()),
            )
            for blob in question.info_blobs
        ],
        tools=tools,
        mcp_tool_references=list(question.mcp_tool_references),
        tool_calls=public_tool_calls,
        consultations=[item.public() for item in question.consultations or []],
        num_tokens_question=question.num_tokens_question
        + sum(item.input_tokens or 0 for item in question.consultations or []),
        num_tokens_answer=question.num_tokens_answer
        + sum(item.output_tokens or 0 for item in question.consultations or []),
    )


def consultation_origins(
    consultations: Iterable[ConsultationInfo],
) -> dict[UUID, UUID | None]:
    origins: dict[UUID, UUID | None] = {}
    for step in consultations:
        for ref in step.references:
            if origins.setdefault(ref.id, step.id) != step.id:
                origins[ref.id] = None
    return origins


def public_answer_sources(
    knowledge: Iterable[InfoBlobPublicNoText],
    tools: Iterable[McpToolReferencePublic],
    consultations: Iterable[ConsultationInfo],
) -> AnswerSources:
    sources = AnswerSources()
    origins = consultation_origins(consultations)
    for blob in knowledge:
        sources.knowledge(blob.id, blob.metadata.title)
    for ref in tools:
        sources.tool(ref, origins.get(ref.id))
    return sources


def consultation_parts(step: ConsultationInfo) -> ConsultationParts:
    sources = AnswerSources()
    for ref in step.references:
        sources.tool(ref, step.id)
    return ConsultationParts(
        **step.model_dump(exclude={"answer"}), answer_content=sources.read(step.answer)
    )


def message_parts(message: Message, stored: list[AnswerPart] | None) -> MessageParts:
    sources = public_answer_sources(
        message.references, message.mcp_tool_references, message.consultations
    )
    return MessageParts(
        **message.model_dump(exclude={"answer", "consultations"}),
        answer_content=sources.content(stored)
        if stored is not None
        else sources.read(message.answer),
        consultations=[consultation_parts(step) for step in message.consultations],
    )


def to_question_logging(question: Question) -> MessageLogging:
    question_public = to_question_public(question)
    # Caller guarantees logging_details is not None before calling this function
    assert question.logging_details is not None
    return MessageLogging(
        **question_public.model_dump(),
        logging_details=logging_protocol.from_domain(question.logging_details),
    )
