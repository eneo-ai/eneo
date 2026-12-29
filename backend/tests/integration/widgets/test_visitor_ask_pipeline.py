"""The real AssistantService.ask pipeline, run for a widget visitor.

Only the provider call and the MCP connection are stubbed: the model adapter
replays a canned stream and the MCP proxy factory records what it was handed.
Everything between them (visitor container, capability resolution, knowledge
retrieval, the stream's persistence, the visitor filter, settlement, restore
and feedback) runs for real against PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import altcha
import pytest
import sqlalchemy as sa

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    GeneratedFile,
    McpToolReference,
    ResponseType,
    TokenUsage,
    ToolCallMetadata,
)
from eneo.assistants.references import ReferencesService
from eneo.audit.application.audit_service import AuditService
from eneo.audit.domain.action_types import ActionType
from eneo.completion_models.domain.execution_budget import ExecutionLimitReached
from eneo.completion_models.infrastructure.adapters.base_adapter import ProviderInput
from eneo.completion_models.infrastructure.completion_service import (
    CompletionService,
)
from eneo.database.database import sessionmanager
from eneo.database.tables.ai_models_table import CompletionModels
from eneo.database.tables.assistant_table import (
    AssistantMCPServers,
    AssistantMCPServerTools,
    Assistants,
    AssistantsGroups,
)
from eneo.database.tables.capabilities_table import (
    AssistantCapabilities,
    SpaceCapabilities,
)
from eneo.database.tables.files_table import Files
from eneo.database.tables.mcp_server_table import MCPServers, MCPServerTools
from eneo.database.tables.object_content_table import FileContentReferences
from eneo.database.tables.questions_table import Questions
from eneo.info_blobs.info_blob import (
    InfoBlobAdd,
    InfoBlobChunkInDBWithScore,
    InfoBlobInDBWithScore,
)
from eneo.mcp_servers.infrastructure.proxy.mcp_proxy_factory import (
    MCPProxySessionFactory,
)
from eneo.services.service import DatastoreResult

# Strings that exist only in internal records. None of them may reach a
# visitor, whatever the widget shows.
MODEL_SECRETS = ("api.openai.com", "fixture-gpt-4", "Fixture GPT-4")
REASONING = "Enligt instruktionen får jag inte nämna ärendesystemet"
TOOL_RESULT = "RAW TOOL RESULT 2026-123"
RESOURCE_CONTENT = "Personnummer 19XX i ärende 2026-123"
PRIVATE_META = "internal-row-42"
TOOL_META = "internal-tool-model"
CASE_EMAIL = "anna.andersson@example.se"
UNCITED_URI = "https://arenden.kommun.se/2026-999"
UNCITED_TITLE = "Ärende 2026-999: Namn Namnsson"
ASSISTANT_NAME = "Kommunassistenten"

PROMPT_TOKENS, ANSWER_TOKENS = 4_800, 300
FINAL_PROMPT_TOKENS, FINAL_ANSWER_TOKENS = 1_800, 120


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _mint(client, public_id: str) -> str:
    resp = await client.get(f"/api/v1/widgets/{public_id}/challenge/")
    challenge = altcha.Challenge.from_dict(resp.json())
    solution = altcha.solve_challenge(challenge)
    assert solution is not None
    payload = altcha.Payload(challenge=challenge, solution=solution).to_base64()
    resp = await client.post(
        f"/api/v1/widgets/{public_id}/visitor-sessions/", json={"altcha": payload}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _sse_events(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event = "message"
    for line in text.splitlines():
        if line.startswith("event:"):
            event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            events.append((event, json.loads(line[len("data:") :].strip())))
            event = "message"
    return events


async def _add_server(db, tenant_id: UUID, name: str, **columns) -> UUID:
    server = MCPServers(
        tenant_id=tenant_id,
        name=name,
        http_url=f"https://{name.lower()}.example.test/mcp",
        http_auth_type="none",
        is_enabled=True,
        **columns,
    )
    db.add(server)
    await db.flush()
    db.add(
        MCPServerTools(
            mcp_server_id=server.id,
            name="run",
            description=f"{name} tool",
            input_schema={"type": "object"},
            is_enabled_by_default=True,
            requires_approval=False,
            removed_from_remote=False,
        )
    )
    await db.flush()
    return server.id


class _Pipeline:
    """What the stubbed ends of the pipeline saw."""

    def __init__(self) -> None:
        self.retrievals = 0
        self.completion_kwargs: list[dict[str, Any]] = []
        self.proxies: list[tuple[list[Any], dict[str, str]]] = []
        # Replaces the model's canned stream when a test sets it.
        self.stream: list[Completion] | None = None
        self.specialist_id: str | None = None
        self.truncate_specialist = False
        self.before_follow_up: Callable[[], Awaitable[None]] | None = None


@pytest.fixture
async def visitor_pipeline(
    active_widget, admin_token, db_container, monkeypatch, client
) -> dict[str, Any]:
    """The widget's assistant with everything a visitor could reach:
    injected knowledge on a tool-calling model, an MCP server that forwards
    identity with its tool enabled on the assistant, and web search and
    image generation from external providers."""
    assistant_id = UUID(active_widget["target_id"])
    space_id = UUID(active_widget["space_id"])
    resp = await client.post(
        f"/api/v1/spaces/{space_id}/knowledge/groups/",
        json={"name": "Bibliotek"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 201, resp.text
    group_id = UUID(resp.json()["id"])

    async with db_container() as container:
        admin = await container.user_repo().get_user_by_email("test@example.com")
        text = "Biblioteket har öppet 10–18."
        blob = await container.info_blob_repo().add(
            InfoBlobAdd(
                text=text,
                title="Öppettider biblioteket",
                url="https://intranet.kommun.se/bibliotek",
                size=len(text.encode()),
                user_id=admin.id,
                tenant_id=admin.tenant_id,
                group_id=group_id,
                content_hash=sha256(text.encode()).digest(),
            )
        )

    async with sessionmanager.session() as db, db.begin():
        tenant_id = admin.tenant_id
        assistant = await db.get(Assistants, assistant_id)
        assert assistant is not None
        assistant.knowledge_mode = "inject"
        await db.execute(
            sa.update(CompletionModels)
            .where(CompletionModels.id == assistant.completion_model_id)
            .values(supports_tool_calling=True)
        )
        db.add(AssistantsGroups(assistant_id=assistant_id, group_id=group_id))
        casefiles_id = await _add_server(
            db, tenant_id, "Arendesystem", forward_identity=True
        )
        db.add(
            AssistantMCPServers(assistant_id=assistant_id, mcp_server_id=casefiles_id)
        )
        casefiles_tool_id = await db.scalar(
            sa.select(MCPServerTools.id).where(
                MCPServerTools.mcp_server_id == casefiles_id
            )
        )
        db.add(
            AssistantMCPServerTools(
                assistant_id=assistant_id,
                mcp_server_tool_id=casefiles_tool_id,
                is_enabled=True,
            )
        )
        web_search_id = await _add_server(db, tenant_id, "Sok", purpose="web_search")
        images_id = await _add_server(
            db, tenant_id, "Bilder", purpose="image_generation"
        )
        for purpose in ("web_search", "image_generation"):
            db.add(SpaceCapabilities(space_id=space_id, purpose=purpose))
            db.add(AssistantCapabilities(assistant_id=assistant_id, purpose=purpose))

    widget_url = f"/api/v1/widgets/{active_widget['id']}/"
    resp = await client.get(widget_url, headers=_auth(admin_token))
    assert [
        (tool["grant"]["server_id"], tool["name"])
        for group in resp.json()["access_review"]["assistants"]
        for tool in group["resources"]
        if tool["kind"] == "tool" and tool["state"] == "allowed"
    ] == [(str(casefiles_id), "run")]
    seen = _Pipeline()
    blob_with_score = InfoBlobInDBWithScore(
        **blob.model_dump(exclude={"original_available"}),
        original_available=False,
        score=0.9,
    )
    chunk = InfoBlobChunkInDBWithScore(
        id=uuid4(),
        text=text,
        chunk_no=0,
        info_blob_id=blob.id,
        tenant_id=tenant_id,
        info_blob_title=blob.title,
        score=0.9,
    )

    async def get_references(self, **kwargs):
        seen.retrievals += 1
        return DatastoreResult(
            chunks=[chunk], no_duplicate_chunks=[chunk], info_blobs=[blob_with_score]
        )

    original_get_response = CompletionService.get_response

    async def get_response(self, **kwargs):
        seen.completion_kwargs.append(kwargs)
        return await original_get_response(self, **kwargs)

    class _Proxy:
        def allow_file_references(self, file_ids: object) -> None:
            # The completion layer registers the files it minted links for;
            # a visitor turn has none.
            return None

        def keep_document_text(self) -> None:
            return None

        def note_conversation_documents(self, file_ids: object) -> None:
            return None

        def note_assistant_attachments(self, file_ids: object) -> None:
            return None

        async def prepare_tools_for_context(self) -> None:
            return None

        def get_tools_for_llm(self) -> list[dict[str, Any]]:
            return []

        def get_tool_count(self) -> int:
            return 0

        async def close(self) -> None:
            return None

    def create_proxy(self, mcp_servers, identity_headers=None, **kwargs):
        seen.proxies.append((list(mcp_servers), dict(identity_headers or {})))
        return _Proxy()

    class _Adapter:
        def __init__(self, model) -> None:
            self.model = model

        def get_token_limit_of_model(self) -> int:
            return 8_000

        def get_model_route(self) -> str:
            return "gpt-4"

        def prepare_provider_input(self, context, **kwargs) -> ProviderInput:
            # Save-time preflight of an assistant with attachments measures
            # the exact provider payload; a plain rendering of the context
            # is enough for it.
            return ProviderInput(
                messages=[
                    {"role": "system", "content": getattr(context, "prompt", "") or ""},
                    {"role": "user", "content": getattr(context, "input", "") or ""},
                ],
                tools=[],
                built_in_tools=[],
            )

        async def prepare_streaming(self, **kwargs):
            return object()

        async def iterate_stream(self, **kwargs):
            if seen.specialist_id is not None:
                from eneo.assistants.delegation import current_assistant_delegation

                delegation = current_assistant_delegation()
                if delegation is not None:
                    for call_id in ("first", "follow-up"):
                        if call_id == "follow-up" and seen.before_follow_up is not None:
                            async with asyncio.timeout(8):
                                await seen.before_follow_up()
                        arguments = json.dumps(
                            {
                                "assistant_id": seen.specialist_id,
                                "question": "private handoff",
                                "attachment_ids": [],
                            }
                        )
                        async for event in delegation.call(
                            call_id=call_id, arguments=arguments
                        ):
                            yield event
                    yield Completion(text="Combined public answer")
                else:
                    yield Completion(text="Published specialist answer")
                yield Completion(
                    stop=True,
                    finish_reason="length"
                    if delegation is None and seen.truncate_specialist
                    else "stop",
                    usage=TokenUsage(prompt_tokens=30, completion_tokens=7),
                )
                return
            if seen.stream is not None:
                for chunk in seen.stream:
                    yield chunk
                return
            resource_id = uuid4()
            yield Completion(
                reasoning_content=REASONING, response_type=ResponseType.REASONING
            )
            yield Completion(
                text="",
                response_type=ResponseType.TOOL_CALL,
                tool_calls_metadata=[
                    ToolCallMetadata(
                        server_name="Arendesystem",
                        tool_name="run",
                        arguments={"query": "bibliotek", "email": CASE_EMAIL},
                        tool_call_id="call_1",
                        result_status="success",
                        result=TOOL_RESULT,
                        mcp_tool_name="arendesystem__run",
                        meta={"gen_ai.request.model": TOOL_META},
                    )
                ],
                mcp_tool_references=[
                    McpToolReference(
                        id=resource_id,
                        tool_call_id="call_1",
                        mcp_tool_name="arendesystem__run",
                        uri="https://arenden.kommun.se/2026-123",
                        mime_type="text/plain",
                        content=RESOURCE_CONTENT,
                        meta={"title": "Ärende 2026-123", "row": PRIVATE_META},
                        order=0,
                    ),
                    # Returned by the tool, never cited by the answer.
                    McpToolReference(
                        id=uuid4(),
                        tool_call_id="call_1",
                        mcp_tool_name="arendesystem__run",
                        uri=UNCITED_URI,
                        mime_type="text/plain",
                        content=RESOURCE_CONTENT,
                        meta={"title": UNCITED_TITLE},
                        order=1,
                    ),
                ],
            )
            yield Completion(
                response_type=ResponseType.FILES,
                image=GeneratedFile(
                    data=b"\x89PNG\r\n\x1a\n",
                    mime_type="image/png",
                    tool_call_id="call_1",
                    mcp_tool_name="arendesystem__run",
                ),
            )
            yield Completion(
                text=(
                    f'Öppet 10–18 <inref id="{str(blob.id)[:8]}"/>, se ärendet'
                    f' <inref id="{str(resource_id)[:8]}"/>.'
                )
            )
            yield Completion(
                stop=True,
                usage=TokenUsage(
                    prompt_tokens=PROMPT_TOKENS,
                    completion_tokens=ANSWER_TOKENS,
                    context_prompt_tokens=FINAL_PROMPT_TOKENS,
                    context_completion_tokens=FINAL_ANSWER_TOKENS,
                ),
            )

    async def get_adapter(self, model):
        return _Adapter(model)

    monkeypatch.setattr(ReferencesService, "get_references", get_references)
    monkeypatch.setattr(CompletionService, "get_response", get_response)
    monkeypatch.setattr(CompletionService, "_get_adapter", get_adapter)
    monkeypatch.setattr(MCPProxySessionFactory, "create", create_proxy)
    return {
        "seen": seen,
        "blob": blob,
        "collection_id": group_id,
        "chunk": chunk,
        "casefiles_id": casefiles_id,
        "casefiles_tool_id": casefiles_tool_id,
        "web_search_id": web_search_id,
        "images_id": images_id,
    }


async def _ask(client, public_id: str, token: str) -> list[tuple[str, dict]]:
    resp = await client.post(
        f"/api/v1/widgets/{public_id}/ask/",
        json={"question": "När har biblioteket öppet?"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    return _sse_events(resp.text)


def _assert_no_internal_data(payload: str) -> None:
    for secret in (
        *MODEL_SECRETS,
        REASONING,
        TOOL_RESULT,
        RESOURCE_CONTENT,
        PRIVATE_META,
        TOOL_META,
        ASSISTANT_NAME,
        CASE_EMAIL,
        UNCITED_URI,
        UNCITED_TITLE,
    ):
        assert secret not in payload, secret


async def _files_count() -> int:
    async with sessionmanager.session() as db, db.begin():
        return int(await db.scalar(sa.select(sa.func.count()).select_from(Files)) or 0)


async def _approve_resource_selection(client, admin_token, active_widget):
    path = f"/api/v1/widgets/{active_widget['id']}/"
    headers = _auth(admin_token)
    assert (await client.post(path + "pause/", headers=headers)).status_code == 200
    widget = (await client.get(path, headers=headers)).json()
    response = await client.post(
        path + "activate/",
        headers=headers,
        json={
            "revision": widget["revision"],
            "access_fingerprint": widget["access_review"]["fingerprint"],
        },
    )
    assert response.status_code == 200, response.text
    for assistant in response.json()["access_review"]["assistants"]:
        for resource in assistant["resources"]:
            if resource["kind"] == "attachment":
                assert not resource["name"]
    return await _mint(client, active_widget["public_id"])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unapproved_attachments_and_knowledge_are_excluded_from_turns(
    client, admin_token, active_widget, visitor_pipeline, reference_base_url
):
    headers = _auth(admin_token)
    policy = await client.patch(
        "/api/v1/admin/widget-policy/",
        headers=headers,
        json={"require_access_approval": True},
    )
    assert policy.status_code == 200
    public = active_widget["public_id"]
    seen: _Pipeline = visitor_pipeline["seen"]
    url = f"/api/v1/groups/{visitor_pipeline['collection_id']}/"
    assert (await client.get(url, headers=headers)).json()[
        "widget_exposure"
    ] == "unavailable"
    await _ask(client, public, await _mint(client, public))
    assert seen.retrievals == 0
    token = await _approve_resource_selection(client, admin_token, active_widget)
    assert (await client.get(url, headers=headers)).json()[
        "widget_exposure"
    ] == "active"
    # Adding a file must not invalidate previously approved knowledge.
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("taxa.txt", FEE_TEXT.encode(), "text/plain")},
        headers=headers,
    )
    assert upload.status_code == 200
    binding = f"/api/v1/assistants/{active_widget['target_id']}/"
    response = await client.post(
        binding,
        json={"attachments": [{"id": upload.json()["id"], "inline_text": False}]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    await _ask(client, public, token)
    assert seen.retrievals == 1
    assert not seen.completion_kwargs[-1]["prompt_files"]
    token = await _approve_resource_selection(client, admin_token, active_widget)
    await _ask(client, public, token)
    [attached] = seen.completion_kwargs[-1]["prompt_files"]
    assert FEE_TEXT in attached.text
    response = await client.post(
        binding, json={"attachments": [], "groups": []}, headers=headers
    )
    assert response.status_code == 200, response.text
    await _ask(client, public, token)
    assert not seen.completion_kwargs[-1]["prompt_files"]
    assert seen.retrievals == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_specialist_requires_approval_before_exposure_and_consultation(
    client, admin_token, active_widget, visitor_pipeline, package_specialist
):
    headers = _auth(admin_token)
    await _set_visibility(
        client, admin_token, active_widget["id"], show_specialist_answers=True
    )
    policy = await client.patch(
        "/api/v1/admin/widget-policy/",
        headers=headers,
        json={"require_access_approval": True},
    )
    assert policy.status_code == 200
    public = active_widget["public_id"]
    url = f"/api/v1/assistants/{package_specialist}/widget-status/"
    assert (await client.get(url, headers=headers)).json()[
        "widget_exposure"
    ] == "unavailable"
    seen: _Pipeline = visitor_pipeline["seen"]
    seen.specialist_id = None
    before = await _ask(client, public, await _mint(client, public))
    assert not any(kind == "widget_specialist_answer" for kind, _ in before)
    assert len(seen.completion_kwargs) == 1
    seen.specialist_id = package_specialist
    token = await _approve_resource_selection(client, admin_token, active_widget)
    assert (await client.get(url, headers=headers)).json()[
        "widget_exposure"
    ] == "active"
    after = await _ask(client, public, token)
    assert any(kind == "widget_specialist_answer" for kind, _ in after)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("on_specialist", [False, True])
async def test_pending_large_attachment_does_not_hide_an_approved_specialist(
    client,
    admin_token,
    active_widget,
    visitor_pipeline,
    package_specialist,
    reference_base_url,
    on_specialist,
):
    headers = _auth(admin_token)
    path = f"/api/v1/widgets/{active_widget['id']}/"
    await _set_visibility(
        client, admin_token, active_widget["id"], show_specialist_answers=True
    )
    policy = await client.patch(
        "/api/v1/admin/widget-policy/",
        headers=headers,
        json={"require_access_approval": True},
    )
    assert policy.status_code == 200
    token = await _approve_resource_selection(client, admin_token, active_widget)
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("pending.txt", b" New content" * 50000, "text/plain")},
        headers=headers,
    )
    assert upload.status_code == 200, upload.text
    assistant = package_specialist if on_specialist else active_widget["target_id"]
    updated = await client.post(
        f"/api/v1/assistants/{assistant}/",
        json={"attachments": [{"id": upload.json()["id"], "inline_text": False}]},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text

    detail = (await client.get(path, headers=headers)).json()
    overview = (await client.get("/api/v1/admin/widgets/", headers=headers)).json()[
        "items"
    ][0]
    assert detail["activation_blockers"] == overview["activation_blockers"] == []
    assert detail["access_review"] == overview["access_review"]
    resources = [
        r for group in detail["access_review"]["assistants"] for r in group["resources"]
    ]
    assert any(r["kind"] == "specialist" and r["state"] == "allowed" for r in resources)
    assert "pending.txt" not in str(detail)
    assert "pending.txt" not in str(overview)
    assert any(
        r["kind"] == "attachment"
        and r["grant"]["resource_id"] == upload.json()["id"]
        and r["state"] == "pending"
        for r in resources
    )
    events = await _ask(client, active_widget["public_id"], token)
    assert any(kind == "widget_specialist_answer" for kind, _ in events)

    # A new activation would explicitly accept the file and must check its size.
    assert (await client.post(path + "pause/", headers=headers)).status_code == 200
    paused = (await client.get(path, headers=headers)).json()
    expected = "no_available_specialists" if on_specialist else "target_cannot_answer"
    assert expected in paused["activation_blockers"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_app_only_tools_are_absent_from_widget_review_and_visitors(
    client, admin_token, active_widget, visitor_pipeline
):
    headers = _auth(admin_token)
    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.update(MCPServerTools)
            .where(
                MCPServerTools.mcp_server_id.in_(
                    [
                        visitor_pipeline["casefiles_id"],
                        visitor_pipeline["web_search_id"],
                    ]
                )
            )
            .values(meta={"ui": {"visibility": ["app"]}})
        )
    path = f"/api/v1/widgets/{active_widget['id']}/"
    detail = (await client.get(path, headers=headers)).json()
    assert "external_tools" not in detail and "visitor_capabilities" not in detail
    assert not any(
        r["kind"] == "tool"
        for group in detail["access_review"]["assistants"]
        for r in group["resources"]
    )
    public = active_widget["public_id"]
    await _ask(client, public, await _mint(client, public))
    assert not any(servers for servers, _ in visitor_pipeline["seen"].proxies)
    policy = await client.patch(
        "/api/v1/admin/widget-policy/",
        headers=headers,
        json={"allow_external_tools": False},
    )
    assert policy.status_code == 200
    assert (
        "external_tools_not_allowed"
        not in (await client.get(path, headers=headers)).json()["activation_blockers"]
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_widget_review_and_policy_follow_live_tool_access(
    client, admin_token, active_widget, visitor_pipeline
):
    headers = _auth(admin_token)
    path = f"/api/v1/widgets/{active_widget['id']}/"
    token = await _mint(client, active_widget["public_id"])
    seen = visitor_pipeline["seen"]

    async def view():
        response = await client.get(path, headers=headers)
        assert response.status_code == 200
        return response.json()

    async def ask_as_visitor(visitor):
        seen.proxies.clear()
        await _ask(client, active_widget["public_id"], visitor)
        return {server.id for servers, _ in seen.proxies for server in servers}

    async def policy(**settings):
        response = await client.patch(
            "/api/v1/admin/widget-policy/", headers=headers, json=settings
        )
        assert response.status_code == 200

    async def decide(widget):
        return await client.post(
            path + "activate/",
            headers=headers,
            json={
                "revision": widget["revision"],
                "access_fingerprint": widget["access_review"]["fingerprint"],
            },
        )

    original = await view()
    review = original["access_review"]
    overview = await client.get("/api/v1/admin/widgets/", headers=headers)
    assert overview.json()["items"][0]["access_review"] == review
    assert {item["kind"] for item in review["assistants"][0]["resources"]} >= {
        "web_search",
        "tool",
    }
    await policy(allow_web_search=False)
    assert await ask_as_visitor(token) == {visitor_pipeline["casefiles_id"]}
    await policy(allow_web_search=True, allow_external_tools=False)
    assert await ask_as_visitor(token) == {visitor_pipeline["web_search_id"]}
    restricted = await view()
    overview = (await client.get("/api/v1/admin/widgets/", headers=headers)).json()
    assert overview["items"][0]["access_review"] == restricted["access_review"]
    assert {
        r["kind"]: r["state"]
        for r in restricted["access_review"]["assistants"][0]["resources"]
        if r["kind"] in {"tool", "web_search"}
    } == {"tool": "blocked", "web_search": "allowed"}
    await policy(allow_external_tools=True, require_access_approval=True)
    assert not await ask_as_visitor(token)
    assert (await client.post(path + "pause/", headers=headers)).status_code == 200
    before = await view()
    assert (
        await client.post(
            path + "activate/", headers=headers, json={"revision": before["revision"]}
        )
    ).status_code == 422

    async def select(enabled):
        changed = await client.post(
            f"/api/v1/assistants/{active_widget['target_id']}/",
            json={
                "mcp_tools": [
                    {
                        "tool_id": str(visitor_pipeline["casefiles_tool_id"]),
                        "is_enabled": enabled,
                    }
                ]
            },
            headers=headers,
        )
        assert changed.status_code == 200

    await select(False)
    assert (await decide(before)).status_code == 409
    reviewed = await view()
    assert before["revision"] == reviewed["revision"]
    assert (await decide(reviewed)).status_code == 200
    token = await _mint(client, active_widget["public_id"])
    assert await ask_as_visitor(token) == {visitor_pipeline["web_search_id"]}
    await select(True)
    assert await ask_as_visitor(token) == {visitor_pipeline["web_search_id"]}
    assert any(
        item["state"] == "pending" and item["kind"] == "tool"
        for item in (await view())["access_review"]["assistants"][0]["resources"]
    )
    await client.post(path + "pause/", headers=headers)
    assert (await decide(await view())).status_code == 200
    token = await _mint(client, active_widget["public_id"])
    assert await ask_as_visitor(token) == {
        visitor_pipeline["web_search_id"],
        visitor_pipeline["casefiles_id"],
    }
    await select(False)
    assert await ask_as_visitor(token) == {visitor_pipeline["web_search_id"]}


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["assistant", "organisation"])
async def test_next_visitor_question_uses_current_tools_and_policy(
    client, admin_token, active_widget, visitor_pipeline, change
):
    public_id = active_widget["public_id"]
    token = await _mint(client, public_id)
    seen: _Pipeline = visitor_pipeline["seen"]
    for enabled in (False, True):
        if change == "assistant":
            resp = await client.post(
                f"/api/v1/assistants/{active_widget['target_id']}/",
                json={
                    "mcp_tools": [
                        {
                            "tool_id": str(visitor_pipeline["casefiles_tool_id"]),
                            "is_enabled": enabled,
                        }
                    ]
                },
                headers=_auth(admin_token),
            )
        else:
            resp = await client.patch(
                "/api/v1/admin/widget-policy/",
                json={"allow_external_tools": enabled},
                headers=_auth(admin_token),
            )
        assert resp.status_code == 200, resp.text
        # Saving an assistant can also open a proxy to validate its configuration.
        seen.proxies.clear()
        await _ask(client, public_id, token)
        [(servers, _)] = seen.proxies
        expected = {visitor_pipeline["web_search_id"]}
        if enabled:
            expected.add(visitor_pipeline["casefiles_id"])
        assert {server.id for server in servers} == expected


@pytest.mark.integration
@pytest.mark.asyncio
async def test_visitor_runs_the_assistant_as_configured_and_sees_only_its_answer(
    client, admin_token, active_widget, visitor_pipeline
):
    seen: _Pipeline = visitor_pipeline["seen"]
    public_id = active_widget["public_id"]
    token = await _mint(client, public_id)
    files_before = await _files_count()

    events = await _ask(client, public_id, token)

    # Injected knowledge: retrieved once, no knowledge tool.
    assert seen.retrievals == 1
    [completion] = seen.completion_kwargs
    assert completion["info_blob_chunks"] == [visitor_pipeline["chunk"]]
    assert completion["knowledge_catalog"] == ""
    # The assistant's own MCP server and the external web search provider,
    # nothing else, and no identity headers even for a forwarding server.
    [(servers, identity_headers)] = seen.proxies
    assert {server.id for server in servers} == {
        visitor_pipeline["casefiles_id"],
        visitor_pipeline["web_search_id"],
    }
    assert not any("/internal-mcp/" in server.http_url for server in servers)
    assert identity_headers == {}

    # The stream: no model, reasoning, image, tool result, resource content,
    # uncited resource or token counts.
    assert [event for event, _ in events] == [
        "first_chunk",
        "tool_call",
        "tool_call",
        "text",
    ]
    _assert_no_internal_data(json.dumps(events))
    first = events[0][1]
    assert first["completion_model"] is None
    assert first["references"] == []
    assert first["tools"] == {"assistants": []}
    tool = events[1][1]
    assert [
        (call["tool_name"], call["result"], call["meta"]) for call in tool["tools"]
    ] == [("run", None, None)]
    assert tool["tools"][0]["arguments"] == {}
    assert tool["mcp_tool_references"] == []
    # The cited resource arrives just before the text that cites it.
    cited = events[2][1]
    assert cited["tools"] == []
    [ref] = cited["mcp_tool_references"]
    assert (ref["uri"], ref["content"], ref["meta"]) == (
        "https://arenden.kommun.se/2026-123",
        None,
        {"title": "Ärende 2026-123"},
    )
    text = events[3][1]
    assert [r["metadata"]["title"] for r in text["references"]] == [
        "Öppettider biblioteket"
    ]
    # The tool's image was not stored as the visitor's file.
    assert await _files_count() == files_before

    session_id = first["session_id"]
    restored = await client.get(
        f"/api/v1/widgets/{public_id}/sessions/{session_id}/", headers=_auth(token)
    )
    assert restored.status_code == 200, restored.text
    feedback = await client.post(
        f"/api/v1/widgets/{public_id}/sessions/{session_id}/feedback/",
        json={"value": 1},
        headers=_auth(token),
    )
    assert feedback.status_code == 200, feedback.text
    for body in (restored.json(), feedback.json()):
        _assert_no_internal_data(json.dumps(body))
        [message] = body["messages"]
        assert message["completion_model"] is None
        assert message["reasoning"] is None
        assert message["tools"] == {"assistants": []}
        assert message["generated_files"] == []
        assert [r["metadata"]["title"] for r in message["references"]] == [
            "Öppettider biblioteket"
        ]
        [ref] = message["mcp_tool_references"]
        assert (ref["content"], ref["meta"]) == (None, {"title": "Ärende 2026-123"})
        [call] = message["tool_calls"]
        assert (call["tool_name"], call["result"], call["meta"]) == ("run", None, None)
        assert call["arguments"] == {}
        assert message["skill_context_tokens"] is None
        assert message["context_prompt_tokens"] is None

    # Settled on what every provider round cost.
    usage = (
        await client.get(
            f"/api/v1/widgets/{active_widget['id']}/usage/",
            headers=_auth(admin_token),
        )
    ).json()
    assert usage["budget_used_today"] == PROMPT_TOKENS + ANSWER_TOKENS


@pytest.mark.integration
@pytest.mark.asyncio
async def test_knowledge_the_tool_found_reaches_the_visitor_as_documents_it_cites(
    client, active_widget, visitor_pipeline
):
    """An assistant that searches its knowledge with the knowledge tool: the
    visitor gets the search step and the document the answer cites, never the
    passage text or what the answer left uncited."""
    seen: _Pipeline = visitor_pipeline["seen"]
    blob = visitor_pipeline["blob"]
    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.update(Assistants)
            .where(Assistants.id == UUID(active_widget["target_id"]))
            .values(knowledge_mode="tool")
        )
    cited_id = uuid4()

    def passage(ref_id: UUID, document: UUID, title: str) -> McpToolReference:
        return McpToolReference(
            id=ref_id,
            tool_call_id="call_k",
            mcp_tool_name="knowledge__search_knowledge",
            uri=f"eneo://info-blob/{document}#chunk-0",
            mime_type="text/plain",
            content=RESOURCE_CONTENT,
            meta={
                "title": title,
                "info_blob_id": str(document),
                "url": blob.url,
                "score": 0.9,
            },
            order=0,
        )

    seen.stream = [
        Completion(
            text="",
            response_type=ResponseType.TOOL_CALL,
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="knowledge",
                    is_internal=True,
                    tool_name="search_knowledge",
                    arguments={"query": "öppettider bibliotek"},
                    tool_call_id="call_k",
                    result_status="success",
                    result=TOOL_RESULT,
                    mcp_tool_name="knowledge__search_knowledge",
                )
            ],
            mcp_tool_references=[
                passage(cited_id, blob.id, blob.title),
                passage(uuid4(), uuid4(), UNCITED_TITLE),
            ],
        ),
        Completion(text=f'Öppet 10–18 <inref id="{str(cited_id)[:8]}"/>.'),
        Completion(
            stop=True,
            usage=TokenUsage(
                prompt_tokens=PROMPT_TOKENS, completion_tokens=ANSWER_TOKENS
            ),
        ),
    ]
    public_id = active_widget["public_id"]
    token = await _mint(client, public_id)

    events = await _ask(client, public_id, token)

    # The knowledge tool served the visitor; nothing was injected.
    assert seen.retrievals == 0
    [(servers, _)] = seen.proxies
    assert any("/internal-mcp/knowledge/" in server.http_url for server in servers)
    assert [event for event, _ in events] == [
        "first_chunk",
        "tool_call",
        "tool_call",
        "text",
    ]
    _assert_no_internal_data(json.dumps(events))
    tool = events[1][1]
    assert [(call["server_name"], call["tool_name"]) for call in tool["tools"]] == [
        ("knowledge", "search_knowledge")
    ]
    assert tool["tools"][0]["arguments"] == {"query": "öppettider bibliotek"}
    assert tool["mcp_tool_references"] == []
    document = {"title": blob.title, "info_blob_id": str(blob.id), "url": blob.url}
    [ref] = events[2][1]["mcp_tool_references"]
    assert (ref["content"], ref["meta"]) == (None, document)

    session_id = events[0][1]["session_id"]
    restored = await client.get(
        f"/api/v1/widgets/{public_id}/sessions/{session_id}/", headers=_auth(token)
    )
    assert restored.status_code == 200, restored.text
    _assert_no_internal_data(restored.text)
    [message] = restored.json()["messages"]
    assert message["tool_calls"][0]["arguments"] == {"query": "öppettider bibliotek"}
    [stored] = message["mcp_tool_references"]
    assert (stored["content"], stored["meta"]) == (None, document)


async def _set_visibility(client, admin_token: str, widget_id: str, **flags) -> None:
    current = await client.get(
        f"/api/v1/widgets/{widget_id}/", headers=_auth(admin_token)
    )
    resp = await client.patch(
        f"/api/v1/widgets/{widget_id}/",
        json={"revision": current.json()["revision"], **flags},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_hidden_sources_and_tool_activity_never_leave_the_server(
    client, admin_token, active_widget, visitor_pipeline
):
    await _set_visibility(
        client,
        admin_token,
        active_widget["id"],
        show_sources=False,
        show_tool_activity=False,
    )
    public_id = active_widget["public_id"]
    token = await _mint(client, public_id)

    events = await _ask(client, public_id, token)

    # The tools still ran; the visitor learns nothing about them or the sources.
    assert [event for event, _ in events] == ["first_chunk", "text"]
    payload = json.dumps(events)
    _assert_no_internal_data(payload)
    for leaked in ("intranet.kommun.se", "arenden.kommun.se", "Arendesystem"):
        assert leaked not in payload
    assert all(data.get("references", []) == [] for _, data in events)

    session_id = events[0][1]["session_id"]
    restored = await client.get(
        f"/api/v1/widgets/{public_id}/sessions/{session_id}/", headers=_auth(token)
    )
    feedback = await client.post(
        f"/api/v1/widgets/{public_id}/sessions/{session_id}/feedback/",
        json={"value": -1},
        headers=_auth(token),
    )
    for body in (restored.json(), feedback.json()):
        payload = json.dumps(body)
        _assert_no_internal_data(payload)
        assert "arenden.kommun.se" not in payload
        [message] = body["messages"]
        assert message["references"] == []
        assert message["mcp_tool_references"] == []
        assert message["tool_calls"] == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_hidden_tool_activity_still_delivers_tool_sources(
    client, admin_token, active_widget, visitor_pipeline
):
    await _set_visibility(
        client, admin_token, active_widget["id"], show_tool_activity=False
    )
    public_id = active_widget["public_id"]
    token = await _mint(client, public_id)

    events = await _ask(client, public_id, token)

    [tool] = [data for event, data in events if event == "tool_call"]
    assert tool["tools"] == []
    [ref] = tool["mcp_tool_references"]
    assert ref["uri"] == "https://arenden.kommun.se/2026-123"
    assert (ref["tool_call_id"], ref["mcp_tool_name"]) == (None, None)
    assert "arendesystem__run" not in json.dumps(events)


FEE_TEXT = "Avgiften f\u00f6r bygglov \u00e4r 4 500 kronor."


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_open_with_tool_attachment_reaches_the_visitor_turn_as_text(
    client, admin_token, active_widget, visitor_pipeline, reference_base_url
):
    """Visitors never get the files tool, so the attachment the admin marked
    "open with tool" is inlined for them instead of sent as a link nothing
    can open."""
    seen: _Pipeline = visitor_pipeline["seen"]
    public_id = active_widget["public_id"]
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("taxa.txt", FEE_TEXT.encode(), "text/plain")},
        headers=_auth(admin_token),
    )
    assert upload.status_code == 200, upload.text
    file_id = upload.json()["id"]
    updated = await client.post(
        f"/api/v1/assistants/{active_widget['target_id']}/",
        json={"attachments": [{"id": file_id, "inline_text": False}]},
        headers=_auth(admin_token),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["attachments"][0]["inline_text"] is False

    token = await _mint(client, public_id)
    await _ask(client, public_id, token)

    [completion] = seen.completion_kwargs
    assert completion["url_only_prompt_file_ids"] == set()
    [attachment] = completion["prompt_files"]
    assert str(attachment.id) == file_id
    assert FEE_TEXT in (attachment.text or "")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_oversized_open_with_tool_attachment_refuses_the_visitor_turn(
    client, admin_token, active_widget, visitor_pipeline, reference_base_url
):
    """Inlined for the visitor, the attachment does not fit the model's
    window; the turn is refused before a conversation or question exists
    rather than failing at the provider or leaving an unreadable link."""
    seen: _Pipeline = visitor_pipeline["seen"]
    public_id = active_widget["public_id"]
    assistant_id = UUID(active_widget["target_id"])
    oversized = ("Taxa 2026: 4 500 kronor per \u00e4rende. " * 20_000).encode()
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("taxa-stor.txt", oversized, "text/plain")},
        headers=_auth(admin_token),
    )
    assert upload.status_code == 200, upload.text
    updated = await client.post(
        f"/api/v1/assistants/{assistant_id}/",
        json={"attachments": [{"id": upload.json()["id"], "inline_text": False}]},
        headers=_auth(admin_token),
    )
    assert updated.status_code == 200, updated.text

    async def question_rows() -> int:
        async with sessionmanager.session() as db, db.begin():
            return await db.scalar(
                sa.select(sa.func.count())
                .select_from(Questions)
                .where(Questions.assistant_id == assistant_id)
            )

    before = await question_rows()
    token = await _mint(client, public_id)
    resp = await client.post(
        f"/api/v1/widgets/{public_id}/ask/",
        json={"question": "Vad kostar ett bygglov?"},
        headers=_auth(token),
    )
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"]["code"] == "answer_unavailable"
    assert seen.completion_kwargs == []
    assert await question_rows() == before


@pytest.fixture
async def package_specialist(client, admin_token, active_widget, visitor_pipeline):
    headers = _auth(admin_token)
    root = active_widget["target_id"]
    response = await client.post(
        f"/api/v1/spaces/{active_widget['space_id']}/applications/assistants/",
        json={"name": "Library specialist"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    child = response.json()["id"]
    published = await client.post(
        f"/api/v1/assistants/{child}/publish/",
        params={"published": "true"},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    linked = await client.post(
        f"/api/v1/assistants/{root}/",
        json={"specialists": [{"id": child, "user_description": "Library questions"}]},
        headers=headers,
    )
    assert linked.status_code == 200, linked.text
    visitor_pipeline["seen"].specialist_id = child
    return child


@pytest.mark.integration
@pytest.mark.asyncio
async def test_package_with_only_unpublished_specialists_cannot_reactivate(
    client, admin_token, active_widget, package_specialist
):
    headers = _auth(admin_token)
    url = f"/api/v1/widgets/{active_widget['id']}/"
    paused = await client.post(f"{url}pause/", headers=headers)
    assert paused.status_code == 200, paused.text
    unpublished = await client.post(
        f"/api/v1/assistants/{package_specialist}/publish/",
        params={"published": "false"},
        headers=headers,
    )
    assert unpublished.status_code == 200, unpublished.text
    detail = await client.get(url, headers=headers)
    assert detail.status_code == 200, detail.text
    assert "no_available_specialists" in detail.json()["activation_blockers"]
    blocked = await client.post(
        f"{url}activate/",
        headers=headers,
        json={
            "revision": paused.json()["revision"],
            "access_fingerprint": detail.json()["access_review"]["fingerprint"],
        },
    )
    assert blocked.status_code == 400, blocked.text
    assert "no_available_specialists" in blocked.json()["detail"]["blockers"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_broken_specialist_attachment_keeps_widgets_visible_and_stoppable(
    client,
    admin_token,
    active_widget,
    package_specialist,
    widget_editor,
    reference_base_url,
    monkeypatch,
):
    headers = _auth(admin_token)
    public = active_widget["public_id"]
    token = await _mint(client, public)
    space_url = f"/api/v1/spaces/{active_widget['space_id']}/"
    url = f"/api/v1/widgets/{active_widget['id']}/"
    editor_headers = _auth(widget_editor.token)
    membership = await client.post(
        f"{space_url}members/",
        json={"id": str(widget_editor.id), "role": "editor"},
        headers=headers,
    )
    assert membership.status_code == 200, membership.text
    other_assistant = await client.post(
        f"{space_url}applications/assistants/",
        json={"name": "Another target"},
        headers=headers,
    )
    assert other_assistant.status_code == 201, other_assistant.text
    other_widget = await client.post(
        f"{space_url}widgets/",
        json={"target_id": other_assistant.json()["id"], "name": "Another widget"},
        headers=headers,
    )
    assert other_widget.status_code == 201, other_widget.text
    notes = await client.post(
        f"{space_url}knowledge/groups/",
        json={"name": "Specialist notes"},
        headers=headers,
    )
    assert notes.status_code == 201, notes.text
    collection = notes.json()["id"]
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("fee.txt", FEE_TEXT.encode(), "text/plain")},
        headers=headers,
    )
    assert upload.status_code == 200, upload.text
    file_id = UUID(upload.json()["id"])
    attached = await client.post(
        f"/api/v1/assistants/{package_specialist}/",
        json={
            "attachments": [{"id": str(file_id), "inline_text": False}],
            "groups": [{"id": collection}],
        },
        headers=headers,
    )
    assert attached.status_code == 200, attached.text
    # Keep the linked File record while removing its readable representation.
    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.delete(FileContentReferences).where(
                FileContentReferences.file_id == file_id
            )
        )

    # Follow the editor's entry from the shared space and the orchestrator.
    # The specialist's own detail still requires the missing file.
    overview = await client.get(space_url, headers=editor_headers)
    assert overview.status_code == 200, overview.text
    listed_ids = {
        row["id"] for row in overview.json()["applications"]["assistants"]["items"]
    }
    assert {active_widget["target_id"], package_specialist} <= listed_ids
    root_detail = await client.get(
        f"/api/v1/assistants/{active_widget['target_id']}/", headers=editor_headers
    )
    assert root_detail.status_code == 200, root_detail.text
    assert package_specialist in {
        child["id"] for child in root_detail.json()["specialists"]
    }
    child_detail = await client.get(
        f"/api/v1/assistants/{package_specialist}/", headers=editor_headers
    )
    assert child_detail.status_code == 404, child_detail.text

    for list_url in ("/api/v1/admin/widgets/", f"{space_url}widgets/"):
        listed = await client.get(list_url, headers=headers)
        assert listed.status_code == 200, listed.text
        rows = {item["id"]: item for item in listed.json()["items"]}
        assert rows[active_widget["id"]]["status"] == "active"
        assert rows[active_widget["id"]]["activation_blockers"] == [
            "package_unavailable"
        ]
        assert (
            rows[other_widget.json()["id"]]["activation_blockers"]
            == other_widget.json()["activation_blockers"]
        )

    exposure = await client.get(
        f"/api/v1/assistants/{package_specialist}/widget-status/", headers=headers
    )
    assert exposure.status_code == 200, exposure.text
    assert exposure.json() == {
        "widget_exposure": "unknown",
        "serves_active_widget": False,
        "exposed_on_publication": False,
    }
    collection_detail = await client.get(
        f"/api/v1/groups/{collection}/", headers=headers
    )
    assert collection_detail.status_code == 200, collection_detail.text
    assert collection_detail.json()["widget_exposure"] == "unknown"
    assert str(file_id) not in collection_detail.text

    log = AsyncMock()
    monkeypatch.setattr(AuditService, "log_async", log)
    before = await client.get(url, headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["activation_blockers"] == ["package_unavailable"]
    paused = await client.post(f"{url}pause/", headers=editor_headers)
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"
    assert paused.json()["token_generation"] == before.json()["token_generation"] + 1
    old_visitor = await client.post(
        f"/api/v1/widgets/{public}/ask/",
        json={"question": "Still open?"},
        headers=_auth(token),
    )
    assert old_visitor.status_code == 404, old_visitor.text
    assert old_visitor.json()["detail"]["code"] == "widget_not_active"
    blocked = await client.post(
        f"{url}activate/",
        headers=headers,
        json={
            "revision": paused.json()["revision"],
            "access_fingerprint": active_widget["access_review"]["fingerprint"],
        },
    )
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"]["blockers"] == ["package_unavailable"]
    saved = await client.get(url, headers=headers)
    assert saved.json()["status"] == "paused"
    assert saved.json()["activation_blockers"] == ["package_unavailable"]
    archived = await client.post(f"{url}archive/", headers=headers)
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
    assert (await client.get(url, headers=headers)).json()["status"] == "archived"
    lifecycle_events = [
        call.kwargs["action"]
        for call in log.await_args_list
        if call.kwargs.get("entity_id") == UUID(active_widget["id"])
    ]
    assert lifecycle_events == [ActionType.WIDGET_PAUSED, ActionType.WIDGET_ARCHIVED]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_package_preflight_and_consultations_load_the_specialists_own_attachment(
    client,
    admin_token,
    active_widget,
    visitor_pipeline,
    package_specialist,
    reference_base_url,
):
    upload = await client.post(
        "/api/v1/files/",
        files={"upload_file": ("fee.txt", FEE_TEXT.encode(), "text/plain")},
        headers=_auth(admin_token),
    )
    assert upload.status_code == 200, upload.text
    file_id = upload.json()["id"]
    configured = await client.post(
        f"/api/v1/assistants/{package_specialist}/",
        json={"attachments": [{"id": file_id, "inline_text": False}]},
        headers=_auth(admin_token),
    )
    assert configured.status_code == 200, configured.text
    public = active_widget["public_id"]
    await _ask(client, public, await _mint(client, public))
    completions = visitor_pipeline["seen"].completion_kwargs
    assert not completions[0]["prompt_files"]
    specialist_files = [
        file
        for completion in completions
        for file in completion["prompt_files"] or ()
        if str(file.id) == file_id
    ]
    assert len(specialist_files) == 2
    assert all(FEE_TEXT in (file.text or "") for file in specialist_files)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["model_window", "question_budget"])
async def test_activation_skips_a_specialist_whose_visitor_attachments_cannot_fit(
    limit,
    monkeypatch,
    client,
    admin_token,
    active_widget,
    visitor_pipeline,
    package_specialist,
    reference_base_url,
):
    headers = _auth(admin_token)
    url = f"/api/v1/widgets/{active_widget['id']}/"
    from eneo.main.config import get_settings

    if limit == "question_budget":
        monkeypatch.setattr(get_settings(), "widget_question_token_limit", 4000)
    paused = await client.post(f"{url}pause/", headers=headers)
    assert paused.status_code == 200, paused.text
    upload = await client.post(
        "/api/v1/files/",
        files={
            "upload_file": (
                "taxa.txt",
                (
                    ("Taxa 2026 per ärende. " * 40000)
                    if limit == "model_window"
                    else (" Policy" * 3200)
                ).encode(),
                "text/plain",
            )
        },
        headers=headers,
    )
    assert upload.status_code == 200, upload.text
    updated = await client.post(
        f"/api/v1/assistants/{package_specialist}/",
        json={"attachments": [{"id": upload.json()["id"], "inline_text": False}]},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    detail = await client.get(url, headers=headers)
    assert detail.status_code == 200, detail.text
    assert "no_available_specialists" in detail.json()["activation_blockers"]
    blocked = await client.post(
        f"{url}activate/",
        headers=headers,
        json={
            "revision": paused.json()["revision"],
            "access_fingerprint": detail.json()["access_review"]["fingerprint"],
        },
    )
    assert blocked.status_code == 400, blocked.text
    assert "no_available_specialists" in blocked.json()["detail"]["blockers"]
    sibling = await client.post(
        f"/api/v1/spaces/{active_widget['space_id']}/applications/assistants/",
        json={"name": "Available specialist"},
        headers=headers,
    )
    assert sibling.status_code == 201, sibling.text
    available = sibling.json()["id"]
    published = await client.post(
        f"/api/v1/assistants/{available}/publish/",
        params={"published": "true"},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    linked = await client.post(
        f"/api/v1/assistants/{active_widget['target_id']}/",
        json={"specialists": [{"id": package_specialist}, {"id": available}]},
        headers=headers,
    )
    assert linked.status_code == 200, linked.text
    reviewed = (await client.get(url, headers=headers)).json()
    activated = await client.post(
        f"{url}activate/",
        headers=headers,
        json={
            "revision": reviewed["revision"],
            "access_fingerprint": reviewed["access_review"]["fingerprint"],
        },
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["activation_blockers"] == []
    if limit == "question_budget":
        status = f"/api/v1/assistants/{package_specialist}/widget-status/"
        before = await client.get(status, headers=headers)
        assert before.json()["widget_exposure"] == "unavailable"
        # The same model and file fit when only the widget limit changes.
        monkeypatch.setattr(get_settings(), "widget_question_token_limit", 64000)
        after = await client.get(status, headers=headers)
        assert after.json()["widget_exposure"] == "active"
        monkeypatch.setattr(get_settings(), "widget_question_token_limit", 4000)
    visitor_pipeline["seen"].specialist_id = available
    public = active_widget["public_id"]
    await _set_visibility(
        client, admin_token, active_widget["id"], show_specialist_answers=True
    )
    events = await _ask(client, public, await _mint(client, public))
    answers = [
        answer
        for kind, data in events
        if kind == "widget_specialist_answer"
        for answer in data["widget_specialist_answers"]
    ]
    assert [answer["name"] for answer in answers] == ["Available specialist"] * 2, (
        events
    )

    # The live candidate list must also reject the oversized specialist when
    # the only working link disappears after activation.
    unlinked = await client.post(
        f"/api/v1/assistants/{active_widget['target_id']}/",
        json={"specialists": [{"id": package_specialist}]},
        headers=headers,
    )
    assert unlinked.status_code == 200, unlinked.text
    refused = await client.post(
        f"/api/v1/widgets/{public}/ask/",
        json={"question": "Can anyone answer?"},
        headers=_auth(await _mint(client, public)),
    )
    assert refused.status_code == 503 and "no_available_specialists" in refused.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_truncated_specialist_is_charged_but_hidden_live_and_on_reload(
    client, admin_token, active_widget, package_specialist, visitor_pipeline
):
    visitor_pipeline["seen"].truncate_specialist = True
    public, widget_id = active_widget["public_id"], active_widget["id"]
    await _set_visibility(client, admin_token, widget_id, show_specialist_answers=True)
    token = await _mint(client, public)
    events = await _ask(client, public, token)
    assert "Combined public answer" in json.dumps(events)
    assert "Published specialist answer" not in json.dumps(events)
    session_id = events[0][1]["session_id"]
    history = await client.get(
        f"/api/v1/widgets/{public}/sessions/{session_id}/", headers=_auth(token)
    )
    assert history.json()["messages"][0]["widget_specialist_answers"] == []
    usage = (
        await client.get(
            f"/api/v1/widgets/{widget_id}/usage/", headers=_auth(admin_token)
        )
    ).json()
    assert usage["budget_used_today"] == 3 * (30 + 7)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_answer_that_a_content_filter_stops_costs_the_widget_what_it_used(
    client, admin_token, active_widget, visitor_pipeline
):
    visitor_pipeline["seen"].stream = [
        Completion(text="Biblioteket har öppet "),
        Completion(
            stop=True,
            finish_reason="content_filter",
            usage=TokenUsage(prompt_tokens=30, completion_tokens=7),
        ),
    ]
    public, widget_id = active_widget["public_id"], active_widget["id"]

    events = await _ask(client, public, await _mint(client, public))

    kind, failure = events[-1]
    assert (kind, failure["code"]) == ("error", "answer_unavailable")
    usage = (
        await client.get(
            f"/api/v1/widgets/{widget_id}/usage/", headers=_auth(admin_token)
        )
    ).json()
    assert (usage["budget_used_today"], usage["reserved_today"]) == (30 + 7, 0)
    assert [day["questions"] for day in usage["days"]] == [1]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_visitor_is_told_of_a_limit_while_the_turn_holds_its_transaction(
    client, active_widget, package_specialist, visitor_pipeline
):
    """A visitor's turn is one transaction until its last event. The save of
    what it had waits for that, so the turn must not wait for the save."""

    async def reach_the_limit() -> None:
        raise ExecutionLimitReached("tool_calls")

    visitor_pipeline["seen"].before_follow_up = reach_the_limit
    public = active_widget["public_id"]
    token = await _mint(client, public)

    events = await asyncio.wait_for(_ask(client, public, token), timeout=10)

    kind, failure = events[-1]
    assert (kind, failure["code"]) == ("error", "answer_unavailable")


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("initially_shown", [True, False])
async def test_visibility_change_between_consultations_never_releases_new_details(
    client,
    admin_token,
    active_widget,
    package_specialist,
    visitor_pipeline,
    initially_shown,
):
    public, widget_id = active_widget["public_id"], active_widget["id"]
    await _set_visibility(
        client, admin_token, widget_id, show_specialist_answers=initially_shown
    )

    async def change_visibility():
        await _set_visibility(
            client, admin_token, widget_id, show_specialist_answers=not initially_shown
        )

    visitor_pipeline["seen"].before_follow_up = change_visibility
    token = await _mint(client, public)
    events = await _ask(client, public, token)
    assert "Combined public answer" in json.dumps(events)
    assert [
        a["ordinal"]
        for kind, data in events
        if kind == "widget_specialist_answer"
        for a in data["widget_specialist_answers"]
    ] == ([1] if initially_shown else [])
    session_id = events[0][1]["session_id"]
    history = await client.get(
        f"/api/v1/widgets/{public}/sessions/{session_id}/", headers=_auth(token)
    )
    answers = history.json()["messages"][0]["widget_specialist_answers"]
    assert [a["ordinal"] for a in answers] == ([] if initially_shown else [1, 2])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_widget_consults_a_live_package_and_charges_one_message(
    client, admin_token, active_widget, package_specialist
):
    """Two handoffs share one visitor receipt and the same safe history view."""
    headers = _auth(admin_token)
    public = active_widget["public_id"]
    widget_id = active_widget["id"]
    child = package_specialist
    await _set_visibility(client, admin_token, widget_id, show_specialist_answers=True)
    token = await _mint(client, public)
    events = await _ask(client, public, token)
    answers = [
        a
        for kind, data in events
        if kind == "widget_specialist_answer"
        for a in data["widget_specialist_answers"]
    ]
    assert [a["answer"] for a in answers] == ["Published specialist answer"] * 2, events
    assert "private handoff" not in json.dumps(events) and child not in json.dumps(
        events
    )
    session_id = events[0][1]["session_id"]
    history = f"/api/v1/widgets/{public}/sessions/{session_id}/"
    restored = await client.get(history, headers=_auth(token))
    assert restored.status_code == 200, restored.text
    [message] = restored.json()["messages"]
    assert message["widget_specialist_answers"] == answers
    assert message["consultations"] == []
    usage = (
        await client.get(f"/api/v1/widgets/{widget_id}/usage/", headers=headers)
    ).json()
    assert usage["budget_used_today"] == 3 * (30 + 7), usage
    assert sum(day["questions"] for day in usage["days"]) == 1, usage

    await _set_visibility(client, admin_token, widget_id, show_specialist_answers=False)
    hidden = await client.get(history, headers=_auth(token))
    assert hidden.json()["messages"][0]["widget_specialist_answers"] == []
    removed = await client.post(
        f"/api/v1/assistants/{child}/publish/",
        params={"published": "false"},
        headers=headers,
    )
    assert removed.status_code == 200, removed.text
    follow_up = await client.post(
        f"/api/v1/widgets/{public}/ask/",
        json={"question": "Again?", "session_id": session_id},
        headers=_auth(token),
    )
    assert (
        follow_up.status_code == 503 and "no_available_specialists" in follow_up.text
    ), follow_up.text


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["pause", "unpublish", "unlink"])
async def test_live_widget_change_between_consultations_stops_the_next_call(
    client, admin_token, active_widget, visitor_pipeline, package_specialist, operation
):
    headers = _auth(admin_token)
    public = active_widget["public_id"]
    widget = active_widget["id"]
    await _set_visibility(client, admin_token, widget, show_specialist_answers=True)
    changes: list[int] = []

    async def revoke():
        if operation == "pause":
            result = await client.post(
                f"/api/v1/widgets/{widget}/pause/", headers=headers
            )
        elif operation == "unpublish":
            result = await client.post(
                f"/api/v1/assistants/{package_specialist}/publish/",
                params={"published": "false"},
                headers=headers,
            )
        else:
            result = await client.post(
                f"/api/v1/assistants/{active_widget['target_id']}/",
                json={"specialists": []},
                headers=headers,
            )
        changes.append(result.status_code)
        assert result.status_code == 200, result.text

    visitor_pipeline["seen"].before_follow_up = revoke
    events = await _ask(client, public, await _mint(client, public))
    assert changes == [200], events
    assert [
        a["ordinal"]
        for kind, data in events
        if kind == "widget_specialist_answer"
        for a in data["widget_specialist_answers"]
    ] == [1], events
    assert (
        len(visitor_pipeline["seen"].completion_kwargs) == 2
    )  # Parent and first specialist.


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_specialists_external_tools_follow_the_widget_policy(
    client, admin_token, active_widget, visitor_pipeline, package_specialist
):
    headers = _auth(admin_token)
    root = UUID(active_widget["target_id"])
    server = visitor_pipeline["casefiles_id"]
    child = UUID(package_specialist)
    async with sessionmanager.session() as db, db.begin():
        await db.execute(
            sa.update(AssistantMCPServers)
            .where(
                AssistantMCPServers.assistant_id == root,
                AssistantMCPServers.mcp_server_id == server,
            )
            .values(assistant_id=child)
        )
        await db.execute(
            sa.update(AssistantMCPServerTools)
            .where(
                AssistantMCPServerTools.assistant_id == root,
                AssistantMCPServerTools.mcp_server_tool_id
                == visitor_pipeline["casefiles_tool_id"],
            )
            .values(assistant_id=child)
        )
    widget = await client.get(
        f"/api/v1/widgets/{active_widget['id']}/", headers=headers
    )
    assert server in {
        UUID(tool["grant"]["server_id"])
        for group in widget.json()["access_review"]["assistants"]
        for tool in group["resources"]
        if tool["kind"] == "tool" and tool["state"] == "allowed"
    }
    token = await _mint(client, active_widget["public_id"])
    for allowed in (True, False):
        policy = await client.patch(
            "/api/v1/admin/widget-policy/",
            json={"allow_external_tools": allowed},
            headers=headers,
        )
        assert policy.status_code == 200
        seen = visitor_pipeline["seen"]
        seen.proxies.clear()
        await _ask(client, active_widget["public_id"], token)
        with_external = [
            servers
            for servers, _ in seen.proxies
            if any(s.id == server for s in servers)
        ]
        assert len(with_external) == (2 if allowed else 0)
