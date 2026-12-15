"""A chart in a flow document.

In the Markdown of a document step a chart is a fenced block marked ``chart``
whose body is one JSON object: the chart as the shared runtime's chart engine
takes it (type, title, labels, series), plus ``table`` for whether its figures
are written under it. The backend only admits the block and gives it a place;
the runtime checks the chart itself, draws it and writes the table.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from eneo.flows.runtime.document_rendering.blocks import (
    DocumentBlock,
    DocumentStructureError,
)

CHART_FENCE = "chart"
# The runtime's document engine places at most eight pictures.
MAX_DOCUMENT_CHARTS = 8
_ALT_MAX_CHARS = 120
_DEFAULT_ALT = "Diagram"


@dataclass(frozen=True)
class DocumentChart:
    """One chart of a document, as the render request carries it."""

    id: str
    chart: dict[str, Any]
    table: bool
    alt: str

    @property
    def placement(self) -> str:
        """The line that stands where the chart goes."""
        return f"![{self.alt}](image:{self.id})"


def chart_block(source: str) -> DocumentBlock:
    """The block of a chart fence; a body that is not one JSON object is refused."""
    _read(source)
    return DocumentBlock(kind="chart", text=source)


def document_charts(blocks: Sequence[DocumentBlock]) -> list[DocumentChart]:
    """The charts of ``blocks`` in document order, each with the id its line uses."""
    sources = [block.text for block in blocks if block.kind == "chart"]
    if len(sources) > MAX_DOCUMENT_CHARTS:
        raise DocumentStructureError(
            f"A document holds at most {MAX_DOCUMENT_CHARTS} charts; this one "
            f"has {len(sources)}."
        )
    return [
        _chart(f"chart{number}", source) for number, source in enumerate(sources, 1)
    ]


def _chart(chart_id: str, source: str) -> DocumentChart:
    chart = _read(source)
    table = chart.pop("table", True)
    if not isinstance(table, bool):
        raise DocumentStructureError('A chart block\'s "table" takes true or false.')
    title = chart.get("title")
    return DocumentChart(
        id=chart_id,
        chart=chart,
        table=table,
        alt=_alt(title) if isinstance(title, str) else _DEFAULT_ALT,
    )


def _finite_number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise DocumentStructureError("Chart numbers must be finite.")
    return value


def _read(source: str) -> dict[str, Any]:
    try:
        value = json.loads(
            source, parse_constant=_finite_number, parse_float=_finite_number
        )
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise DocumentStructureError(
            "A chart block must hold one JSON object with the chart's type, "
            "labels and series."
        )
    return cast(dict[str, Any], value)


def _alt(title: str) -> str:
    # The title becomes the alt text inside ![...]: one line, without the
    # characters that would end it.
    text = re.sub(r"\s+", " ", re.sub(r"[\[\]\\]", " ", title)).strip()
    return text[:_ALT_MAX_CHARS] or _DEFAULT_ALT
