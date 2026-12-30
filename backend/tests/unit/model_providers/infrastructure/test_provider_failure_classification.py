"""How real LiteLLM failures against a provider are classified.

LiteLLM's exception mapping shifts between releases (an unknown model arrives
as BadRequestError, a refused connection as InternalServerError, a dropped
stream as a ServiceUnavailableError subclass), so these run the real client
against a local stub provider instead of constructing exceptions by hand.
"""

import json
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from eneo.main.exceptions import OpenAIException, ProviderRejectedRequestException
from eneo.model_providers.infrastructure import litellm_transport
from eneo.model_providers.infrastructure.litellm_transport import (
    classify_provider_failure,
    classify_stream_failure,
)

_HANG_SECONDS = 5

# What providers answer when the prompt is more than the model takes in: the
# wording OpenAI, Azure and vLLM share, a newer one that only its code gives
# away, vLLM's own in some versions and for a prompt with pictures, Mistral's
# two, and xAI's.
_TOO_LONG = {
    "too-long": {
        "message": (
            "This model's maximum context length is 32768 tokens. However, your "
            "request has 41210 input tokens. Please reduce the length of the "
            "input messages."
        ),
        "type": "BadRequestError",
        "code": 400,
    },
    "too-long-by-code": {
        "message": (
            "Your input exceeds the context window of this model. Please adjust "
            "your input and try again."
        ),
        "type": "invalid_request_error",
        "param": "messages",
        "code": "context_length_exceeded",
    },
    "too-long-some-vllm": {
        "message": (
            "You passed 41210 input tokens and requested 4096 output tokens. "
            "However, the model's context length is only 32768 tokens, resulting "
            "in a maximum input length of 28672 tokens. Please reduce the length "
            "of the input prompt. (parameter=input_tokens, value=41210)"
        ),
        "type": "BadRequestError",
        "param": "input_tokens",
        "code": 400,
    },
    "too-long-with-pictures": {
        "message": (
            "The decoder prompt (length 41210) is longer than the maximum model "
            "length of 32768. Make sure that `max_model_len` is no smaller than "
            "the number of text tokens plus multimodal tokens."
        ),
        "type": "BadRequestError",
        "code": 400,
    },
    "too-long-mistral": {
        "message": "Prompt 41210 > 32768 maximum context length",
        "type": "invalid_request_prompt_too_long",
        "code": "3059",
    },
    "too-long-mistral-older": {
        "message": (
            "Prompt contains 41210 tokens, too large for model with 32768 maximum "
            "context length"
        ),
        "type": "invalid_request_error",
        "code": 3051,
    },
    "too-long-xai": (
        "This model's maximum prompt length is 32768 but the request contains "
        "41210 tokens."
    ),
}
_TOO_LONG_FOR_GEMINI = {
    "code": 400,
    "message": (
        "The input token count (41210) exceeds the maximum number of tokens "
        "allowed (32768)."
    ),
    "status": "INVALID_ARGUMENT",
}


# What the Responses API says in a stream it has opened.
_REFUSED_WHEN_READ = {
    "too-long-by-code": _TOO_LONG["too-long-by-code"],
    "filtered": {
        "code": "invalid_prompt",
        "message": (
            "Invalid prompt: your prompt was flagged as potentially violating our "
            "usage policy. Please try again with a different prompt."
        ),
    },
    "wrong-picture": {
        "code": "invalid_image",
        "message": "The image data you provided does not represent a valid image.",
    },
    "down": {
        "code": "server_error",
        "message": "An error occurred while processing your request.",
    },
    "too-many": {
        "code": "rate_limit_exceeded",
        "message": "Rate limit reached for gpt-5.4.",
    },
}


def _refused_in_the_stream(error: Any) -> bytes:
    """How the Responses API refuses a request whose stream it has opened."""
    response = {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-5.4",
        "output": [],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    begun = {**response, "status": "in_progress"}
    failed = {**response, "status": "failed", "error": error}
    events = [
        {"type": "response.created", "response": begun},
        {"type": "response.failed", "response": failed},
    ]
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()


class _StubProvider(BaseHTTPRequestHandler):
    """Answers /<mode>/v1/chat/completions according to <mode>."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _reply(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        mode = self.path.strip("/").split("/")[0]
        if mode == "hang":
            time.sleep(_HANG_SECONDS)
            return
        if mode in {"drop", "stream-hang"}:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunk = {
                "id": "x",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "delta": {"content": "Hej"}}],
            }
            data = f"data: {json.dumps(chunk)}\n\n".encode()
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()
            if mode == "stream-hang":
                time.sleep(_HANG_SECONDS)
                self.close_connection = True
                return
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if "/responses" in self.path:
            refused = _refused_in_the_stream(_REFUSED_WHEN_READ[mode])
            self._reply(200, refused, "text/event-stream")
            return
        if "streamGenerateContent" in self.path:
            body = json.dumps({"error": _TOO_LONG_FOR_GEMINI})
            self._reply(400, body.encode(), "application/json")
            return
        if mode in _TOO_LONG:
            body = json.dumps({"error": _TOO_LONG[mode]})
            self._reply(400, body.encode(), "application/json")
            return
        status = int(mode)
        if status == 502:
            self._reply(status, b"<html>502 Bad Gateway</html>", "text/html")
            return
        # A limit per minute is told in tokens as well.
        message = "Maximum context length reached for now" if status == 429 else "stub"
        body = json.dumps({"error": {"message": message, "type": "stub"}})
        self._reply(status, body.encode(), "application/json")


@pytest.fixture(scope="module")
def provider_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubProvider)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join()


def _closed_port_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


async def _fail(
    api_base: str,
    *,
    stream: bool,
    received_text: list[str] | None = None,
    model: str = "openai/m",
    **kwargs: str,
) -> BaseException:
    try:
        response = await litellm_transport.acompletion(
            model=model,
            api_base=api_base,
            api_key="test-key",
            messages=[{"role": "user", "content": "hi"}],
            stream=stream,
            max_retries=0,
            timeout=httpx.Timeout(0.5, connect=0.5),
            **kwargs,
        )
        if stream:
            async for chunk in response:
                if received_text is not None:
                    received_text.append(chunk.choices[0].delta.content or "")
    except Exception as exc:
        return exc
    pytest.fail("the stub provider call succeeded")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("500", "provider_unavailable"),
        ("502", "provider_unavailable"),
        ("503", "provider_unavailable"),
        ("529", "provider_unavailable"),
        ("504", "provider_timeout"),
        ("429", "provider_rate_limited"),
        ("404", "provider_model_not_found"),
        ("400", "provider_rejected_request"),
        ("hang", "provider_timeout"),
    ],
)
async def test_provider_answers_are_classified_by_what_the_provider_did(
    provider_url, mode, code, stream
):
    exc = await _fail(f"{provider_url}/{mode}/v1", stream=stream)

    assert classify_provider_failure(exc).code == code


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("answer", sorted(_TOO_LONG))
@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        ("openai/m", {}),
        ("hosted_vllm/m", {}),
        ("mistral/m", {}),
        ("xai/m", {}),
        ("azure/m", {"api_version": "2024-10-21"}),
    ],
)
async def test_a_prompt_the_model_cannot_take_in_has_a_reason_of_its_own(
    provider_url, model, kwargs, answer, stream
):
    exc = await _fail(
        f"{provider_url}/{answer}/v1", stream=stream, model=model, **kwargs
    )

    failure = classify_provider_failure(exc)
    assert failure.code == "provider_context_window_exceeded"
    assert failure.status == 400
    # Sending the same text again cannot help, and the provider is not down.
    assert not failure.retryable
    assert not failure.unavailable


# LiteLLM calls GPT-5.4 and later through the Responses API when there are tools.
_OPENAI = ("openai/gpt-5.4", {"reasoning_effort": "low"})
_AZURE = ("azure/gpt-5.4", {"api_version": "2025-04-01-preview"})
_GEMINI = ("gemini/gemini-2.5-flash", {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "answer", "code"),
    [
        (_OPENAI, "too-long-by-code", "provider_context_window_exceeded"),
        (_AZURE, "too-long-by-code", "provider_context_window_exceeded"),
        (_GEMINI, "too-long-by-code", "provider_context_window_exceeded"),
        # LiteLLM wraps what a content filter refuses as if the stream had been
        # dropped, for its router to try another model.
        (_OPENAI, "filtered", "provider_rejected_request"),
        (_AZURE, "filtered", "provider_rejected_request"),
        (_OPENAI, "wrong-picture", "provider_rejected_request"),
        # It wraps these as well, and they are no refusal of the request.
        (_OPENAI, "down", "provider_connection_lost"),
        (_OPENAI, "too-many", "provider_rate_limited"),
    ],
)
async def test_some_providers_refuse_a_prompt_first_when_the_stream_is_read(
    provider_url, provider, answer, code
):
    model, kwargs = provider
    lookup = {"name": "lookup", "description": "", "parameters": {"type": "object"}}

    stream = await litellm_transport.acompletion(
        model=model,
        api_base=f"{provider_url}/{answer}",
        api_key="test-key",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": lookup}],
        stream=True,
        max_retries=0,
        **kwargs,
    )
    with pytest.raises(Exception) as refusal:
        await anext(aiter(stream))

    failure = classify_stream_failure(refusal.value)
    assert failure is not None
    assert failure.code == code


@pytest.mark.asyncio
async def test_a_refused_connection_is_unreachable_not_a_server_error():
    exc = await _fail(f"{_closed_port_url()}/v1", stream=True)

    failure = classify_provider_failure(exc)
    assert failure.code == "provider_unreachable"
    assert failure.unavailable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "code"),
    [("drop", "provider_connection_lost"), ("stream-hang", "provider_timeout")],
)
async def test_a_failed_stream_keeps_the_cause_after_receiving_text(
    provider_url, mode, code
):
    received_text: list[str] = []
    exc = await _fail(
        f"{provider_url}/{mode}/v1", stream=True, received_text=received_text
    )

    failure = classify_stream_failure(exc)
    assert "".join(received_text) == "Hej"
    assert failure is not None
    assert failure.code == code


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("tool arguments did not parse"),
        KeyError("choices"),
        ValueError("a tool answered context_length_exceeded"),
    ],
)
def test_a_stream_failure_raised_by_eneo_is_not_blamed_on_the_provider(exc):
    assert classify_stream_failure(exc) is None


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Connection refused by upstream", "provider_unreachable"),
        ("Temporary failure in name resolution", "provider_unreachable"),
        ("Connection reset by peer", "provider_connection_lost"),
        ("Read timed out", "provider_timeout"),
        ("503 Service Unavailable", "provider_unavailable"),
        ("provider timeout budget exceeded", "provider_error"),
    ],
)
def test_wrapped_failures_fall_back_to_the_message(message, code):
    assert classify_provider_failure(RuntimeError(message)).code == code


def test_an_already_classified_failure_keeps_its_reason():
    exc = OpenAIException("x", code="provider_timeout")

    assert classify_provider_failure(exc).code == "provider_timeout"


def test_a_prompt_that_is_too_long_is_a_rejected_request_with_its_own_reason():
    too_long = litellm_transport.PROVIDER_CONTEXT_WINDOW_EXCEEDED.to_exception()

    # The type decides the HTTP status and that no adapter tries again.
    assert isinstance(too_long, ProviderRejectedRequestException)
    assert isinstance(too_long, litellm_transport.NON_RETRYABLE_PROVIDER_ERRORS)
    assert too_long.details == {
        "reason": "provider_context_window_exceeded",
        "retryable": False,
    }
    assert classify_provider_failure(too_long).code == too_long.code


def test_public_errors_carry_the_reason_and_whether_a_retry_can_help():
    rejected = litellm_transport.PROVIDER_REJECTED_REQUEST.to_exception()
    missing = litellm_transport.PROVIDER_MODEL_NOT_FOUND.to_exception()
    down = litellm_transport.PROVIDER_UNAVAILABLE.to_exception()

    assert isinstance(rejected, ProviderRejectedRequestException)
    assert missing.details == {
        "reason": "provider_model_not_found",
        "retryable": False,
    }
    assert down.code == "provider_unavailable"
    assert down.details == {"reason": "provider_unavailable", "retryable": True}
