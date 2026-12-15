"""
MCPProxySession - Session-scoped proxy for multiple MCP servers.

Provides:
- Lazy connection management (connect on first tool call)
- Connection caching within session
- Unified tool interface for LLM
- Automatic cleanup on session end
"""

import asyncio
import base64
import binascii
import json
import re
import time
from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from eneo.assistants.delegation import authorize_current_execution
from eneo.authentication.signed_urls import (
    reference_file_ids,
    use_current_file_references,
)
from eneo.completion_models.domain.execution_budget import (
    ExecutionLimitReached,
    current_execution_budget,
)
from eneo.files.generated_documents import (
    GeneratedDocumentRejected,
    validate_generated_document,
)
from eneo.files.model_file_references import (
    FILE_HANDLE_INSTRUCTION,
    UnknownFileReference,
    handle_file_ids,
    model_file_references,
    model_file_schema,
    resolve_file_handles,
)
from eneo.internal_mcp.constants import (
    FILES_SERVER_NAME,
    FLOWS_SERVER_NAME,
    IMAGE_GENERATION_SERVER_NAME,
)
from eneo.internal_mcp.flow_turn import FlowTurn
from eneo.libs.json_text import contains_null_character
from eneo.main.config import get_settings
from eneo.main.logging import get_logger
from eneo.mcp_apps.domain.mcp_app_view import (
    McpAppViewInfo,
    get_ui_resource_uri,
    is_app_visible,
    is_model_visible,
)
from eneo.mcp_servers.domain.entities.mcp_server import (
    GENERATED_FILE_TYPES_BY_PURPOSE,
    MCPServer,
    MCPServerTool,
    generated_filename,
    is_capability_purpose,
)
from eneo.mcp_servers.domain.model_tool_identity import ModelToolIdentity
from eneo.mcp_servers.infrastructure.client.mcp_client import (
    MCPAuthenticationError,
    MCPClient,
    MCPClientError,
    MCPInsecureCredentialTransportError,
    validate_tool_catalog,
)
from eneo.mcp_servers.infrastructure.proxy.document_text import (
    RENDERED_FORMATS,
    document_text,
    document_text_block,
    document_text_filename,
    document_text_key,
    rendered_format,
)

if TYPE_CHECKING:
    from eneo.document_templates.domain import DocumentTemplateReference
    from eneo.mcp_apps.infrastructure.repo_impl.mcp_app_view_repo_impl import (
        McpAppViewRepo,
    )
    from eneo.mcp_servers.domain.repositories.mcp_server_tool_repo import (
        MCPServerToolRepository,
    )

logger = get_logger(__name__)

_settings = get_settings()

# Raster formats the file store serves as images. An MCP ``image`` block with
# any other type never becomes a generated file.
MCP_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)
# Appended to a failed tool call that carried a reference url when no built-in
# reader is registered (image references). The url is the file, so a re-upload
# or a "public link" changes nothing; the honest outcome is that the tool's host
# cannot reach this deployment.
REFERENCE_URL_VALID_NOTICE = (
    "The url passed is a valid signed reference to the file; uploading the "
    "file again would yield the same kind of url, so do not ask the user to "
    "re-upload it or to provide another link. If the tool could not fetch the "
    "url, the tool runs somewhere that cannot reach this deployment's file "
    "references: tell the user that the tool cannot access the file from where "
    "it runs."
)
# Returned instead of calling the tool when its arguments carry a signed link to
# a file this request minted no reference for.
FOREIGN_REFERENCE_NOTICE = (
    "The tool was not called: a file link in its arguments does not belong to "
    "this conversation. Only the reference urls given for this conversation's "
    "own files can be passed to tools. If the user wants that file used here, "
    "ask them to attach it to this conversation."
)
# Returned for a server saved with a plain-http address and a credential: the
# refusal is permanent until an admin changes the address, so it must not read
# as a passing outage the model could retry.
INSECURE_CREDENTIAL_TRANSPORT_NOTICE = (
    "The tool was not called: its MCP server is registered with a plain http "
    "address, and Eneo sends the server's credential only over https. Tell the "
    "user that an administrator must change this server's address to https."
)
# Added to a document call's result when the template from the organisation's
# library took the place of a Word file attached in the conversation.
ATTACHED_TEMPLATE_NOTICE = (
    "The document was rendered in the organisation's document template, not in "
    "the attached Word file: where the organisation or the assistant has a "
    "document template, an attached file is not used as one. Do not say that "
    "the attached file was used as the template. If the user asked for that "
    "file's layout, say that the organisation's template applies here."
)
ATTACHED_LAYOUT_NOTICE = (
    "The document was rendered in the organisation's document template: the "
    "layout of an attached Word file is not carried over where the organisation "
    "or the assistant has a document template. Do not say that the attached "
    "file's layout was kept."
)
AUTH_DENIED_NOTICE = (
    "Access was denied by this MCP tool. Check its permissions or the "
    "credentials used by its server."
)
_AUTH_DENIED_ERROR = re.compile(
    r"(?:error:\s*)?(?:unauthorized|(?:http\s*)?401(?:\s+unauthorized)?)",
    re.IGNORECASE,
)
MCP_IDENTITY_CATALOG_PREPARATION_TIMEOUT_SECONDS = float(
    _settings.mcp_client_connect_timeout_seconds
    + _settings.mcp_client_list_tools_timeout_seconds
)
_CIRCUIT_BREAKER_STATE: dict[UUID, dict[str, float | int]] = {}
_CIRCUIT_BREAKER_LOCK = asyncio.Lock()


def _trace_server_name(server: MCPServer) -> str:
    """Server name a tool call is reported under to clients.

    A built-in provider is an admin-named row whose endpoint is one of Eneo's
    loopback servers, mounted under its purpose (see
    ``MCPServerService.builtin_provider_url``). Its tools are Eneo's own, so
    they are reported under the loopback server's name like the knowledge and
    files servers are; that lets the chat label them in the UI language
    instead of showing the server-side English title under the row's name.
    """
    if server.is_internal and is_capability_purpose(server.purpose):
        assert server.purpose is not None
        return server.purpose
    return server.name


def _tool_call_timeout_for(server: MCPServer) -> int | None:
    """Per-server tool-call budget; ``None`` keeps the client default.

    The built-in image generation provider runs an image model whose calls
    routinely outlast a general MCP tool call, so it gets its own budget.
    """
    if server.is_internal and server.purpose == IMAGE_GENERATION_SERVER_NAME:
        return _settings.image_generation_timeout_seconds
    return None


def declares_destructive(tool: MCPServerTool) -> bool:
    """Whether a tool definition sets the MCP annotation ``destructiveHint``
    to true.

    The tool's ``annotations`` are the protocol's ToolAnnotations, as a
    mapping or as the protocol model, when the definition carries them. Only
    an explicit true counts: the protocol reads an absent hint as destructive,
    and most servers declare no annotations at all.
    """
    annotations = getattr(tool, "annotations", None)
    if isinstance(annotations, Mapping):
        hint = cast(Mapping[str, Any], annotations).get("destructiveHint")
    else:
        hint = getattr(annotations, "destructiveHint", None)
    return hint is True


class MCPProxySession:
    """
    Session-scoped proxy for aggregating multiple MCP servers.

    Lifecycle:
    1. Created at start of assistant.ask() or completion request
    2. Tools listed from DB (no connections yet)
    3. On first tool call to a server, connection is established
    4. Connections reused for subsequent calls to same server
    5. All connections closed when session ends (context manager exit)
    """

    def __init__(
        self,
        mcp_servers: list[MCPServer],
        auth_credentials_map: dict[UUID, dict[str, str]] | None = None,
        identity_headers: dict[str, str] | None = None,
        mcp_server_tool_repo: "MCPServerToolRepository | None" = None,
        app_view_repo: "McpAppViewRepo | None" = None,
        for_view: bool = False,
        *,
        tool_context_without_uploads: bool = False,
    ):
        """
        Initialize proxy session.

        Args:
            mcp_servers: List of MCP servers the assistant has access to
                        (already filtered by tenant/space/assistant hierarchy)
            auth_credentials_map: Map of server_id -> auth credentials
            identity_headers: Acting user/tenant X-Eneo-* headers, handed to
                every client. Each client forwards them only when its own server
                has ``forward_identity=True`` (per-server PII opt-in).
        """
        super().__init__()
        self.mcp_servers = mcp_servers
        self._flow_turns = {
            server.id: FlowTurn()
            for server in mcp_servers
            if server.is_internal and server.name == FLOWS_SERVER_NAME
        }
        self._include_reference_identities = False
        self.auth_credentials_map = auth_credentials_map or {}
        self.identity_headers = identity_headers or {}
        self._mcp_server_tool_repo = mcp_server_tool_repo
        # Who calls through this session: the model, or one of a server's
        # views. Each is offered only the tools its server makes visible to it.
        self._for_view = for_view
        self.tool_context_without_uploads = tool_context_without_uploads
        # Stored MCP App views. A proxy built without the repo (the
        # prepare-only path) resolves no views.
        self._app_view_repo = app_view_repo
        # Per-proxy memo: (server_id, uri) -> the approved view (or None when
        # the lookup failed, so one missing view is looked up once per turn).
        self._app_view_cache: dict[tuple[UUID, str], McpAppViewInfo | None] = {}

        # Lazy connection cache: server_id -> MCPClient (connected)
        self._clients: dict[UUID, MCPClient] = {}
        self._connection_locks: dict[UUID, asyncio.Lock] = {}

        # Servers that pushed a tools/list_changed notification this session.
        # refresh_tools() re-lists them and rebuilds their slice of the
        # registry. Populated by the per-client callback wired in
        # _get_or_create_client; generic — any MCP server can drive it.
        self._dirty_server_ids: set[UUID] = set()

        # Servers that failed to connect or errored mid-session. Tracked instead
        # of dropping clients from the cache: close() disconnects every cached
        # client, failed ones included, so none is left to the GC.
        self._failed_server_ids: set[UUID] = set()
        # Failed servers whose address may not receive their credential; a
        # stored row cannot change within a session, so this is never cleared.
        self._insecure_transport_server_ids: set[UUID] = set()

        # Files whose signed reference links this request minted. Tool-call
        # arguments may only carry links to these (see allow_file_references).
        self._reference_file_ids: set[UUID] = set()
        self._reference_urls: dict[UUID, str] = {}
        # The document template file-creation calls render with (set per turn).
        self._document_template: "DocumentTemplateReference | None" = None
        # The files this conversation's assistant made, when the caller names
        # them: a Word file among them keeps its layout when it is revised, any
        # other is an attachment. None: every revised Word file keeps its own.
        self._conversation_document_ids: set[UUID] | None = None
        # Files attached to the assistant itself. One of these may be a call's
        # template: it is the assistant's configuration, not a user's upload.
        self._assistant_attachment_ids: set[UUID] = set()
        # Whether a Word or PDF render also leaves its text as a Markdown
        # document (an answer's calls do; an export of such a document does not),
        # and the documents this session has kept, so a repeated call keeps one.
        self._keeps_document_text = False
        self._kept_document_texts: set[str] = set()

        # Build tool registry from DB (no connections needed)
        self._tool_registry: dict[str, tuple[MCPServer, str, str | None]] = {}
        # The registered tools whose definitions set the MCP annotation
        # ``destructiveHint`` to true (see requires_confirmation).
        self._destructive_tools: set[str] = set()
        # A model key keeps its protocol identity for the whole session, even
        # after discovery removes it. Replay and call evidence rely on this.
        self._tool_key_owners: dict[str, tuple[UUID, str]] = {}
        self._tools_for_llm: list[dict[str, Any]] = []
        self._build_tool_registry()

    def _sanitize_name(self, name: str) -> str:
        """
        Sanitize tool/server name for OpenAI pattern ^[a-zA-Z0-9_-]+$

        Args:
            name: Original name

        Returns:
            Sanitized name safe for OpenAI function calling
        """
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
        # Ensure it's not empty and doesn't start with a number
        if not sanitized or sanitized[0].isdigit():
            sanitized = "t_" + sanitized
        return sanitized

    @staticmethod
    def _describe_for_llm(
        *,
        server_name: str,
        name: str,
        title: str | None,
        description: str | None,
    ) -> str:
        """Model-facing description, opening with the tool's display name.

        The wire name is a sanitized ``server__tool`` identifier the model must
        emit verbatim, so it cannot double as a label; left to itself the model
        recites that identifier when a user asks what the assistant can do. MCP's
        optional ``title`` is the human-readable name the chat UI already prefers
        for tool-call chips, and the description is the only channel that carries
        it to the model: the OpenAI function schema has no title field.
        """
        base = description or f"Tool from {server_name}"
        if not title or title == name:
            return base
        return f'Display name: "{title}".\n{base}'

    def _register_tool(
        self,
        server: MCPServer,
        server_prefix: str,
        name: str,
        title: str | None,
        description: str | None,
        input_schema: dict[str, Any] | None,
        destructive: bool = False,
    ) -> str | None:
        """Register one tool into the registry + LLM list.

        Returns the prefixed name on success, or None if the tool was skipped
        because its prefixed name collides with a tool from another server.
        Shared by the DB-backed initial build and the live refresh so prefixing,
        collision handling, and OpenAI-format conversion stay identical.
        ``destructive`` records that the definition declares ``destructiveHint``.
        """
        tool_name_sanitized = self._sanitize_name(name)
        prefixed_name = f"{server_prefix}__{tool_name_sanitized}"

        owner = (server.id, name)
        previous_owner = self._tool_key_owners.get(prefixed_name)
        if previous_owner is not None and previous_owner != owner:
            logger.warning(
                "[MCPProxy] Tool collision: '%s' skipped because its protocol identity "
                "cannot change during a session",
                prefixed_name,
            )
            return None

        # Check for collision before registering. A tool already owned by this
        # same server is not a collision — the refresh path clears a server's
        # entries before re-registering, so any leftover here is another server.
        if prefixed_name in self._tool_registry:
            existing_server, existing_tool, _ = self._tool_registry[prefixed_name]
            logger.warning(
                f"[MCPProxy] Tool collision: '{prefixed_name}' from "
                f"'{server.name}/{name}' skipped (already registered from "
                f"'{existing_server.name}/{existing_tool}')"
            )
            return None

        self._tool_key_owners[prefixed_name] = owner
        self._tool_registry[prefixed_name] = (server, name, title)
        if destructive:
            self._destructive_tools.add(prefixed_name)
        self._tools_for_llm.append(
            {
                "type": "function",
                "function": {
                    "name": prefixed_name,
                    "description": self._describe_for_llm(
                        server_name=server.name,
                        name=name,
                        title=title,
                        description=description,
                    ),
                    "parameters": input_schema or {"type": "object", "properties": {}},
                },
            }
        )
        return prefixed_name

    @staticmethod
    def _is_db_tool_enabled(tool: MCPServerTool) -> bool:
        """Whether a DB-stored tool definition is exposed to the model.

        Admins disable tools per server; we also hide brand-new tools that have
        not been synced with active values yet. Shared by the initial build and
        the live refresh so an admin-disabled tool is never re-exposed when a
        server's tool list is re-listed.
        """
        if not tool.is_enabled:
            return False
        if tool.removed_from_remote:
            return False
        if (
            tool.requires_approval
            and tool.description is None
            and tool.input_schema is None
        ):
            return False
        return True

    def _is_offered(self, tool: Any) -> bool:
        """Whether an enabled tool is offered to this session's caller.

        A server may keep a tool for its views only, or for the model only
        (MCP Apps ``_meta.ui.visibility``); the other caller never gets it.
        """
        if not self._is_db_tool_enabled(tool):
            return False
        meta = getattr(tool, "meta", None)
        return is_app_visible(meta) if self._for_view else is_model_visible(meta)

    def _build_tool_registry(self):
        """Build tool registry from DB-stored tool definitions."""
        for server in self.mcp_servers:
            if not server.http_url or not server.tools:
                continue

            server_prefix = self._sanitize_name(server.name.lower())

            for tool in server.tools:
                if not self._is_offered(tool):
                    continue

                self._register_tool(
                    server=server,
                    server_prefix=server_prefix,
                    name=tool.name,
                    # Admin display name wins over the remote-synced title in
                    # every user-facing surface (tool traces, approval cards).
                    title=tool.display_name or tool.title,
                    description=tool.description,
                    input_schema=tool.input_schema,
                    destructive=declares_destructive(tool),
                )

        logger.debug(
            f"[MCPProxy] Built registry with {len(self._tool_registry)} tools "
            f"from {len(self.mcp_servers)} servers"
        )

    def _rebuild_server_tools(
        self, server: MCPServer, live_tools: list[dict[str, Any]]
    ) -> bool:
        """Replace a server's registry slice with a freshly-listed tool set.

        Used by refresh_tools after a tools/list_changed: drop every prefixed
        name currently owned by this server, then re-register the intersection
        of the live ``list_tools()`` response and the admin-approved DB catalog.
        Definitions always come from the DB: a compromised server must not be
        able to inject a new tool or silently replace an approved tool's schema.
        Progressive discovery still works for previously approved tools that
        were absent from the server's earlier live list. Returns True if the
        server's set of prefixed names changed.
        """
        before = {
            prefixed
            for prefixed, (srv, _, _) in self._tool_registry.items()
            if srv.id == server.id
        }

        # Drop the server's existing entries from both the registry and the
        # LLM-facing list so re-registration starts clean (and stale tools the
        # server no longer exposes disappear).
        for prefixed in before:
            self._tool_registry.pop(prefixed, None)
            self._destructive_tools.discard(prefixed)
        self._tools_for_llm = [
            t for t in self._tools_for_llm if t["function"]["name"] not in before
        ]

        approved_tools = {
            tool.name: tool for tool in (server.tools or []) if self._is_offered(tool)
        }

        server_prefix = self._sanitize_name(server.name.lower())
        after: set[str] = set()
        for live_tool in live_tools:
            db_tool = approved_tools.get(live_tool["name"])
            if db_tool is None:
                logger.warning(
                    "[MCPProxy] Ignoring unapproved live tool '%s/%s'; "
                    "sync and approve it before exposure",
                    server.name,
                    live_tool["name"],
                )
                continue
            prefixed = self._register_tool(
                server=server,
                server_prefix=server_prefix,
                name=db_tool.name,
                title=db_tool.display_name or db_tool.title,
                description=db_tool.description,
                input_schema=db_tool.input_schema,
                destructive=declares_destructive(db_tool),
            )
            if prefixed is not None:
                after.add(prefixed)

        return before != after

    async def _discover_identity_scoped_tools(
        self, server: MCPServer
    ) -> list[dict[str, Any]]:
        auth_credentials = self.auth_credentials_map.get(server.id, {})
        client = MCPClient(
            server,
            auth_credentials,
            identity_headers=self.identity_headers,
        )
        try:
            async with client:
                return await client.list_tools()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[MCPProxy] Failed identity-scoped tool discovery for '%s': %s",
                server.name,
                exc,
            )
            return []

    async def _stage_live_tool_catalog(
        self, server: MCPServer, live_tools: list[dict[str, Any]]
    ) -> bool:
        """Validate and atomically queue new or changed live definitions.

        Runtime discovery remains fail-closed: staging does not add the new
        entity to ``server.tools``, so this request still intersects against
        the pre-approved in-memory catalog.
        """
        try:
            validate_tool_catalog(
                live_tools,
                max_count=server.tool_catalog_max_count,
                max_catalog_bytes=server.tool_catalog_max_bytes,
                max_definition_bytes=server.tool_definition_max_bytes,
            )
        except MCPClientError as exc:
            logger.warning(
                "[MCPProxy] Rejected unsafe live catalog from '%s': %s",
                server.name,
                exc,
            )
            return False

        if self._mcp_server_tool_repo is None or not live_tools:
            return True

        approved_by_name = {tool.name: tool for tool in server.tools}
        staging_candidates: list[dict[str, Any]] = []
        for live_tool in live_tools:
            approved = approved_by_name.get(live_tool["name"])
            if approved is None or (
                not approved.requires_approval
                and approved.has_definition_drift(
                    description=live_tool.get("description"),
                    input_schema=live_tool.get("input_schema"),
                    meta=live_tool.get("meta"),
                )
            ):
                staging_candidates.append(live_tool)
        if not staging_candidates:
            return True

        observations = [
            MCPServerTool.pending_discovery(
                mcp_server_id=server.id,
                name=live_tool["name"],
                title=live_tool.get("title"),
                description=live_tool.get("description"),
                input_schema=live_tool.get("input_schema"),
                meta=live_tool.get("meta"),
            )
            for live_tool in staging_candidates
        ]
        try:
            staged = await self._mcp_server_tool_repo.stage_observed(observations)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[MCPProxy] Failed to stage live catalog from '%s': %s",
                server.name,
                exc,
            )
            return False
        if staged:
            logger.info(
                "[MCPProxy] Staged %d user-observed definition(s) from '%s' "
                "for admin approval",
                len(staged),
                server.name,
            )
        return True

    async def prepare_tools_for_context(self) -> None:
        """Resolve identity-scoped tool catalogs before model exposure.

        The database catalog remains the administrator-approved allowlist. A
        server that receives the acting user's identity may return a narrower
        ``tools/list`` response for that user, so its LLM-facing catalog must
        be the intersection of the two. Global catalogs keep the existing lazy
        connection path.

        Discovery failures fail closed for the affected server: none of its
        administrator-discovered definitions are exposed in this request.
        """
        probe_servers = [
            server for server in self.mcp_servers if server.forward_identity
        ]
        if not probe_servers:
            return
        # Authorize once in the owning task before concurrent catalog reads;
        # the request's database session cannot be shared by those probe tasks.
        await authorize_current_execution()

        probe_tasks = [
            asyncio.create_task(self._discover_identity_scoped_tools(server))
            for server in probe_servers
        ]
        pending = set(probe_tasks)
        try:
            _, pending = await asyncio.wait(
                probe_tasks,
                timeout=MCP_IDENTITY_CATALOG_PREPARATION_TIMEOUT_SECONDS,
            )
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        # Apply results only after every probe has closed, and in configured
        # server order rather than network completion order.
        for server, task in zip(probe_servers, probe_tasks, strict=True):
            if task in pending:
                logger.warning(
                    "[MCPProxy] Identity-scoped tool discovery timed out for '%s'",
                    server.name,
                )
                live_tools: list[dict[str, Any]] = []
            else:
                live_tools = task.result()
            catalog_is_safe = await self._stage_live_tool_catalog(server, live_tools)
            self._rebuild_server_tools(server, live_tools if catalog_is_safe else [])

    async def refresh_tools(self, touched_tool_names: list[str] | None = None) -> bool:
        """Re-list tools for servers whose advertised set may have changed.

        Spec-compliant progressive-discovery servers start with a small
        bootstrap tool set (e.g. ``search_tools`` + ``load_tools``) and emit
        ``notifications/tools/list_changed`` once an activation tool reveals
        more. Without re-listing, the model never sees the activated tools and
        loops calling the activator. We refresh the union of:

        * servers that pushed a list_changed notification this session, and
        * servers we just called a tool on (``touched_tool_names``) **that
          advertised tools.listChanged** — the belt-and-suspenders path for when
          the notification did not arrive. Static servers (no listChanged
          capability) are never re-listed here: they keep their DB-synced tool
          set, with no extra tools/list round-trip and no risk of exposing
          server-side tools that were never synced/enabled by an admin.

        Only connected, non-failed servers are re-listed; the agent loop calls
        it right after ``call_tools_parallel``. Returns True if any server's
        tool set changed.
        """
        # Dirty servers actually pushed a notification — proof of support. The
        # touched path only adds servers that opted into listChanged.
        target_ids: set[UUID] = set(self._dirty_server_ids)
        for name in touched_tool_names or []:
            entry = self._tool_registry.get(name)
            if entry is None:
                continue
            sid = entry[0].id
            client = self._clients.get(sid)
            if client is not None and client.supports_tools_list_changed:
                target_ids.add(sid)

        # Only servers we hold a live connection to and that have not failed.
        target_ids = {
            sid
            for sid in target_ids
            if sid in self._clients and sid not in self._failed_server_ids
        }
        if not target_ids:
            return False
        await authorize_current_execution()

        servers_by_id = {s.id: s for s in self.mcp_servers}
        changed = False
        for sid in target_ids:
            client = self._clients.get(sid)
            server = servers_by_id.get(sid)
            if client is None or server is None:
                continue
            try:
                live_tools = await client.list_tools()
            except Exception as exc:
                logger.warning(
                    "[MCPProxy] Failed to refresh tools for '%s': %s",
                    server.name,
                    exc,
                )
                continue
            if self._rebuild_server_tools(server, live_tools):
                changed = True
                logger.info(
                    "[MCPProxy] Refreshed tools for '%s' (%d tools now visible)",
                    server.name,
                    sum(
                        1 for srv, _, _ in self._tool_registry.values() if srv.id == sid
                    ),
                )
            client.tools_list_changed_pending = False
            self._dirty_server_ids.discard(sid)

        return changed

    async def _is_circuit_open(self, server_id: UUID) -> bool:
        async with _CIRCUIT_BREAKER_LOCK:
            state = _CIRCUIT_BREAKER_STATE.get(server_id)
            if not state:
                return False
            open_until = float(state.get("open_until", 0.0))
            if open_until <= time.time():
                _CIRCUIT_BREAKER_STATE.pop(server_id, None)
                return False
            return True

    async def _record_failure(self, server_id: UUID) -> None:
        async with _CIRCUIT_BREAKER_LOCK:
            state = _CIRCUIT_BREAKER_STATE.setdefault(
                server_id, {"failures": 0, "open_until": 0.0}
            )
            failures = int(state.get("failures", 0)) + 1
            state["failures"] = failures
            if failures >= _settings.mcp_circuit_breaker_failure_threshold:
                state["open_until"] = (
                    time.time() + _settings.mcp_circuit_breaker_cooldown_seconds
                )

    async def _record_success(self, server_id: UUID) -> None:
        async with _CIRCUIT_BREAKER_LOCK:
            _CIRCUIT_BREAKER_STATE.pop(server_id, None)

    def _mark_server_failed(self, server_id: UUID) -> None:
        """Mark a server unusable for the rest of this session.

        A connected client stays in the cache so that close() disconnects it
        with the others at session end; a dropped client would only be closed
        by the GC. A server whose connect failed is not retried: later callers
        answer from this mark without waiting on another attempt.
        """
        self._failed_server_ids.add(server_id)

    def _truncate_tool_result(
        self, result: dict[str, Any], purpose: str | None = None
    ) -> dict[str, Any]:
        """Trim an oversized tool result to the budget instead of failing it.

        Leading content blocks are kept whole until the budget runs out; the
        text block that crosses it is cut mid-text and everything after it is
        dropped. A trailing notice tells the model the output was truncated,
        so e.g. a large page extraction still yields its head as usable,
        citable content rather than an error.

        ``purpose`` is the producing server's purpose: only a document or
        spreadsheet provider's binary resources become generated files.
        """
        blocks: list[dict[str, Any]] = result.get("content") or []
        carried_blob = any(block.get("blob") for block in blocks)
        # Image and file blocks never reach the model as text (they become
        # generated files), so they are sized separately and excluded from the
        # char budget; only text-like blocks compete for it.
        image_blocks, image_notices = self._admit_image_blocks(blocks)
        file_blocks, blocks, file_notices = self._admit_file_blocks(blocks, purpose)
        image_blocks = image_blocks + file_blocks
        image_notices = image_notices + file_notices
        text_blocks = [block for block in blocks if block.get("type") != "image"]
        if image_notices:
            text_blocks = text_blocks + image_notices

        max_chars = _settings.mcp_tool_output_max_chars
        text_result = {**result, "content": text_blocks}
        serialized = json.dumps(text_result, ensure_ascii=False, default=str)
        if len(serialized) <= max_chars:
            if not image_blocks and not image_notices and not carried_blob:
                return result
            # Rebuilt, never the original: stripped blobs must not travel on.
            return {**result, "content": text_blocks + image_blocks}

        remaining = max_chars
        kept: list[dict[str, Any]] = []
        dropped = 0
        blocks = text_blocks
        for block in blocks:
            if remaining <= 0:
                dropped += 1
                continue
            size = len(json.dumps(block, ensure_ascii=False, default=str))
            if size <= remaining:
                kept.append(block)
                remaining -= size
            elif block.get("type") == "text":
                text = block.get("text") or ""
                # Serialization overhead (escaping, keys) counts toward the
                # budget, so cut the text to what remains after it.
                overhead = size - len(text)
                kept.append({**block, "text": text[: max(0, remaining - overhead)]})
                remaining = 0
            else:
                # Non-text blocks (images, resources) cannot be kept partially.
                dropped += 1
                remaining = 0
        notice = f"[Tool output truncated at {max_chars} characters"
        if dropped:
            notice += f"; {dropped} content block(s) dropped"
        notice += (
            ". Narrow the request (e.g. fewer URLs or a more specific query) "
            "to fit the limit.]"
        )
        kept.append({"type": "text", "text": notice})
        return {**result, "content": kept + image_blocks}

    @staticmethod
    def _admit_file_blocks(
        blocks: list[dict[str, Any]], purpose: str | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Split binary embedded resources into admitted generated files.

        Returns ``(file_blocks, remaining_blocks, notices)``. A resource's blob
        is admitted when the producing server provides a file-delivering
        purpose, the declared type is one that purpose delivers, the decoded
        size fits the byte cap and the per-result count cap holds. Admitted
        resources leave the result and come back as ``file`` blocks; every
        other blob is stripped, so the resource stays an ordinary (citable)
        result and its bytes never reach the model.
        """
        allowed = GENERATED_FILE_TYPES_BY_PURPOSE.get(purpose or "", frozenset())
        max_bytes = _settings.mcp_tool_file_max_bytes
        max_count = _settings.mcp_tool_file_max_count
        admitted: list[dict[str, Any]] = []
        remaining: list[dict[str, Any]] = []
        notices: list[dict[str, Any]] = []
        for block in blocks:
            if block.get("type") != "resource" or not block.get("blob"):
                remaining.append(block)
                continue
            stripped = {key: value for key, value in block.items() if key != "blob"}
            mime_type = (
                str(block.get("mime_type") or "").split(";", 1)[0].strip().lower()
            )
            if mime_type not in allowed:
                if allowed:
                    notices.append(
                        {
                            "type": "text",
                            "text": (
                                f"[A file of unsupported type {mime_type!r} was "
                                "dropped.]"
                            ),
                        }
                    )
                remaining.append(stripped)
                continue
            encoded = str(block["blob"])
            decoded_size = len(encoded) * 3 // 4
            if decoded_size > max_bytes:
                notices.append(
                    {
                        "type": "text",
                        "text": (
                            f"[A file of ~{decoded_size / (1024 * 1024):.1f} MB "
                            f"exceeded the {max_bytes // (1024 * 1024)} MB limit and "
                            "was dropped.]"
                        ),
                    }
                )
                continue
            if len(admitted) >= max_count:
                notices.append(
                    {
                        "type": "text",
                        "text": (
                            f"[A file beyond the {max_count} per result limit was "
                            "dropped.]"
                        ),
                    }
                )
                continue
            # The file store keeps only a document that passes these checks.
            # Made here, the model is told of a file the answer will not hold.
            try:
                validate_generated_document(
                    base64.b64decode(encoded, validate=True), mime_type
                )
            except (binascii.Error, GeneratedDocumentRejected) as exc:
                logger.warning(
                    "[MCPProxy] Refused a generated %s file: %s", mime_type, exc
                )
                notices.append(
                    {
                        "type": "text",
                        "text": (
                            "[The file was refused and is not attached to the "
                            f"answer: {exc}.]"
                        ),
                    }
                )
                continue
            admitted.append(
                {
                    "type": "file",
                    "data": encoded,
                    "mime_type": mime_type,
                    "filename": generated_filename(block.get("uri"), mime_type),
                }
            )
        return admitted, remaining, notices

    @staticmethod
    def _admit_image_blocks(
        blocks: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Keep the image blocks the ask path may persist as generated files.

        A block is admitted when its MIME type is a raster image format (a
        missing type reads as PNG, matching the adapter's default), its decoded
        size fits the byte cap, and it is within the per-result count cap. The
        admitted block carries the normalized MIME type, which is what the file
        store records as verified. Everything else is dropped and replaced by a
        text notice so the model learns the tool produced something it cannot
        show.
        """
        max_bytes = _settings.mcp_tool_image_max_bytes
        max_count = _settings.mcp_tool_image_max_count
        admitted: list[dict[str, Any]] = []
        notices: list[dict[str, Any]] = []
        over_count = 0
        for block in blocks:
            if block.get("type") != "image":
                continue
            raw_mime = block.get("mime_type") or "image/png"
            mime_type = str(raw_mime).split(";", 1)[0].strip().lower()
            if mime_type not in MCP_IMAGE_MIME_TYPES:
                notices.append(
                    {
                        "type": "text",
                        "text": (
                            f"[An image content block of unsupported type "
                            f"{mime_type!r} was dropped.]"
                        ),
                    }
                )
                continue
            encoded = block.get("data") or ""
            decoded_size = len(encoded) * 3 // 4
            if decoded_size > max_bytes:
                notices.append(
                    {
                        "type": "text",
                        "text": (
                            f"[An image content block of ~{decoded_size / (1024 * 1024):.1f} MB "
                            f"exceeded the {max_bytes // (1024 * 1024)} MB limit and was "
                            "dropped.]"
                        ),
                    }
                )
                continue
            if len(admitted) >= max_count:
                over_count += 1
                continue
            admitted.append(
                block
                if block.get("mime_type") == mime_type
                else {**block, "mime_type": mime_type}
            )
        if over_count:
            notices.append(
                {
                    "type": "text",
                    "text": (
                        f"[{over_count} image content block(s) beyond the "
                        f"{max_count} per result limit were dropped.]"
                    ),
                }
            )
        return admitted, notices

    def get_tools_for_llm(self) -> list[dict[str, Any]]:
        """
        Get all available tools in OpenAI function calling format.

        Returns:
            List of tool definitions ready for LLM consumption
        """
        tools: list[dict[str, Any]] = []
        for tool in self._tools_for_llm:
            function = tool["function"].copy()
            name = function["name"]
            server, _, _ = self._tool_registry[name]
            # Only the model-facing view of eligible tools accepts file
            # handles. Keep the provider's registered schema unchanged.
            if server.accepts_conversation_files:
                function["description"] = (
                    FILE_HANDLE_INSTRUCTION + "\n\n" + function["description"]
                )
                function["parameters"] = model_file_schema(function["parameters"])
            function["description"] += self._reference_identity_description(name)
            tools.append({**tool, "function": function})
        return tools

    def include_reference_identities(self) -> None:
        self._include_reference_identities = True

    def _reference_identity_description(self, model_name: str) -> str:
        if not self._include_reference_identities:
            return ""
        server, name, _ = self._tool_registry[model_name]
        if server.purpose == "general":
            identity = f"MCP {server.id}, tool {name}"
        elif is_capability_purpose(server.purpose):
            identity = f"Function {server.purpose}"
        else:
            return ""
        return f"\nSkill reference identity: {identity}."

    def model_result_text(self, text: str) -> str:
        """Strip file credentials only from model text, preserving provider UI resources."""
        return cast(str, model_file_references(text, self._reference_urls))

    def get_allowed_tool_names(self) -> set[str]:
        """
        Get set of allowed tool names for security validation.

        Returns:
            Set of prefixed tool names that are allowed
        """
        return set(self._tool_registry.keys())

    def get_model_tool_identities(self) -> tuple[ModelToolIdentity, ...]:
        return tuple(
            ModelToolIdentity(
                model_name=model_name,
                server_id=server.id,
                tool_name=name,
                purpose=server.purpose,
            )
            for model_name, (server, name, _) in self._tool_registry.items()
        )

    def get_tool_count(self) -> int:
        """Get total number of available tools."""
        return len(self._tool_registry)

    def prefixed_tool_name(self, mcp_server_id: UUID, tool_name: str) -> str | None:
        """The registered name of a server's tool, or None when it is not offered."""
        for prefixed, (server, original, _) in self._tool_registry.items():
            if server.id == mcp_server_id and original == tool_name:
                return prefixed
        return None

    def get_tool_info(
        self, prefixed_tool_name: str
    ) -> tuple[str, str, str | None] | None:
        """
        Get display-friendly server name, original tool name, and title for a prefixed tool.

        Returns:
            Tuple of (server_display_name, original_tool_name, title) or None if not found
        """
        if prefixed_tool_name not in self._tool_registry:
            return None
        server, original_tool_name, title = self._tool_registry[prefixed_tool_name]
        return (_trace_server_name(server), original_tool_name, title)

    def is_internal_tool(self, prefixed_tool_name: str) -> bool:
        """Whether a prefixed tool belongs to one of Eneo's own loopback servers.

        Decided by ``MCPServer.is_internal`` (the ephemeral knowledge and
        files servers, and built-in provider rows), never by the server's
        name: an admin-registered server named like an internal one is still
        external. Unknown tools are external.
        """
        entry = self._tool_registry.get(prefixed_tool_name)
        if entry is None:
            return False
        return bool(entry[0].is_internal)

    def requires_confirmation(self, prefixed_tool_name: str) -> bool:
        """Whether every call of a tool waits for the person's decision.

        True for a tool of one of Eneo's own servers whose definition sets
        ``destructiveHint``: it acts beyond the conversation (starts a run,
        publishes), so a call the model was steered into by text it read must
        not run unasked. An external server's hint is that server's own claim
        and decides nothing here: its tools are asked about when the request
        requires approval. Unknown tools need no confirmation (they are never
        run).
        """
        return prefixed_tool_name in self._destructive_tools and self.is_internal_tool(
            prefixed_tool_name
        )

    def is_bundled_tool(self, prefixed_tool_name: str) -> bool:
        """Whether a prefixed tool belongs to a server built into Eneo.

        Decided by ``MCPServer.is_bundled`` (the row's auth type), never by
        the server's name. Unknown tools are external.
        """
        entry = self._tool_registry.get(prefixed_tool_name)
        if entry is None:
            return False
        return bool(entry[0].is_bundled)

    def get_tool_purpose(self, prefixed_tool_name: str) -> str | None:
        """The capability a tool call serves, or None for general servers.

        A capability provider (web search, image generation) is one function
        from the user's point of view whichever server backs it, so clients
        render its calls by purpose rather than by the provider's name.
        """
        entry = self._tool_registry.get(prefixed_tool_name)
        if entry is None:
            return None
        server = entry[0]
        return server.purpose if is_capability_purpose(server.purpose) else None

    async def _get_or_create_client(self, server: MCPServer) -> MCPClient:
        """
        Get existing client or create new connection (lazy).

        Safe from any task: the connection runs on a task of its own inside
        the client. Concurrent callers for one server share its lock, so the
        second one finds the first one's client, or its failure: a server that
        failed to connect is not retried within a session.

        Args:
            server: MCP server to connect to

        Returns:
            Connected MCPClient instance

        Raises:
            MCPClientError: If the connection fails, or failed earlier in this
                session (MCPInsecureCredentialTransportError when the server's
                address may not carry its credential)
        """
        await authorize_current_execution()
        server_id = server.id

        # Get or create lock for this server
        if server_id not in self._connection_locks:
            self._connection_locks[server_id] = asyncio.Lock()

        async with self._connection_locks[server_id]:
            # Check if already connected
            if server_id in self._clients:
                logger.debug(
                    f"[MCPProxy] CACHE HIT: Reusing connection to '{server.name}'"
                )
                return self._clients[server_id]
            if server_id in self._failed_server_ids:
                # Callers queued on this lock behind a failed connect would
                # otherwise each pay the connect timeout again. They get the
                # first caller's error, so every parallel caller answers alike.
                if server_id in self._insecure_transport_server_ids:
                    raise MCPInsecureCredentialTransportError()
                raise MCPClientError(
                    f"'{server.name}' is unavailable for the rest of this session"
                )

            auth_creds = self.auth_credentials_map.get(server_id, {})
            client = MCPClient(
                server,
                auth_creds,
                on_tools_list_changed=lambda sid=server_id: self._dirty_server_ids.add(
                    sid
                ),
                identity_headers=self.identity_headers,
                tool_call_timeout=_tool_call_timeout_for(server),
            )

            logger.debug(f"[MCPProxy] Connecting to '{server.name}'...")
            start_time = time.perf_counter()
            await client.connect()
            elapsed_ms = (time.perf_counter() - start_time) * 1000

            self._clients[server_id] = client
            logger.debug(
                f"[MCPProxy] Connected to '{server.name}' in {elapsed_ms:.0f}ms"
            )
            return client

    def set_document_template(self, reference: "DocumentTemplateReference") -> None:
        """The template file-creation calls render Word and PDF documents with."""
        self._document_template = reference

    def note_conversation_documents(self, file_ids: Iterable[UUID]) -> None:
        """Names files the assistant made in this conversation.

        A Word file among them carries the layout it was made with into a
        revision. Once a caller has named them, any other Word file a call
        revises is an attachment, and its layout gives way to the library's
        template the way an attached template does.
        """
        if self._conversation_document_ids is None:
            self._conversation_document_ids = set()
        self._conversation_document_ids.update(file_ids)

    def keep_document_text(self) -> None:
        """A Word or PDF render in this session also leaves its text as Markdown."""
        self._keeps_document_text = True

    def _keeping_document_text(
        self,
        server: "MCPServer",
        tool_name: str,
        arguments: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        """Adds the text of a Word or PDF document to the call's result.

        The assistant writes the document as Markdown and the provider renders
        it. Whatever becomes of the render (a file, an error, a file Eneo
        refuses), the text joins the result as a Markdown file, ahead of the
        rendered one, so the user has the document beside the conversation
        and can export it from there. The model is told which of the two the
        answer holds. A revision of a document the assistant made here adds
        its text only when no file came of it: the document it changes is
        already beside the conversation. Only for the file-creation provider's
        create_document.
        """
        if (
            not self._keeps_document_text
            or server.purpose != "file_creation"
            or tool_name != "create_document"
        ):
            return result
        format = rendered_format(arguments)
        if format is None:
            return result
        mime_type, label = RENDERED_FORMATS[format]
        blocks: list[dict[str, Any]] = list(result.get("content") or [])
        rendered = next(
            (
                block
                for block in blocks
                if block.get("type") == "file" and block.get("mime_type") == mime_type
            ),
            None,
        )
        if rendered is not None and self._revises_own_document(
            arguments.get("revises")
        ):
            return result
        text = document_text(arguments)
        filename = document_text_filename(
            arguments, str(rendered["filename"]) if rendered else None
        )
        if rendered is not None:
            note = (
                f"The document's text is also kept as {filename} and shown to the "
                "user beside the conversation, where they read and revise it. "
                f"The {label} file is their download."
            )
        else:
            note = (
                f"No {label} file is attached to the answer. The document's text "
                f"is kept as {filename} and shown to the user beside the "
                "conversation, where they can read it, revise it and export it to "
                f"Word or PDF. Say that the {label} file could not be made and "
                f"that the document is there. Do not claim a {label} file is "
                "attached, and do not write the document again."
            )
        key = document_text_key(filename, text)
        if key not in self._kept_document_texts:
            self._kept_document_texts.add(key)
            first_file = next(
                (
                    index
                    for index, block in enumerate(blocks)
                    if block.get("type") == "file"
                ),
                len(blocks),
            )
            blocks.insert(first_file, document_text_block(filename, text))
        blocks.append({"type": "text", "text": note})
        return {**result, "content": blocks}

    def note_assistant_attachments(self, file_ids: Iterable[UUID]) -> None:
        """Names the files attached to the assistant itself.

        A Word file among them that a call names as its template is used: the
        assistant was set up with it. A file a user attaches in the
        conversation is not, where the library has a template.
        """
        self._assistant_attachment_ids.update(file_ids)

    def _revises_own_document(self, revises: object) -> bool:
        """Whether a call revises a file the assistant made in this conversation."""
        if not isinstance(revises, dict):
            return False
        if self._conversation_document_ids is None:
            return True
        file_ids = reference_file_ids(
            cast(dict[str, object], revises), include_redacted=True
        )
        return bool(file_ids) and file_ids <= self._conversation_document_ids

    def _with_document_template(
        self, server: "MCPServer", tool_name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], str | None]:
        """Renders a Word or PDF document in the template from the library.

        Only for the file-creation provider's create_document, when its approved
        schema takes a template and the turn has a template from the
        organisation's library (the assistant's choice, else the default). That
        template then applies to every Word or PDF output. A Word file attached
        in the conversation does not take its place, whether the call names it
        as the template or revises it: the call is rendered in the library's
        template, and the second value tells the model so. Two calls keep
        their own layout: one that names a template attached to the assistant
        itself, and a revision of a Word file the assistant made here. Without
        a library template the call is left as it is. The link is Eneo's own,
        minted for this turn.
        """
        reference = self._document_template
        argument = reference.argument if reference is not None else None
        if argument is None:
            return arguments, None
        if server.purpose != "file_creation" or tool_name != "create_document":
            return arguments, None
        tool = next((t for t in server.tools if t.name == tool_name), None)
        schema = tool.input_schema if tool is not None else None
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(properties, dict) or "template" not in properties:
            return arguments, None
        named: object = arguments.get("template")
        revises: object = arguments.get("revises")
        revised = cast(dict[str, object], revises) if isinstance(revises, dict) else {}
        revised_name = revised.get("filename")
        revised_format = (
            revised_name.rsplit(".", 1)[-1].lower()
            if isinstance(revised_name, str)
            else None
        )
        if named is not None:
            named_ids = reference_file_ids(named, include_redacted=True)
            if named_ids and named_ids <= self._assistant_attachment_ids:
                return arguments, None
        # The format the provider would settle on: the one asked for, else Word
        # with a template, else the revised document's own.
        output = arguments.get("format")
        if output is None:
            output = "docx" if named is not None else revised_format
        if output not in ("docx", "pdf"):
            return arguments, None
        if (
            named is None
            and revised_format == "docx"
            and self._revises_own_document(revised)
        ):
            return arguments, None
        governed = {**arguments, "template": argument, "format": output}
        if named is not None:
            return governed, ATTACHED_TEMPLATE_NOTICE
        if revised_format == "docx":
            return governed, ATTACHED_LAYOUT_NOTICE
        return governed, None

    def allow_file_references(
        self, file_ids: Iterable[UUID] | Mapping[UUID, str]
    ) -> None:
        """Admit signed reference links to these files in tool-call arguments.

        The completion layer registers the files it minted links for: this
        conversation's attachments and the files its tools generated. A signed
        link is a bearer credential bound to a file and its tenant only, so a
        still-valid link to another conversation's file, reaching the model
        through pasted text or a tool result, would otherwise be fetched by
        whichever tool the model handed it to. Links to any other file are
        refused in :meth:`call_tool` before a server is contacted. Passing a
        mapping also registers the current issued URLs for exact tool inputs;
        these URLs are request-local credentials and must never be logged.
        """
        self._reference_file_ids.update(file_ids)
        if isinstance(file_ids, Mapping):
            self._reference_urls.update(cast(Mapping[UUID, str], file_ids))

    def _files_read_file_entry(self) -> tuple[str, str | None] | None:
        """Prefixed name + title of the loopback read_file, when registered.

        Scanned on demand rather than cached: the registry is small and is
        cleared and rebuilt by the live-refresh path, so stored state could go
        stale.
        """
        for prefixed_name, (server, name, title) in self._tool_registry.items():
            if (
                server.is_internal
                and server.name == FILES_SERVER_NAME
                and name == "read_file"
            ):
                return prefixed_name, title
        return None

    def _reference_fallback_hint(
        self, failing_tool_name: str, arguments: dict[str, Any]
    ) -> str:
        """Guidance appended to a failed tool call that carried a reference URL.

        Keys on the argument shape (a signed attachment reference URL), not on
        which server failed. Points at the loopback read_file when it is
        registered (it registers exactly when text references render in the
        prompt); otherwise, e.g. for image references, states that the url is
        valid so the model neither asks for a re-upload nor blames the file
        when a remote tool could not fetch it. Empty when no argument is a
        reference or read_file itself failed.
        """
        if not reference_file_ids(arguments, include_redacted=True):
            return ""
        entry = self._files_read_file_entry()
        if entry is None:
            return REFERENCE_URL_VALID_NOTICE
        prefixed_name, title = entry
        if prefixed_name == failing_tool_name:
            return ""
        display = f' ("{title}")' if title else ""
        return (
            "The attached file itself is still readable: pass the same url "
            f"to the {prefixed_name}{display} tool."
        )

    def _unavailable_result(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Error result for a tool whose server cannot be called right now."""
        text = (
            "External tool service temporarily unavailable. If another "
            "available tool can do the job, use it instead of retrying this "
            "one."
        )
        hint = self._reference_fallback_hint(tool_name, arguments)
        if hint:
            text = f"{text} {hint}"
        return {
            "content": [{"type": "text", "text": text}],
            "is_error": True,
        }

    @staticmethod
    def _is_invalid_arguments_result(result: dict[str, Any]) -> bool:
        """The SDK rejected tool arguments before attempting to read any file."""
        if not result.get("is_error"):
            return False
        content: object = result.get("content")
        if not isinstance(content, list):
            return False
        for block in cast("list[object]", content[:3]):
            if not isinstance(block, dict):
                continue
            raw_text = cast("dict[str, object]", block).get("text")
            if isinstance(raw_text, str) and raw_text.lstrip().startswith(
                ("MCP error -32602:", "Input validation error:")
            ):
                return True
        return False

    @staticmethod
    def _is_auth_denied_result(result: dict[str, Any]) -> bool:
        if not result.get("is_error"):
            return False
        content: object = result.get("content")
        if not isinstance(content, list):
            return False
        for block in cast("list[object]", content[:3]):
            if not isinstance(block, dict):
                continue
            block_values = cast("dict[str, object]", block)
            raw_text = block_values.get("text")
            if not isinstance(raw_text, str):
                continue
            text = raw_text.strip()
            if len(text) > 512:
                continue
            if _AUTH_DENIED_ERROR.fullmatch(text):
                return True
            try:
                payload: object = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                error = cast("dict[str, object]", payload).get("error")
                if isinstance(error, str) and _AUTH_DENIED_ERROR.fullmatch(
                    error.strip()
                ):
                    return True
        return False

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Call a tool by its prefixed name.

        Establishes connection on first call to each server.

        Args:
            tool_name: Prefixed tool name (e.g., "context7__resolve_library_id")
            arguments: Tool arguments

        Returns:
            Tool execution result with structure:
            {
                "content": [{"type": "text", "text": "..."}],
                "is_error": bool
            }

        Raises:
            ValueError: If tool not found in registry
            MCPClientError: If connection or execution fails
        """
        if tool_name not in self._tool_registry:
            raise ValueError(f"Tool not found in proxy registry: {tool_name}")

        server, original_tool_name, _ = self._tool_registry[tool_name]

        turn = self._flow_turns.get(server.id)
        if turn is not None and original_tool_name == "read_run":
            # A rejected read still leaves the requested run unverified.
            turn.begin_read(arguments)

        if contains_null_character(arguments):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "INVALID_TEXT: Tool arguments contain a null control character (U+0000). "
                            "The tool was not executed. Correct the affected text using the source "
                            "data, use ordinary spaces for number grouping, and retry the call. "
                            "Do not claim that a file has been created."
                        ),
                    }
                ],
                "is_error": True,
            }

        # Refuse even a valid handle before it expands into a signed link
        # on a server that cannot use conversation attachments.
        if not server.accepts_conversation_files and (
            handle_file_ids(arguments)
            or reference_file_ids(arguments, include_redacted=True)
        ):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "This tool cannot use conversation file references or temporary download links. "
                            "The tool was not executed. Use its declared inputs."
                        ),
                    }
                ],
                "is_error": True,
            }

        try:
            arguments = resolve_file_handles(arguments, self._reference_urls)
        except UnknownFileReference:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "UNKNOWN_FILE_REFERENCE: Use an exact file_ref from the current "
                            "conversation attachments or generated-file results. The tool was "
                            "not executed. Do not construct URLs or ask for a re-upload."
                        ),
                    }
                ],
                "is_error": True,
            }

        foreign_file_ids = (
            reference_file_ids(arguments, include_redacted=True)
            - self._reference_file_ids
        )
        if foreign_file_ids:
            logger.warning(
                "[MCPProxy] Refused %s on '%s': reference link to a file outside "
                "this conversation",
                original_tool_name,
                server.name,
                extra={"file_ids": sorted(map(str, foreign_file_ids))},
            )
            return {
                "content": [{"type": "text", "text": FOREIGN_REFERENCE_NOTICE}],
                "is_error": True,
            }

        if turn is not None:
            refusal = turn.begin_call(original_tool_name, arguments)
            if refusal:
                return {
                    "content": [{"type": "text", "text": refusal}],
                    "is_error": True,
                }

        # Use the request's issued link, not a token copied/generated by the
        # model. Admission runs first; resolution uses the trusted origin and file route.
        arguments = use_current_file_references(arguments, self._reference_urls)
        arguments, template_notice = self._with_document_template(
            server, original_tool_name, arguments
        )

        logger.debug(f"[MCPProxy] Calling {original_tool_name} on '{server.name}'")

        if await self._is_circuit_open(server.id):
            return self._keeping_document_text(
                server,
                original_tool_name,
                arguments,
                self._unavailable_result(tool_name, arguments),
            )

        if server.id in self._failed_server_ids:
            if server.id in self._insecure_transport_server_ids:
                return {
                    "content": [
                        {"type": "text", "text": INSECURE_CREDENTIAL_TRANSPORT_NOTICE}
                    ],
                    "is_error": True,
                }
            return self._keeping_document_text(
                server,
                original_tool_name,
                arguments,
                self._unavailable_result(tool_name, arguments),
            )

        try:
            client = await self._get_or_create_client(server)
        except Exception as exc:
            logger.warning(f"[MCPProxy] Failed to connect to '{server.name}': {exc}")
            self._mark_server_failed(server.id)
            if isinstance(exc, MCPInsecureCredentialTransportError):
                self._insecure_transport_server_ids.add(server.id)
                return {
                    "content": [
                        {"type": "text", "text": INSECURE_CREDENTIAL_TRANSPORT_NOTICE}
                    ],
                    "is_error": True,
                }
            return self._keeping_document_text(
                server,
                original_tool_name,
                arguments,
                self._unavailable_result(tool_name, arguments),
            )

        budget = current_execution_budget()
        if budget is not None:
            budget.check_active()
            await authorize_current_execution()
            budget.reserve_tool_call()

        try:
            # Execute tool with timing
            start_time = time.perf_counter()
            result = await client.call_tool(original_tool_name, arguments)
            if turn is not None:
                turn.record_result(original_tool_name, arguments, result)
            elapsed_ms = (time.perf_counter() - start_time) * 1000

            is_error = result.get("is_error", False)
            status = "ERROR" if is_error else "OK"
            logger.debug(
                f"[MCPProxy] {original_tool_name} completed in {elapsed_ms:.0f}ms [{status}]"
            )
            # A protocol-level result proves the server responded, even when
            # its tool reports an application or permission error. Only client
            # failures count toward the server-wide circuit breaker.
            await self._record_success(server.id)
            auth_denied = self._is_auth_denied_result(result)
            invalid_arguments = self._is_invalid_arguments_result(result)
            result = self._truncate_tool_result(result, server.purpose)
            if is_error:
                blocks: list[Any] = list(result.get("content") or [])
                if auth_denied:
                    blocks.append({"type": "text", "text": AUTH_DENIED_NOTICE})
                # Invalid arguments need a corrected call, not a different file
                # reader. Keep recovery guidance after truncation in either case.
                hint = (
                    "Correct the invalid arguments using the tool requirements and "
                    "retry the same tool. This error does not indicate a file-reading failure."
                    if invalid_arguments
                    else self._reference_fallback_hint(tool_name, arguments)
                )
                if hint:
                    blocks.append({"type": "text", "text": hint})
                if auth_denied or hint:
                    result = {**result, "content": blocks}
            if template_notice:
                result = {
                    **result,
                    "content": [
                        *(result.get("content") or []),
                        {"type": "text", "text": template_notice},
                    ],
                }
            # Rejected arguments get a corrected call, which keeps the text.
            if invalid_arguments:
                return result
            return self._keeping_document_text(
                server, original_tool_name, arguments, result
            )
        except MCPAuthenticationError:
            return {
                "content": [{"type": "text", "text": AUTH_DENIED_NOTICE}],
                "is_error": True,
            }
        except MCPClientError:
            self._mark_server_failed(server.id)
            await self._record_failure(server.id)
            raise
        except Exception:
            self._mark_server_failed(server.id)
            await self._record_failure(server.id)
            raise

    def round_refusals(
        self, tool_calls: Iterable[tuple[str, dict[str, Any] | None]]
    ) -> dict[int, str]:
        """Reserve intent and return refusals by position in the full response."""
        if not self._flow_turns:
            return {}
        flows: list[tuple[int, FlowTurn, str, dict[str, Any]]] = []
        reading_runs: set[FlowTurn] = set()
        for index, (name, arguments) in enumerate(tool_calls):
            entry = self._tool_registry.get(name)
            if not entry or entry[0].id not in self._flow_turns:
                continue
            server, tool, _ = entry
            turn = self._flow_turns[server.id]
            flows.append((index, turn, tool, arguments or {}))
            if tool == "read_run":
                reading_runs.add(turn)
                # A read cut by the call limit or approval still needs verification.
                turn.begin_read(arguments)
            elif tool == "sketch_flow":
                turn.prefer_sketch()

        refusals: dict[int, str] = {}
        # An invalid proposal may be corrected in a later response only.
        sketches: set[FlowTurn] = set()
        for index, turn, tool, arguments in flows:
            reason = turn.refusal(tool, arguments, reading_run=turn in reading_runs)
            if reason:
                refusals[index] = reason
            elif tool == "sketch_flow":
                if turn in sketches:
                    refusals[index] = "Only one proposal per round."
                sketches.add(turn)
        return refusals

    async def call_tools_parallel(
        self,
        tool_calls: list[tuple[str, dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """
        Execute multiple tool calls in parallel.

        Every call runs concurrently; calls to one server share its connection,
        or its connect failure, through the server's lock.

        Args:
            tool_calls: List of (tool_name, arguments) tuples

        Returns:
            List of results in same order as input
        """
        if not tool_calls:
            return []

        budget = current_execution_budget()
        if budget is not None:
            budget.check_active()
            if budget.tool_calls + len(tool_calls) > budget.limits.tool_calls:
                raise ExecutionLimitReached("tool_calls")

        await authorize_current_execution()

        # Log all tools being called
        tool_names = [name for name, _ in tool_calls]
        logger.debug(f"[MCPProxy] Executing {len(tool_calls)} tool(s): {tool_names}")
        total_start = time.perf_counter()

        # Direct callers may not have checked the round before dispatch.
        refusals = self.round_refusals(tool_calls)

        # Each call connects to its server on first use (under the server's
        # lock, so parallel calls to one server share one connect attempt).
        async def execute_single(
            index: int, tool_name: str, arguments: dict[str, Any]
        ) -> dict[str, Any]:
            if index in refusals:
                return {
                    "is_error": True,
                    "content": [{"type": "text", "text": refusals[index]}],
                }
            try:
                return await self.call_tool(tool_name, arguments)
            except ExecutionLimitReached:
                raise
            except Exception:
                logger.error(f"[MCPProxy] Tool {tool_name} failed")
                failed: dict[str, Any] = {
                    "content": [{"type": "text", "text": "Error executing tool."}],
                    "is_error": True,
                }
                entry = self._tool_registry.get(tool_name)
                if entry is None:
                    return failed
                return self._keeping_document_text(
                    entry[0], entry[1], arguments, failed
                )

        if budget is not None:
            # The first orchestration delivery has one active tool at a time.
            # Each dispatch, nested rounds included, spends the shared
            # allowance and authorizes on the request's database session,
            # which concurrent calls cannot share.
            results = [
                await execute_single(index, name, args)
                for index, (name, args) in enumerate(tool_calls)
            ]
        else:
            results = await asyncio.gather(
                *(
                    execute_single(index, name, args)
                    for index, (name, args) in enumerate(tool_calls)
                )
            )

        total_elapsed_ms = (time.perf_counter() - total_start) * 1000
        error_count = sum(1 for r in results if r.get("is_error"))
        logger.debug(
            f"[MCPProxy] Completed {len(tool_calls)} tool(s) in {total_elapsed_ms:.0f}ms "
            f"({error_count} errors)"
        )

        return list(results)

    async def approved_app_view(self, prefixed_tool_name: str) -> McpAppViewInfo | None:
        """The MCP App view an administrator approved for this tool.

        The view is the snapshot stored when the server was synced, found by
        the hash approved with the tool definition. The server is not asked:
        what a browser runs is never something it could have changed since
        the review. A tool without an approved view, and every failure, gives
        None; a view never fails the tool result.
        """
        if not get_settings().mcp_apps_enabled or self._app_view_repo is None:
            return None

        entry = self._tool_registry.get(prefixed_tool_name)
        if entry is None:
            return None
        server, original_name, _ = entry

        db_tool = next(
            (tool for tool in server.tools if tool.name == original_name), None
        )
        if db_tool is None or db_tool.ui_resource_sha256 is None:
            return None
        uri = get_ui_resource_uri(db_tool.meta)
        if uri is None:
            return None

        cache_key = (server.id, uri)
        if cache_key in self._app_view_cache:
            return self._app_view_cache[cache_key]
        # Look each view up once per turn, even when the lookup fails.
        self._app_view_cache[cache_key] = None

        try:
            info = await self._app_view_repo.find_view(
                tenant_id=server.tenant_id,
                mcp_server_id=server.id,
                uri=uri,
                content_hash=db_tool.ui_resource_sha256,
            )
        except Exception as exc:
            logger.warning(
                "[MCPProxy] Failed to look up app view %s of '%s': %s",
                uri,
                server.name,
                exc,
            )
            return None

        self._app_view_cache[cache_key] = info
        return info

    async def close(self):
        """Close all connections, from any task.

        Every client is first asked to end synchronously (request_disconnect),
        so a close cut off at its first await by the finalization budget still
        ends them; then the clients are disconnected together, so a server
        that hangs up slowly does not delay the others. Errors are logged per
        server.
        """
        if not self._clients:
            self._failed_server_ids.clear()
            return

        clients = dict(self._clients)
        self._clients.clear()
        self._failed_server_ids.clear()
        # Ask every connection to end before the first await: a close whose
        # finalization budget is already spent is cut off right there, and
        # the connections must still unwind on their own.
        for client in clients.values():
            client.request_disconnect()
        results = await asyncio.gather(
            *(client.disconnect() for client in clients.values()),
            return_exceptions=True,
        )
        for server_id, result in zip(clients, results):
            if isinstance(result, BaseException):
                logger.warning(
                    f"[MCPProxy] Error disconnecting from {server_id}: {result}"
                )
        logger.debug(
            f"[MCPProxy] Session closed, {len(clients)} connection(s) cleaned up"
        )

    async def __aenter__(self):
        """Async context manager entry - no connections yet (lazy)."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Async context manager exit - close all connections."""
        await self.close()
