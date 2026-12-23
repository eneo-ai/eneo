"""Fetching the image a model provider answered with as an address.

The rules are checked against real aiohttp servers on 127.0.0.1 through the
real shared session, so the redirect, size and resolver checks run in aiohttp
as they do in production.
"""

import socket
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from aiohttp import web

from eneo.crawler import destination_policy
from eneo.internal_mcp.image_download import (
    DOWNLOAD_FAILED_MESSAGE,
    REFUSED_ADDRESS_MESSAGE,
    TOO_LARGE_MESSAGE,
    ImageDownloadError,
    download_image,
    image_mime_type,
)
from eneo.main.aiohttp_client import aiohttp_client
from eneo.main.config import get_settings, set_settings

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
LIMITS = {"timeout": 5, "max_bytes": 1024}


@pytest.fixture
def in_environment() -> Iterator[Callable[[str], None]]:
    """Run in one ENVIRONMENT; only development lets an image be on this
    machine."""
    original = get_settings()

    def use(environment: str) -> None:
        set_settings(original.model_copy(update={"environment": environment}))

    yield use
    set_settings(original)


@pytest.fixture
async def session(monkeypatch, in_environment) -> AsyncIterator[Callable[[str], None]]:
    """Start the real shared session in one ENVIRONMENT."""
    monkeypatch.setattr(aiohttp_client, "session", None)

    def start(environment: str) -> None:
        in_environment(environment)
        aiohttp_client.start()

    try:
        yield start
    finally:
        await aiohttp_client.stop()


class _Recorder:
    """A session that records each request instead of sending it."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def get(self, url: str, **kwargs: Any) -> None:
        self.sent.append(url)


@asynccontextmanager
async def _serve(routes: dict[str, Any]) -> AsyncIterator[tuple[int, list[str]]]:
    """Serve ``routes`` on 127.0.0.1; yields the port and the paths requested."""
    seen: list[str] = []

    async def handle(request: web.Request) -> web.StreamResponse:
        seen.append(request.path)
        answer = routes[request.path]
        return await answer(request) if callable(answer) else answer

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.bind(("127.0.0.1", 0))
    server_socket.listen(16)
    await web.SockSite(runner, server_socket).start()
    try:
        yield server_socket.getsockname()[1], seen
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(
    ("data", "mime_type"),
    [
        (PNG, "image/png"),
        (b"\xff\xd8\xff\xe0jfif", "image/jpeg"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"<html><body>a page</body></html>", None),
        (b'{"status": "ok"}', None),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", None),
        (b"", None),
    ],
)
def test_only_png_jpeg_and_webp_bytes_are_images(data, mime_type):
    assert image_mime_type(data) == mime_type


async def test_an_image_on_this_machine_is_fetched_in_development(session):
    session("development")
    async with _serve({"/image": web.Response(body=PNG)}) as (port, seen):
        fetched = await download_image(f"http://127.0.0.1:{port}/image", **LIMITS)
    assert fetched == PNG
    assert seen == ["/image"]


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:{port}/image", "http://localhost:{port}/image"]
)
async def test_this_machine_is_refused_outside_development(session, url):
    session("production")
    async with _serve({"/image": web.Response(body=PNG)}) as (port, seen):
        with pytest.raises(ImageDownloadError, match=REFUSED_ADDRESS_MESSAGE):
            await download_image(url.format(port=port), **LIMITS)
    assert seen == []


@pytest.mark.parametrize(
    "url",
    [
        # Link-local and cloud metadata addresses, and IPv4 inside IPv6.
        "http://169.254.169.254/latest/meta-data",
        "https://[fd00:ec2::254]/latest/meta-data",
        "http://100.100.100.200/latest/meta-data",
        "http://[::ffff:127.0.0.1]/image",
        "http://0.0.0.0/image",
        # Full-width dots: aiohttp reads these as 169.254.169.254 and connects
        # without resolving, so the resolver never sees them.
        "http://169。254。169。254/latest/meta-data",
        # Not an address on the web, or one that carries a user.
        "file:///etc/passwd",
        "ftp://images.example/1.png",
        "https://user:secret@images.example/1.png",
        "https:///no-host",
        # A URL aiohttp cannot read.
        "https://images.example:bad/1.png",
        "https://[invalid/1.png",
    ],
)
@pytest.mark.parametrize("environment", ["production", "development"])
async def test_refused_addresses_are_never_requested(
    in_environment, monkeypatch, url, environment
):
    in_environment(environment)
    recorder = _Recorder()
    monkeypatch.setattr(aiohttp_client, "session", recorder)
    with pytest.raises(ImageDownloadError, match=REFUSED_ADDRESS_MESSAGE):
        await download_image(url, **LIMITS)
    assert recorder.sent == []


@pytest.mark.parametrize("environment", ["production", "development"])
async def test_a_name_that_resolves_to_this_machine_is_refused(
    session, monkeypatch, environment
):
    """The check is on the addresses a connection uses, so a public name that
    resolves (or rebinds) to loopback is refused in either mode."""

    class _ToLoopback:
        async def resolve(self, host: str, port: int = 0, family: int = 0) -> list:
            return [
                {
                    "hostname": host,
                    "host": "127.0.0.1",
                    "port": port,
                    "family": socket.AF_INET,
                    "proto": 0,
                    "flags": socket.AI_NUMERICHOST,
                }
            ]

        async def close(self) -> None:
            return None

    monkeypatch.setattr(destination_policy, "DefaultResolver", _ToLoopback)
    session(environment)
    with pytest.raises(ImageDownloadError, match=REFUSED_ADDRESS_MESSAGE):
        await download_image("https://images.example/1.png", **LIMITS)


async def test_a_redirect_is_not_followed(session):
    session("development")
    routes = {
        "/image": web.Response(status=302, headers={"Location": "/elsewhere"}),
        "/elsewhere": web.Response(body=PNG),
    }
    async with _serve(routes) as (port, seen):
        with pytest.raises(ImageDownloadError, match=DOWNLOAD_FAILED_MESSAGE):
            await download_image(f"http://127.0.0.1:{port}/image", **LIMITS)
    assert seen == ["/image"]


@pytest.mark.parametrize("declared", [True, False])
async def test_an_image_above_the_limit_is_refused(session, declared):
    session("development")
    body = PNG + b"x" * LIMITS["max_bytes"]

    async def large(request: web.Request) -> web.StreamResponse:
        if declared:
            return web.Response(body=body)
        response = web.StreamResponse()  # chunked: no Content-Length
        await response.prepare(request)
        for start in range(0, len(body), 256):
            await response.write(body[start : start + 256])
        return response

    async with _serve({"/image": large}) as (port, _):
        with pytest.raises(ImageDownloadError, match=TOO_LARGE_MESSAGE):
            await download_image(f"http://127.0.0.1:{port}/image", **LIMITS)


async def test_an_error_answer_is_a_failed_download_that_repeats_nothing(session):
    session("development")
    routes = {"/image": web.Response(status=404, text="internal detail")}
    async with _serve(routes) as (port, _):
        with pytest.raises(ImageDownloadError) as failed:
            await download_image(f"http://127.0.0.1:{port}/image", **LIMITS)
    assert str(failed.value) == DOWNLOAD_FAILED_MESSAGE


async def test_an_unreachable_address_is_a_failed_download(session):
    session("development")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    with pytest.raises(ImageDownloadError, match=DOWNLOAD_FAILED_MESSAGE):
        await download_image(f"http://127.0.0.1:{port}/image", **LIMITS)
