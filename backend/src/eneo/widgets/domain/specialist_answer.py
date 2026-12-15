"""The part of a consultation that can be shown to an anonymous visitor."""

from pydantic import BaseModel, Field


class WidgetSpecialistSource(BaseModel):
    title: str
    url: str | None = None


class WidgetSpecialistAnswer(BaseModel):
    ordinal: int
    name: str
    answer: str
    sources: list[WidgetSpecialistSource] = Field(
        default_factory=list[WidgetSpecialistSource]
    )
    activity: list[str] = Field(default_factory=list[str])
