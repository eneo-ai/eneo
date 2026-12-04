from datetime import datetime

from eneo.main.models import CursorPaginatedResponse
from eneo.questions.answer_content import PartsFormat
from eneo.questions.question_protocol import message_parts, to_question_public
from eneo.sessions.session import (
    SessionFeedback,
    SessionInDB,
    SessionMetadataPublic,
    SessionParts,
    SessionPublic,
)


def to_session_public(session: SessionInDB):
    if session.feedback_value is not None:
        feedback = SessionFeedback(
            value=session.feedback_value, text=session.feedback_text
        )
    else:
        feedback = None

    return SessionPublic(
        **session.model_dump(),
        messages=[to_question_public(question) for question in session.questions],
        feedback=feedback,
    )


def conversation_history(
    session: SessionInDB, answer_format: PartsFormat | None
) -> SessionPublic | SessionParts:
    public = to_session_public(session)
    if answer_format is None:
        return public
    return SessionParts(
        answer_format=answer_format,
        **public.model_dump(exclude={"messages"}),
        messages=[
            message_parts(message, question.answer_parts)
            for message, question in zip(
                public.messages, session.questions, strict=True
            )
        ],
    )


def to_session_metadata_paginated_response(
    sessions: list[SessionMetadataPublic],
    total_count: int,
    limit: int | None = None,
    cursor: datetime | None = None,
    previous: bool = False,
):
    if limit is None:
        return CursorPaginatedResponse(items=sessions, total_count=total_count)

    if not previous:
        if len(sessions) > limit:
            return CursorPaginatedResponse(
                items=sessions[:-1],
                total_count=total_count,
                previous_cursor=cursor,
                next_cursor=sessions[limit].created_at,
                limit=limit,
            )
        return CursorPaginatedResponse(
            items=sessions,
            total_count=total_count,
            previous_cursor=cursor,
            limit=limit,
        )
    else:
        if len(sessions) > limit:
            return CursorPaginatedResponse(
                items=sessions[1:],
                total_count=total_count,
                next_cursor=cursor,
                previous_cursor=sessions[1].created_at,
                limit=limit,
            )

        return CursorPaginatedResponse(
            items=sessions,
            total_count=total_count,
            next_cursor=cursor,
            limit=limit,
        )
