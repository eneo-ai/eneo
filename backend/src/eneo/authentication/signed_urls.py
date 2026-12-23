import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping
from typing import Any, Literal, cast
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

from eneo.files.file_models import (
    FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    FILE_PROCESSING_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    ContentDisposition,
)
from eneo.main.config import get_settings


def _get_signing_key() -> bytes:
    """The configured signing key; its strength is validated at startup."""
    return get_settings().url_signing_key.encode("utf-8")


SIGNING_KEY = _get_signing_key()

# Token contract version. Every claim below is required; anything older is
# rejected outright because it cannot prove its lifetime or its tenant.
TOKEN_VERSION = 2

FILE_PROCESSING_DOWNLOAD_AUDIENCE = "file_processing_download"
FILE_ORIGINAL_DOWNLOAD_AUDIENCE = "file_original_download"
INFO_BLOB_ORIGINAL_DOWNLOAD_AUDIENCE = "info_blob_original_download"
DOCUMENT_TEMPLATE_DOWNLOAD_AUDIENCE = "document_template_download"
MCP_APP_VIEW_AUDIENCE = "mcp_app_view"
AUDIT_EXPORT_DOWNLOAD_AUDIENCE = "audit_export_download"

# Issued immediately before the browser starts a streaming download.
AUDIT_EXPORT_DOWNLOAD_MAXIMUM_EXPIRY_SECONDS = 60

# Longest life of the link that serves one MCP App view's HTML.
MCP_APP_VIEW_TOKEN_MAXIMUM_EXPIRY_SECONDS = 60 * 60

# How far in the future ``issued_at`` may lie before the token is rejected;
# covers clock skew between replicas without admitting pre-dated tokens.
MAX_FUTURE_ISSUANCE_SECONDS = 60


def _derive_key(purpose: bytes) -> bytes:
    return hmac.new(SIGNING_KEY, purpose, hashlib.sha256).digest()


_FILE_PROCESSING_DOWNLOAD_KEY = _derive_key(b"eneo:file-processing-download:v2")
_FILE_ORIGINAL_DOWNLOAD_KEY = _derive_key(b"eneo:file-original-download:v2")
_INFO_BLOB_ORIGINAL_DOWNLOAD_KEY = _derive_key(b"eneo:info-blob-original-download:v2")
_DOCUMENT_TEMPLATE_DOWNLOAD_KEY = _derive_key(b"eneo:document-template-download:v2")
_MCP_APP_VIEW_KEY = _derive_key(b"eneo:mcp-app-view:v2")
_AUDIT_EXPORT_DOWNLOAD_KEY = _derive_key(b"eneo:audit-export-download:v2")


def _generate_token(
    resource_id: UUID,
    expires_at: int,
    content_disposition: ContentDisposition,
    *,
    signing_key: bytes,
    audience: str,
    tenant_id: UUID,
    resource_claim: str,
    maximum_lifetime_seconds: int,
    issued_at: int | None = None,
    purpose_claims: Mapping[str, str] | None = None,
) -> str:
    """Sign a version-2 download token.

    The lifetime is checked here as well as at the API boundary so no caller
    can mint a link that outlives its purpose's maximum. ``purpose_claims``
    are claims only one purpose's verifier reads; they never replace a claim
    of the contract.
    """
    issued_at = int(time.time()) if issued_at is None else issued_at
    lifetime = expires_at - issued_at
    if lifetime <= 0:
        raise ValueError("A signed download token must expire after it is issued")
    if lifetime > maximum_lifetime_seconds:
        raise ValueError(
            "A signed download token may not live longer than "
            f"{maximum_lifetime_seconds} seconds"
        )

    payload: dict[str, Any] = {
        **(purpose_claims or {}),
        "v": TOKEN_VERSION,
        "aud": audience,
        resource_claim: str(resource_id),
        # Bind the credential to the tenant that owns the resource, so a
        # leaked link cannot be redeemed against another tenant's copy.
        "tenant_id": str(tenant_id),
        "issued_at": issued_at,
        "expires_at": expires_at,
        "content_disposition": content_disposition.value,
    }
    message = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    signature = hmac.new(signing_key, message.encode(), hashlib.sha256).digest()
    signature_b64 = base64.urlsafe_b64encode(signature).decode()
    return f"{message}.{signature_b64}"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_uuid_string(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _verify_token(
    token: str,
    *,
    signing_key: bytes,
    audience: str,
    resource_claim: str,
    maximum_lifetime_seconds: int,
) -> dict[str, Any] | None:
    """Verify signature, contract version, claim types and lifetime.

    Returns the payload only when every required claim is present and well
    formed, the audience matches the verifier's purpose, the token was issued
    before it expires, its lifetime is within the purpose's maximum, it has
    not expired, and it was not issued more than a short skew in the future.
    Anything else, including every token from the previous contract, is
    rejected.
    """
    try:
        message, signature_b64 = token.split(".")
        signature = base64.urlsafe_b64decode(signature_b64)
    except Exception:
        return None
    # Only the canonical encoding of a 32-byte digest is a signature; trailing
    # or substituted characters that decode to the same bytes are rejected.
    if (
        len(signature) != hashlib.sha256().digest_size
        or base64.urlsafe_b64encode(signature).decode() != signature_b64
    ):
        return None

    expected_signature = hmac.new(
        signing_key, message.encode(), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(signature, expected_signature):
        return None

    try:
        payload = json.loads(base64.urlsafe_b64decode(message).decode())
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    claims = cast(dict[str, object], payload)

    if claims.get("v") != TOKEN_VERSION:
        return None
    if claims.get("aud") != audience:
        return None
    if not _is_uuid_string(claims.get(resource_claim)):
        return None
    if not _is_uuid_string(claims.get("tenant_id")):
        return None
    disposition = claims.get("content_disposition")
    if not isinstance(disposition, str) or disposition not in {
        item.value for item in ContentDisposition
    }:
        return None
    issued_at = claims.get("issued_at")
    expires_at = claims.get("expires_at")
    if not _is_int(issued_at) or not _is_int(expires_at):
        return None
    issued_at = cast(int, issued_at)
    expires_at = cast(int, expires_at)
    if issued_at >= expires_at:
        return None
    if expires_at - issued_at > maximum_lifetime_seconds:
        return None

    now = int(time.time())
    if expires_at < now:
        return None
    if issued_at > now + MAX_FUTURE_ISSUANCE_SECONDS:
        return None

    return cast(dict[str, Any], claims)


def generate_signed_token(
    file_id: UUID,
    expires_at: int,
    content_disposition: ContentDisposition,
    tenant_id: UUID,
    *,
    issued_at: int | None = None,
) -> str:
    """Generate a processing-download token (extracted or derived content)."""
    return _generate_token(
        file_id,
        expires_at,
        content_disposition,
        signing_key=_FILE_PROCESSING_DOWNLOAD_KEY,
        audience=FILE_PROCESSING_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="file_id",
        maximum_lifetime_seconds=FILE_PROCESSING_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
    )


def generate_file_original_download_token(
    file_id: UUID,
    expires_at: int,
    content_disposition: ContentDisposition,
    tenant_id: UUID,
    *,
    issued_at: int | None = None,
) -> str:
    """Generate a token that is valid only for exact-original downloads."""
    return _generate_token(
        file_id,
        expires_at,
        content_disposition,
        signing_key=_FILE_ORIGINAL_DOWNLOAD_KEY,
        audience=FILE_ORIGINAL_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="file_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
    )


def generate_info_blob_original_download_token(
    info_blob_id: UUID,
    expires_at: int,
    content_disposition: ContentDisposition,
    tenant_id: UUID,
    *,
    issued_at: int | None = None,
) -> str:
    """Generate a purpose-separated token for an InfoBlob original."""
    return _generate_token(
        info_blob_id,
        expires_at,
        content_disposition,
        signing_key=_INFO_BLOB_ORIGINAL_DOWNLOAD_KEY,
        audience=INFO_BLOB_ORIGINAL_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="info_blob_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
    )


def verify_signed_token(token: str) -> dict[str, Any] | None:
    """Verify a processing-download token."""
    return _verify_token(
        token,
        signing_key=_FILE_PROCESSING_DOWNLOAD_KEY,
        audience=FILE_PROCESSING_DOWNLOAD_AUDIENCE,
        resource_claim="file_id",
        maximum_lifetime_seconds=FILE_PROCESSING_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    )


def verify_file_original_download_token(token: str) -> dict[str, Any] | None:
    """Verify an exact-original token using its purpose-separated key."""
    return _verify_token(
        token,
        signing_key=_FILE_ORIGINAL_DOWNLOAD_KEY,
        audience=FILE_ORIGINAL_DOWNLOAD_AUDIENCE,
        resource_claim="file_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    )


def verify_info_blob_original_download_token(token: str) -> dict[str, Any] | None:
    """Verify an InfoBlob original token and its explicit audience."""
    return _verify_token(
        token,
        signing_key=_INFO_BLOB_ORIGINAL_DOWNLOAD_KEY,
        audience=INFO_BLOB_ORIGINAL_DOWNLOAD_AUDIENCE,
        resource_claim="info_blob_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    )


def generate_mcp_app_view_token(
    view_id: UUID,
    tenant_id: UUID,
    expires_at: int,
    *,
    issued_at: int | None = None,
) -> str:
    """Generate the sole authorizer for serving one MCP App view's HTML.

    The tenant is bound into the token so the content endpoint can refuse a
    leaked token replayed against another tenant's rows.
    """
    return _generate_token(
        view_id,
        expires_at,
        ContentDisposition.INLINE,
        signing_key=_MCP_APP_VIEW_KEY,
        audience=MCP_APP_VIEW_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="view_id",
        maximum_lifetime_seconds=MCP_APP_VIEW_TOKEN_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
    )


def verify_mcp_app_view_token(token: str) -> dict[str, Any] | None:
    """Verify an MCP App view token using its purpose-separated key."""
    return _verify_token(
        token,
        signing_key=_MCP_APP_VIEW_KEY,
        audience=MCP_APP_VIEW_AUDIENCE,
        resource_claim="view_id",
        maximum_lifetime_seconds=MCP_APP_VIEW_TOKEN_MAXIMUM_EXPIRY_SECONDS,
    )


# Route of a signed original-download URL. Two resources serve exact
# originals under the same shape: conversation files (``files``) and knowledge
# documents (``info-blobs``). Everything that recognizes, redacts, restores or
# repairs a reference link keys on this one fragment so the two kinds cannot
# drift apart. Matched host-agnostically because the HMAC token is the sole
# authorizer.
_ORIGINAL_DOWNLOAD_ROUTE = (
    r"/api/v1/(?P<kind>files|info-blobs)/(?P<file_id>[0-9a-fA-F-]{36})"
    r"/original/download"
)
_ORIGINAL_DOWNLOAD_PATH = re.compile(_ORIGINAL_DOWNLOAD_ROUTE + r"/?$")

OriginalReferenceKind = Literal["file", "info_blob"]
_KIND_BY_ROUTE: Mapping[str, OriginalReferenceKind] = {
    "files": "file",
    "info-blobs": "info_blob",
}
_ROUTE_BY_KIND: Mapping[OriginalReferenceKind, str] = {
    "file": "files",
    "info_blob": "info-blobs",
}


def parse_original_reference_url(
    url: str,
) -> tuple[OriginalReferenceKind, UUID, str] | None:
    """Extract ``(kind, resource_id, token)`` from a signed original link.

    Host-agnostic on purpose: the signed token is the sole authorizer, so
    links minted against either the public origin or the tool-facing
    reference base URL both resolve. The inverse of
    :func:`build_signed_original_download_url` and
    :func:`build_signed_info_blob_original_download_url`; the token is not
    verified here.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    match = _ORIGINAL_DOWNLOAD_PATH.search(parts.path)
    if match is None:
        return None
    tokens = parse_qs(parts.query).get("token")
    if not tokens or not tokens[0]:
        return None
    try:
        resource_id = UUID(match.group("file_id"))
    except ValueError:
        return None
    return _KIND_BY_ROUTE[match.group("kind")], resource_id, tokens[0]


def parse_file_reference_url(url: str) -> tuple[UUID, str] | None:
    """Extract ``(file_id, token)`` from a signed conversation-file link.

    Knowledge-document links have the same shape but a different audience
    and reader; callers that may only act on conversation files use this
    narrower parser.
    """
    parsed = parse_original_reference_url(url)
    if parsed is None or parsed[0] != "file":
        return None
    return parsed[1], parsed[2]


_REFERENCE_TOKEN = re.compile(
    r"(?P<prefix>/original/download[^\s?\"'<>]*\?(?:[^\s\"'<>]*?&)?token=)"
    r"[A-Za-z0-9_\-=.]+"
)
REDACTED_TOKEN = "REDACTED"


_REDACTED_REFERENCE_URL = re.compile(
    r"https?://[^\s\"'<>]*?"
    + _ORIGINAL_DOWNLOAD_ROUTE
    + r"/?\?[^\s\"'<>]*?token="
    + REDACTED_TOKEN
    + r"[^\s\"'<>]*"
)


def restore_reference_tokens(value: object, fresh_urls: Mapping[UUID, str]) -> object:
    """Swap redacted reference URLs for this request's freshly minted ones.

    The inverse of :func:`redact_reference_tokens` for replay: history keeps
    tool-call arguments with the token redacted, and a model replaying them
    tends to copy the URL from its own earlier call. Each redacted link to a
    file with a fresh URL in ``fresh_urls`` becomes that URL, so a copied link
    works. The fresh URL is minted for this request anyway and is never
    persisted. Links to files without one stay redacted.
    """
    if isinstance(value, str):

        def fresh(match: re.Match[str]) -> str:
            try:
                file_id = UUID(match.group("file_id"))
            except ValueError:
                return match.group(0)
            return fresh_urls.get(file_id, match.group(0))

        return _REDACTED_REFERENCE_URL.sub(fresh, value)
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        return {
            key: restore_reference_tokens(item, fresh_urls)
            for key, item in mapping.items()
        }
    if isinstance(value, list):
        entries = cast(list[object], value)
        return [restore_reference_tokens(item, fresh_urls) for item in entries]
    return value


def redact_reference_tokens(value: object) -> object:
    """Replace the signed token in every reference URL found in ``value``.

    Strings are scanned for original-download links; dicts and lists are
    walked; other values pass through untouched. Applied to tool-call
    arguments and results before they are persisted or shown, so the
    bearer credential lives only in the request that used it. The URL keeps
    its shape (a placeholder token remains) so later readers can still tell
    a reference apart from a web link.
    """
    if isinstance(value, str):
        return _REFERENCE_TOKEN.sub(rf"\g<prefix>{REDACTED_TOKEN}", value)
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        return {key: redact_reference_tokens(item) for key, item in mapping.items()}
    if isinstance(value, list):
        entries = cast(list[object], value)
        return [redact_reference_tokens(item) for item in entries]
    return value


# The same link inside JSON text that is still being written, where "/" and
# "&" may be escaped ("\/", "&").
_REFERENCE_TOKEN_IN_JSON = re.compile(
    r"(?P<prefix>\\?/original\\?/download[^\s?\"'<>]*\?"
    r"(?:[^\s\"'<>]*?(?:&|\\u0026))?token=)"
    r"[A-Za-z0-9_\-=.]+"
)


def redact_reference_tokens_in_json(text: str) -> str:
    """Replace the signed token of every reference URL in raw JSON ``text``.

    For tool-call arguments forwarded while the model is still writing them,
    before they can be parsed. A token that has only begun is replaced as
    well, so the redacted text of a longer prefix always extends the redacted
    text of a shorter one.
    """
    return _REFERENCE_TOKEN_IN_JSON.sub(rf"\g<prefix>{REDACTED_TOKEN}", text)


_REFERENCE_LINK = re.compile(
    _ORIGINAL_DOWNLOAD_ROUTE + r"/?"
    r"\?(?:[^\s\"'<>]*?&)?token=(?P<token>[A-Za-z0-9_\-=.]+)"
)


# Admission must also recognize tokenless/malformed references. Otherwise a
# model typo can hide a file identity from the conversation boundary check.
_REFERENCE_LOCATION = re.compile(_ORIGINAL_DOWNLOAD_ROUTE + r"(?=$|[/\s?\"'<>])")

# A structured input can have a missing token or a stray final path component.
# This is only for lookup in the already-authorized map, never for HTTP access.
_REPAIRABLE_REFERENCE_PATH = re.compile(
    _ORIGINAL_DOWNLOAD_ROUTE + r"(?P<tail>(?:/[A-Za-z0-9_-]+)?/?)$"
)


def reference_file_ids(value: object, *, include_redacted: bool = False) -> set[UUID]:
    """File ids of every signed reference link found anywhere in ``value``.

    Walks strings, dicts and lists like :func:`redact_reference_tokens`, so a
    link nested in an argument object or embedded in longer text is found.
    Strings are percent-decoded first: the download route decodes its path, so
    an encoded link reaches the same file. Shape only, no verification. A
    redacted link carries no credential and is skipped unless asked for.
    With ``include_redacted``, admission also sees tokenless/malformed references.
    """
    file_ids: set[UUID] = set()
    if isinstance(value, str):
        pattern = _REFERENCE_LOCATION if include_redacted else _REFERENCE_LINK
        for match in pattern.finditer(unquote(value)):
            if not include_redacted and match.group("token") == REDACTED_TOKEN:
                continue
            try:
                file_ids.add(UUID(match.group("file_id")))
            except ValueError:
                continue
        return file_ids
    if isinstance(value, dict):
        entries = list(cast(dict[object, object], value).values())
    elif isinstance(value, list):
        entries = cast(list[object], value)
    else:
        return file_ids
    for item in entries:
        file_ids |= reference_file_ids(item, include_redacted=include_redacted)
    return file_ids


def reference_kinds(value: object) -> set[OriginalReferenceKind]:
    """Which kinds of original the reference links in ``value`` point at.

    Shape only, tokenless and malformed links included, like
    :func:`reference_file_ids` with ``include_redacted``. Lets infrastructure
    phrase a hint by what was referenced (a conversation file, a knowledge
    document) without resolving anything.
    """
    kinds: set[OriginalReferenceKind] = set()
    if isinstance(value, str):
        for match in _REFERENCE_LOCATION.finditer(unquote(value)):
            kinds.add(_KIND_BY_ROUTE[match.group("kind")])
        return kinds
    if isinstance(value, dict):
        entries = list(cast(dict[object, object], value).values())
    elif isinstance(value, list):
        entries = cast(list[object], value)
    else:
        return kinds
    for item in entries:
        kinds |= reference_kinds(item)
    return kinds


def looks_like_reference_url(url: str) -> bool:
    """Whether ``url`` has the shape of a signed attachment reference.

    Shape only, no verification: lets infrastructure recognize a reference in
    tool arguments (e.g. to hint at the built-in reader when an external tool
    fails) without authorizing anything.
    """
    return parse_original_reference_url(url) is not None


def verify_eneo_original_reference(
    url: str, *, tenant_id: UUID
) -> tuple[OriginalReferenceKind, UUID] | None:
    """The kind and id behind a signed original link that Eneo itself issued.

    For admitting links that arrive from outside the trusted completion layer
    (a tool result). The token must verify under the audience that matches
    the route, name the resource in the path and belong to ``tenant_id``, so
    a provider cannot smuggle a foreign or forged link into a conversation's
    reference map. Shape, signature and claims only; no database access.
    """
    parsed = parse_original_reference_url(url)
    if parsed is None:
        return None
    kind, resource_id, token = parsed
    if kind == "file":
        payload = verify_file_original_download_token(token)
        claim = "file_id"
    else:
        payload = verify_info_blob_original_download_token(token)
        claim = "info_blob_id"
    if payload is None:
        return None
    if payload.get(claim) != str(resource_id):
        return None
    if payload.get("tenant_id") != str(tenant_id):
        return None
    return kind, resource_id


def build_signed_original_download_url(
    file_id: UUID,
    base_url: str,
    expires_in: int,
    tenant_id: UUID,
    content_disposition: ContentDisposition = ContentDisposition.ATTACHMENT,
) -> str:
    """Build an absolute signed URL for an exact-original download.

    Used where there is no ``Request`` object (e.g. the completion layer minting
    file references for MCP tools), so ``base_url`` must be a configured origin
    (no trailing slash). ``expires_in`` is clamped to the original-download
    token maximum so a config value cannot extend a leaked URL's lifetime.
    """
    expires_in = max(
        1, min(expires_in, FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS)
    )
    issued_at = int(time.time())
    token = generate_file_original_download_token(
        file_id=file_id,
        expires_at=issued_at + expires_in,
        content_disposition=content_disposition,
        tenant_id=tenant_id,
        issued_at=issued_at,
    )
    return (
        f"{base_url.rstrip('/')}/api/v1/files/{file_id}/original/download/"
        f"?token={token}"
    )


def build_signed_info_blob_original_download_url(
    info_blob_id: UUID,
    base_url: str,
    expires_in: int,
    tenant_id: UUID,
    content_disposition: ContentDisposition = ContentDisposition.ATTACHMENT,
) -> str:
    """Build an absolute signed URL for a knowledge document's original.

    The knowledge-document twin of :func:`build_signed_original_download_url`:
    same clamp, same shape, purpose-separated token. Minted by internal tools
    that hand a document to a provider, so ``base_url`` is the configured
    reference origin, never a request host.
    """
    expires_in = max(
        1, min(expires_in, FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS)
    )
    issued_at = int(time.time())
    token = generate_info_blob_original_download_token(
        info_blob_id=info_blob_id,
        expires_at=issued_at + expires_in,
        content_disposition=content_disposition,
        tenant_id=tenant_id,
        issued_at=issued_at,
    )
    route = _ROUTE_BY_KIND["info_blob"]
    return (
        f"{base_url.rstrip('/')}/api/v1/{route}/{info_blob_id}/original/download/"
        f"?token={token}"
    )


def generate_audit_export_download_token(
    job_id: UUID,
    expires_at: int,
    tenant_id: UUID,
    *,
    access_session_id: str,
    actor_id: UUID | None,
    issued_at: int | None = None,
) -> str:
    """Authorize one completed export without adopting an ambient cookie.

    The token names the audit access session it was issued under, so the
    download is refused once that session has ended and is recorded with the
    session's reason. ``actor_id`` is the user the download is recorded for;
    a caller without a user row has none.
    """
    purpose_claims = {"access_session_id": access_session_id}
    if actor_id is not None:
        purpose_claims["actor_id"] = str(actor_id)
    return _generate_token(
        job_id,
        expires_at,
        ContentDisposition.ATTACHMENT,
        signing_key=_AUDIT_EXPORT_DOWNLOAD_KEY,
        audience=AUDIT_EXPORT_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="job_id",
        maximum_lifetime_seconds=AUDIT_EXPORT_DOWNLOAD_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
        purpose_claims=purpose_claims,
    )


def verify_audit_export_download_token(token: str) -> dict[str, Any] | None:
    """The claims of a valid export token, which always name an access session
    and name an actor only as a user id."""
    claims = _verify_token(
        token,
        signing_key=_AUDIT_EXPORT_DOWNLOAD_KEY,
        audience=AUDIT_EXPORT_DOWNLOAD_AUDIENCE,
        resource_claim="job_id",
        maximum_lifetime_seconds=AUDIT_EXPORT_DOWNLOAD_MAXIMUM_EXPIRY_SECONDS,
    )
    if claims is None:
        return None
    access_session_id = claims.get("access_session_id")
    if not isinstance(access_session_id, str) or not access_session_id:
        return None
    if "actor_id" in claims and not _is_uuid_string(claims["actor_id"]):
        return None
    return claims


def generate_document_template_download_token(
    template_id: UUID,
    expires_at: int,
    tenant_id: UUID,
    *,
    issued_at: int | None = None,
) -> str:
    """A token valid only for one document template of one tenant."""
    return _generate_token(
        template_id,
        expires_at,
        ContentDisposition.ATTACHMENT,
        signing_key=_DOCUMENT_TEMPLATE_DOWNLOAD_KEY,
        audience=DOCUMENT_TEMPLATE_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="template_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
        issued_at=issued_at,
    )


def verify_document_template_download_token(token: str) -> dict[str, Any] | None:
    return _verify_token(
        token,
        signing_key=_DOCUMENT_TEMPLATE_DOWNLOAD_KEY,
        audience=DOCUMENT_TEMPLATE_DOWNLOAD_AUDIENCE,
        resource_claim="template_id",
        maximum_lifetime_seconds=FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS,
    )


def build_signed_document_template_url(
    template_id: UUID, base_url: str, expires_in: int, tenant_id: UUID
) -> str:
    """The signed link the tool runtime fetches a document template through.

    It ends in ``/original/download/`` like a file reference, so the token
    redaction that keeps signed links out of stored tool calls covers it, while
    the file-id patterns never mistake it for a conversation file.
    """
    expires_in = max(
        1, min(expires_in, FILE_ORIGINAL_SIGNED_URL_MAXIMUM_EXPIRY_SECONDS)
    )
    issued_at = int(time.time())
    token = generate_document_template_download_token(
        template_id,
        expires_at=issued_at + expires_in,
        tenant_id=tenant_id,
        issued_at=issued_at,
    )
    return (
        f"{base_url.rstrip('/')}/api/v1/document-templates/{template_id}"
        f"/original/download/?token={token}"
    )


def use_current_file_references(value: Any, current_urls: Mapping[UUID, str]) -> Any:
    """Bind exact tool URL inputs to this request's authorized reference links.

    Models can copy an older/damaged token, omit it, or append a stray path
    component. The trusted completion layer supplies current links only for
    accessible conversation files. Match file identity, origin and the original
    download route; replace the entire URL, never mint credentials from model input,
    attach a token to a foreign host, or resolve arbitrary URLs in prose.
    The original-download endpoint still performs its normal authorization.
    """
    if isinstance(value, str):
        if not value.startswith(("https://", "http://")):
            return value
        # Do not rewrite embedded prose or let urlsplit silently strip controls.
        if re.search(r"[\s\x00-\x1f\x7f\"'<>]", value):
            return value
        try:
            supplied = urlsplit(value)
            match = _REPAIRABLE_REFERENCE_PATH.search(supplied.path)
            current = current_urls.get(UUID(match.group("file_id"))) if match else None
            if current is None or match is None:
                return value
            trusted = urlsplit(current)
        except ValueError:
            return value
        if (
            supplied.scheme == trusted.scheme
            and supplied.netloc == trusted.netloc
            and supplied.path[: match.start("tail")] == trusted.path.rstrip("/")
            and not supplied.fragment
        ):
            return current
        return value
    if isinstance(value, dict):
        return {
            key: use_current_file_references(item, current_urls)
            for key, item in cast(dict[str, Any], value).items()
        }
    if isinstance(value, list):
        return [
            use_current_file_references(item, current_urls)
            for item in cast(list[Any], value)
        ]
    return value
