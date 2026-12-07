"""The OpenAPI document marks group chats deprecated in favour of specialists."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from eneo.conversations.conversation_models import (
    ConversationRequest,
    PreflightRequest,
)
from eneo.group_chat.presentation.deprecation import GROUP_CHAT_DEPRECATION_NOTE
from eneo.server.main import get_application

GROUP_CHAT_OPERATIONS = {
    ("/api/v1/group-chats/{id}/", "get"),
    ("/api/v1/group-chats/{id}/", "patch"),
    ("/api/v1/group-chats/{id}/", "delete"),
    ("/api/v1/group-chats/{id}/publish/", "post"),
    ("/api/v1/spaces/{id}/applications/group-chats/", "post"),
}

GROUP_CHAT_ID_QUERY_PARAMETERS = {
    ("/api/v1/conversations/", "get"),
    ("/api/v1/analysis/conversation-insights/", "get"),
    ("/api/v1/analysis/conversation-insights/", "post"),
    ("/api/v1/analysis/conversation-insights/sessions/", "get"),
}

DEPRECATED_SCHEMA_PROPERTIES = {
    ("ConversationRequest", "group_chat_id"),
    ("PreflightRequest", "group_chat_id"),
}


@pytest.fixture(scope="module")
def openapi_spec() -> dict[str, Any]:
    return get_application().openapi()


def _operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (path, method): operation
        for path, methods in spec["paths"].items()
        for method, operation in methods.items()
    }


def test_group_chat_routes_are_deprecated_and_name_the_replacement(
    openapi_spec: dict[str, Any],
):
    operations = _operations(openapi_spec)
    # A new group chat route has to be listed here, so it cannot miss the flag.
    group_chat_routes = {key for key in operations if "group-chats" in key[0]}
    assert group_chat_routes == GROUP_CHAT_OPERATIONS

    for key in sorted(GROUP_CHAT_OPERATIONS):
        operation = operations[key]
        assert operation.get("deprecated") is True, key
        assert GROUP_CHAT_DEPRECATION_NOTE in operation["description"], key


def test_group_chat_id_query_parameters_are_deprecated(
    openapi_spec: dict[str, Any],
):
    operations = _operations(openapi_spec)
    with_group_chat_id = {
        key: parameter
        for key, operation in operations.items()
        for parameter in operation.get("parameters", [])
        if parameter["name"] == "group_chat_id"
    }
    assert set(with_group_chat_id) == GROUP_CHAT_ID_QUERY_PARAMETERS

    for key, parameter in sorted(with_group_chat_id.items()):
        assert parameter.get("deprecated") is True, key
        assert GROUP_CHAT_DEPRECATION_NOTE in parameter["description"], key


def test_group_chat_schema_fields_are_deprecated(openapi_spec: dict[str, Any]):
    schemas = openapi_spec["components"]["schemas"]

    for schema_name, field in sorted(DEPRECATED_SCHEMA_PROPERTIES):
        prop = schemas[schema_name]["properties"][field]
        assert prop.get("deprecated") is True, (schema_name, field)
        assert GROUP_CHAT_DEPRECATION_NOTE in prop["description"], (schema_name, field)


def test_space_group_chat_list_names_the_replacement_without_the_flag(
    openapi_spec: dict[str, Any],
):
    # Clients read this list for as long as group chats exist; a schema flag
    # would mark every read as deprecated in generated client types.
    prop = openapi_spec["components"]["schemas"]["Applications"]["properties"][
        "group_chats"
    ]

    assert "deprecated" not in prop
    assert GROUP_CHAT_DEPRECATION_NOTE in prop["description"]


@pytest.mark.parametrize("model", [ConversationRequest, PreflightRequest])
def test_reading_group_chat_id_emits_no_warning(
    model: type[ConversationRequest] | type[PreflightRequest],
):
    # Warnings are errors in this suite, so a runtime deprecation on the field
    # would fail every caller that still sends group_chat_id.
    group_chat_id = uuid4()
    request = model(group_chat_id=group_chat_id, question="Hello?")

    assert request.group_chat_id == group_chat_id
