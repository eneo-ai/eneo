# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from eneo.operational_messages.operational_message_models import (
    OperationalMessageBanner,
)
from eneo.widgets.domain.widget import (
    BotProtection,
    WidgetLanguage,
    WidgetPersona,
    WidgetTexts,
    WidgetTheme,
)


class WidgetPublicConfig(BaseModel):
    """What the embed page needs to render. Display fields only — no origins,
    limits beyond the question length, internal ids or model names."""

    public_id: str
    name: str
    texts: WidgetTexts
    theme: WidgetTheme
    persona: WidgetPersona = Field(
        description=(
            "The name and avatar answers are presented under; an empty name"
            " means answers carry no sender. The avatar is `/icons/{id}/`."
        )
    )
    language: WidgetLanguage
    bot_protection: BotProtection
    max_question_chars: int
    token_generation: int
    show_sources: bool = Field(
        description="False when answers are shown without citations or a source list."
    )
    show_tool_activity: bool = Field(
        description=(
            "False when the tools and MCP servers behind an answer stay out of"
            " the visitor's view; the tools run either way."
        )
    )
    collects_feedback_text: bool = Field(
        description=(
            "True when the widget stores what a visitor writes with a vote; the"
            " embed page only offers a comment box then."
        )
    )
    single_turn: bool = Field(
        description=(
            "True when the widget stores nothing after the answer: no follow-up"
            " questions, feedback or restore; every question starts a new"
            " conversation."
        )
    )
    frame_ancestors: list[str] = Field(
        description=(
            "CSP host sources the embed page may be framed by. Mirrors the"
            " frame-ancestors response header, which is public anyway."
        )
    )
    operational_messages: list[OperationalMessageBanner] = Field(
        default_factory=list[OperationalMessageBanner],
        description=(
            "Active operational messages marked for public assistants, for the"
            " organisation or this widget's assistant: warnings first."
        ),
    )


class WidgetChallenge(BaseModel):
    """ALTCHA v2 challenge as produced by the ``altcha`` library."""

    model_config = ConfigDict(extra="allow")

    parameters: dict[str, Any]
    signature: str


class VisitorSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visitor_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Pseudonymous visitor id issued earlier for this widget. Honoured"
            " only together with its visitor_key; otherwise a new id is issued."
        ),
    )
    visitor_key: Optional[str] = Field(
        default=None,
        max_length=64,
        description="The key that came with visitor_id when it was issued.",
    )
    altcha: Optional[str] = Field(
        default=None,
        max_length=4096,
        description="Base64 ALTCHA payload for a new or expired visitor.",
    )
    previous_token: Optional[str] = Field(
        default=None,
        max_length=4096,
        description="A still-valid or recently expired visitor token to rotate silently.",
    )


class WidgetAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=8_000)
    session_id: Optional[UUID] = Field(
        default=None, description="Continue one of the visitor's own sessions."
    )


class VisitorSession(BaseModel):
    token: str
    expires_in: int = Field(description="Seconds until the token expires.")
    visitor_id: UUID
    visitor_key: str = Field(
        description=(
            "Proof that the server issued visitor_id for this widget. Send both"
            " when minting again after the token's grace window to keep the"
            " pseudonym and its conversations."
        )
    )


class WidgetFeedback(BaseModel):
    """A visitor's vote on the answer, with an optional comment."""

    model_config = ConfigDict(extra="forbid")

    value: Literal[-1, 1]
    text: Optional[str] = Field(
        default=None,
        max_length=2000,
        description=(
            "A comment with the vote. Replaces the stored comment; leave it out"
            " (or blank) to change only the vote and keep the comment."
        ),
    )
