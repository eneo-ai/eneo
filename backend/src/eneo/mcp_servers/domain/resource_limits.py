"""Limits on an MCP resource, shared by Eneo's own servers and its MCP client.

An adversarial MCP server can emit arbitrarily large `text` / `_meta` payloads,
so the client caps both before they reach persistence or citation rendering.
Eneo's own servers must fit within the same limits, or lose the end of the text.
"""

RESOURCE_TEXT_MAX_BYTES = 8 * 1024
RESOURCE_META_MAX_BYTES = 16 * 1024


def utf8_prefix(text: str, max_bytes: int) -> str:
    """Keep complete characters only, even when the limit splits a code point."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")
