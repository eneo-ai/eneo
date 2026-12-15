"""The image a model provider hands over, as checked bytes.

A provider answers with the image itself or with an address to fetch it from.
That address comes out of the provider's answer, so whoever runs the provider
chooses where the backend connects. ``download_image`` therefore:

- accepts http and https only, with a host and no user;
- connects only to addresses ``PROVIDER_POLICY`` allows: private networks yes,
  never link-local, metadata or IPv4-in-IPv6 addresses, and this machine only
  in development (``loopback_allowed``). The shared session's resolver checks
  the addresses a name resolves to; aiohttp never resolves an IP literal, so
  ``_check_url`` checks those, reading the URL as aiohttp reads it (yarl);
- does not follow redirects, so a 3xx cannot move the request elsewhere;
- reads at most ``max_bytes``.

``image_mime_type`` tells whether bytes are an image a model may produce. It is
asked for every answer, fetched or inline, so nothing else is kept as an image.

Every refusal raises ``ImageDownloadError`` with a fixed message that names no
address and repeats nothing that was fetched.
"""

import ipaddress

import aiohttp
from yarl import URL

from eneo.crawler.destination_policy import DisallowedDestination
from eneo.main.aiohttp_client import (
    PROVIDER_POLICY,
    aiohttp_client,
    loopback_allowed,
)
from eneo.main.config import LOOPBACK_HOSTS

_CHUNK_BYTES = 64 * 1024

REFUSED_ADDRESS_MESSAGE = (
    "The image model answered with an image address that is not allowed."
)
DOWNLOAD_FAILED_MESSAGE = "The image model's image could not be downloaded."
TOO_LARGE_MESSAGE = "The image model's image is too large."


class ImageDownloadError(ValueError):
    """The image could not be fetched from the address the provider gave."""


def image_mime_type(data: bytes) -> str | None:
    """The MIME type of PNG, JPEG or WebP bytes, else ``None``."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _check_url(url: str) -> None:
    try:
        parts = URL(url)
        host = parts.raw_host
        port = parts.port
    except ValueError as exc:  # UnicodeError is one too.
        raise ImageDownloadError(REFUSED_ADDRESS_MESSAGE) from exc
    if (
        parts.scheme not in ("http", "https")
        or not host
        or port is None
        or parts.raw_user is not None
        or parts.raw_password is not None
    ):
        raise ImageDownloadError(REFUSED_ADDRESS_MESSAGE)
    if host in LOOPBACK_HOSTS:
        if not loopback_allowed():
            raise ImageDownloadError(REFUSED_ADDRESS_MESSAGE)
        return
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        return  # A name: the session's resolver checks its addresses.
    if not PROVIDER_POLICY.allows(literal):
        raise ImageDownloadError(REFUSED_ADDRESS_MESSAGE)


async def download_image(url: str, *, timeout: float, max_bytes: int) -> bytes:
    """The bytes at ``url``, at most ``max_bytes`` within ``timeout`` seconds."""
    _check_url(url)
    session = aiohttp_client()
    try:
        async with session.get(
            url,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as response:
            if response.status != 200:
                raise ImageDownloadError(DOWNLOAD_FAILED_MESSAGE)
            if (response.content_length or 0) > max_bytes:
                raise ImageDownloadError(TOO_LARGE_MESSAGE)
            body = bytearray()
            async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
                body += chunk
                if len(body) > max_bytes:
                    raise ImageDownloadError(TOO_LARGE_MESSAGE)
            return bytes(body)
    except DisallowedDestination as exc:
        raise ImageDownloadError(REFUSED_ADDRESS_MESSAGE) from exc
    except (aiohttp.ClientError, TimeoutError) as exc:
        # Includes aiohttp refusing a host before it connects, such as a
        # legacy numeric IPv4 form (2130706433, 127.1, 0177.0.0.1).
        raise ImageDownloadError(DOWNLOAD_FAILED_MESSAGE) from exc
