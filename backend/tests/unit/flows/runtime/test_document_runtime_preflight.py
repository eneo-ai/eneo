from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from eneo.flows.runtime import document_runtime_preflight as runtime
from eneo.main.exceptions import BadRequestException


@pytest.mark.parametrize(
    ("output_type", "output_mode"),
    [
        ("pdf", "render_verbatim"),
        ("docx", "render_verbatim"),
        ("docx", "template_fill"),
    ],
)
async def test_configured_document_service_must_still_pass_preflight(
    monkeypatch, output_type, output_mode
):
    steps = [SimpleNamespace(output_type=output_type, output_mode=output_mode)]
    monkeypatch.setattr(runtime, "configured", lambda: True)
    probe = AsyncMock(side_effect=runtime.RuntimeUnavailable)
    monkeypatch.setattr(runtime, "ensure_document_runtime", probe)

    assert runtime.document_runtime_blocker(steps) is None
    probe.assert_not_awaited()
    with pytest.raises(BadRequestException) as unavailable:
        await runtime.require_document_runtime(steps)
    assert unavailable.value.code == "flow_document_runtime_required"
    probe.assert_awaited_once()


async def test_unconfigured_document_service_keeps_the_publish_error(monkeypatch):
    from eneo.document_templates import runtime_client

    monkeypatch.setattr(runtime_client, "_runtime", lambda: None)
    steps = [SimpleNamespace(output_type="docx", output_mode="render_verbatim")]
    with pytest.raises(BadRequestException) as unavailable:
        await runtime.require_document_runtime(steps)
    assert unavailable.value.code == "flow_document_runtime_required"
