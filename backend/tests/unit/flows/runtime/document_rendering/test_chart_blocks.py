"""A chart of a flow document: its block, its place and what the render request carries."""

from __future__ import annotations

import json
from typing import Any

import pytest

from eneo.flows.runtime.document_rendering.blocks import DocumentBlock
from eneo.flows.runtime.document_rendering.chart_blocks import (
    MAX_DOCUMENT_CHARTS,
    chart_block,
    document_charts,
)
from eneo.main.exceptions import TypedIOValidationException

_BARS: dict[str, Any] = {
    "type": "bar",
    "title": "Befolkning 2025",
    "labels": ["Sundsvall", "Ånge"],
    "series": [{"name": "Kvinnor", "values": [49800, 4600]}],
}


def _block(chart: dict[str, Any]) -> DocumentBlock:
    return chart_block(json.dumps(chart))


def test_charts_get_ids_in_document_order_and_keep_their_data() -> None:
    charts = document_charts(
        [
            DocumentBlock(kind="paragraph", text="Före"),
            _block(_BARS),
            DocumentBlock(kind="code", text=json.dumps(_BARS)),
            _block({**_BARS, "title": "Andra"}),
        ]
    )

    assert [chart.id for chart in charts] == ["chart1", "chart2"]
    assert charts[0].chart == _BARS
    assert charts[0].placement == "![Befolkning 2025](image:chart1)"
    assert charts[1].placement == "![Andra](image:chart2)"


def test_the_table_is_on_unless_the_chart_turns_it_off() -> None:
    on, off = document_charts([_block(_BARS), _block({**_BARS, "table": False})])

    assert (on.table, off.table) == (True, False)
    # "table" is the document's choice, not part of the chart the engine draws.
    assert "table" not in off.chart


@pytest.mark.parametrize(
    ("title", "alt"),
    [
        ("Andel [%] per\nkommun", "Andel % per kommun"),
        ("x" * 200, "x" * 120),
        ("  ", "Diagram"),
        (None, "Diagram"),
        (42, "Diagram"),
    ],
)
def test_alt_text_is_the_title_as_one_line_that_cannot_end_the_placement(
    title: object, alt: str
) -> None:
    (chart,) = document_charts([_block({**_BARS, "title": title})])

    assert chart.alt == alt
    assert chart.placement == f"![{alt}](image:chart1)"


@pytest.mark.parametrize("source", ["", "not json", "[1, 2]", '"text"', "{"])
def test_a_body_that_is_not_one_json_object_is_refused(source: str) -> None:
    with pytest.raises(TypedIOValidationException, match="one JSON object") as refusal:
        chart_block(source)

    assert refusal.value.code == "typed_io_render_failed"


def test_a_table_value_that_is_not_true_or_false_is_refused() -> None:
    with pytest.raises(TypedIOValidationException, match="true or false"):
        document_charts([_block({**_BARS, "table": "no"})])


def test_more_charts_than_a_document_holds_are_refused() -> None:
    blocks = [_block(_BARS)] * (MAX_DOCUMENT_CHARTS + 1)

    assert len(document_charts(blocks[:MAX_DOCUMENT_CHARTS])) == MAX_DOCUMENT_CHARTS
    with pytest.raises(TypedIOValidationException, match="at most 8 charts"):
        document_charts(blocks)


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
def test_non_finite_chart_numbers_are_typed_errors(number: str) -> None:
    with pytest.raises(TypedIOValidationException, match="finite") as failure:
        chart_block(json.dumps(_BARS).replace("49800", number))
    assert failure.value.code == "typed_io_render_failed"
