"""Writer guidance derived from what the document renderers actually support.

One owner for the sentences every document-producing prompt carries, so the
model is told exactly the markdown subset the block model renders and the
structure rules the writers enforce (see ``blocks.py`` and ``docx_writer``).
"""

from __future__ import annotations

from eneo.flows.runtime.document_rendering.blocks import (
    MAX_HEADING_LEVEL,
    MAX_LIST_LEVEL,
)
from eneo.flows.runtime.document_rendering.chart_blocks import (
    CHART_FENCE,
    MAX_DOCUMENT_CHARTS,
)

_SUPPORTED_MARKDOWN = (
    "Supported Markdown: headings, paragraphs separated by blank lines, "
    f"'-' bullet lists and '1.' numbered lists nested at most {MAX_LIST_LEVEL + 1} "
    "levels (keep the same list kind at every nested level; mixed bullet/number "
    "nesting and deeper lists are rejected; nested numbered lists start at 1), "
    "with all parent-item text before its nested list, "
    "pipe tables with a header row, "
    "**bold**, *italic*, `code` and "
    "[text](https://…) links. HTML, images and other syntax are not rendered."
)
# The limits named here are the chart engine's (the runtime's chart spec).
_CHART_BLOCK = (
    "Add a chart only when your instructions ask for a chart or diagram. A "
    f"chart is a fenced code block marked {CHART_FENCE}, on its own between "
    "paragraphs (never inside a list or table), whose body is one JSON object: "
    '{"type": "bar" | "line" | "pie" | "scatter", "title": "what the chart '
    'shows", "labels": ["one per category"], "series": [{"name": "legend '
    'name", "values": [one number per label, null for a missing value]}]}. '
    "Use at most 8 series; a pie takes one series of at most 12 slices with no "
    'negative values; a scatter series also takes "x" with one number per '
    'value and uses no labels. Always give "x_label", in the language of your '
    'answer: what the labels are, such as "Month", which heads the first '
    'column of the table of figures. Optional: "y_label", "unit" (such as '
    '"%" or "kr"), "stacked": true (bar only) and "table": false to leave '
    "out the table of the chart's figures that is otherwise written under it. "
    "Use only figures from your material, and do not repeat them in a table "
    f"of your own. At most {MAX_DOCUMENT_CHARTS} charts per document."
)
_NO_PLACEHOLDERS = (
    "Never write bracketed placeholders such as [Infoga datum] or [Namn]; omit "
    "what you do not know. The template controls fonts, sizes, spacing and page "
    "layout, so do not add blank lines or formatting for spacing."
)


def document_markdown_guidance(*, artifact_name: str) -> tuple[str, ...]:
    """Guidance for a step whose whole answer becomes one document."""

    return (
        f"The system will render your answer into a {artifact_name} file after "
        "you respond.",
        "Return only the document body as Markdown: begin with the document "
        "title as a level-1 heading and write nothing before it and nothing "
        "after the body (no introduction, greeting, commentary or closing remark).",
        "Use heading levels in order without skipping ('##' under '#', '###' "
        f"under '##'), at most {MAX_HEADING_LEVEL} levels.",
        _SUPPORTED_MARKDOWN,
        _CHART_BLOCK,
        _NO_PLACEHOLDERS,
        "Do not output binary file contents, base64, XML/ZIP internals, or PDF "
        "object syntax.",
    )


def section_markdown_guidance() -> str:
    """Guidance for a field whose text fills one section of a Word template."""

    return (
        "Write the section body as Markdown without a title for the section "
        "itself: paragraphs, lists and pipe tables as needed, and sub-headings "
        "that start at '##' and follow in order; they are placed under the "
        "section's own heading automatically. Write no introduction or closing "
        "remark and no bracketed placeholders; leave the field empty when there "
        "is nothing to say. " + _SUPPORTED_MARKDOWN
    )


def text_field_guidance() -> str:
    """Guidance for a field that fills one single-line value."""

    return "One line of plain text without Markdown; leave it empty when unknown."
