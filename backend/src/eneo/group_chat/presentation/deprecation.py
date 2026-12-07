"""How the API marks group chats as deprecated in favour of specialists.

Group chats keep working unchanged; the OpenAPI document only tells clients
what to build new setups on. Model fields carry the flag through
``json_schema_extra``: pydantic's ``Field(deprecated=...)`` warns on every
attribute read, and the test suite turns warnings into errors.
"""

from pydantic import JsonValue

GROUP_CHAT_DEPRECATION_NOTE = "Deprecated: use an assistant with specialists instead."

DEPRECATED_JSON_SCHEMA: dict[str, JsonValue] = {"deprecated": True}


def deprecated_description(description: str) -> str:
    """``description`` followed by the note that says what to use instead."""
    return f"{description} {GROUP_CHAT_DEPRECATION_NOTE}"
