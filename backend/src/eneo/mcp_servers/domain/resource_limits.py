"""Wire limits shared by MCP resource producers and the receiving client."""

import json

RESOURCE_TEXT_MAX_BYTES = 8 * 1024
RESOURCE_META_MAX_BYTES = 16 * 1024


def utf8_prefix(text: str, max_bytes: int) -> str:
    """Keep complete characters only, even when the limit splits a code point."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def resource_meta_bytes(meta: object) -> int:
    """Count exactly what the client admits, including JSON escapes."""
    return len(json.dumps(meta).encode("utf-8"))
