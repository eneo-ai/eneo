"""Which answers from the tool runtime refuse a template, and which let it wait."""

import httpx
import pytest

from eneo.document_templates import runtime_client
from eneo.document_templates.runtime_client import RuntimeUnavailable, inspect_template
from eneo.main.exceptions import BadRequestException


@pytest.fixture
def runtime(monkeypatch):
    """Let the runtime answer each request with a response or an exception."""
    client = httpx.AsyncClient

    def answers(outcome):
        def handle(request):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(
            runtime_client, "runtime_connection", lambda: ("http://runtime", "token")
        )
        monkeypatch.setattr(
            runtime_client.httpx,
            "AsyncClient",
            lambda **options: client(transport=httpx.MockTransport(handle), **options),
        )

    return answers


@pytest.mark.parametrize("presentation", [False, True])
@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(503, json={"code": "SANDBOX_CRASH", "message": "Failed"}),
        httpx.Response(503, json={"code": "TIMEOUT", "message": "Deadline"}),
        httpx.ReadTimeout("still working"),
        TimeoutError(),
    ],
    ids=["crash", "deadline", "no answer in time", "whole call too long"],
)
async def test_a_template_whose_check_does_not_finish_is_refused(
    runtime, outcome, presentation
):
    runtime(outcome)
    with pytest.raises(BadRequestException, match="could not be checked right now"):
        await inspect_template(b"template", presentation=presentation)


@pytest.mark.parametrize("presentation", [False, True])
@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("no route"),
        httpx.Response(503, text="upstream is down"),
        httpx.Response(503, json=["not the runtime"]),
        httpx.Response(404),
    ],
    ids=["refused", "no route", "proxy page", "proxy json", "older runtime"],
)
async def test_a_runtime_that_is_not_there_leaves_the_template_unchecked(
    runtime, outcome, presentation
):
    runtime(outcome)
    with pytest.raises(RuntimeUnavailable):
        await inspect_template(b"template", presentation=presentation)


async def test_a_template_the_runtime_refuses_says_why(runtime):
    runtime(httpx.Response(422, json={"code": "INVALID_TEMPLATE", "message": "Macros"}))
    with pytest.raises(BadRequestException, match="Macros"):
        await inspect_template(b"template")
