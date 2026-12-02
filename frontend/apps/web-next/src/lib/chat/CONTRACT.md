# Chat stream contract (conversation API version 3)

The React app (web-next) receives chat answers as a Vercel AI SDK
**UI Message Stream**. This document is the shared contract between the
backend encoder and the client, derived from the code as it is; where the
code was ambiguous it was changed and the change is called out.

| Side     | Code                                                                                                                                  |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Backend  | `backend/src/eneo/conversations/ui_message_stream.py` (used by `conversations_router.chat` when `version=3` and `stream=true`)        |
| Client   | `src/lib/chat/transport.ts`, `types.ts`, `map-session.ts`; consumed by `useChat` in `src/features/chat/chat-view.tsx`                 |
| Fixtures | `backend/tests/fixtures/ui_message_stream/*.json` (shared by both test suites, see [Fixtures](#fixtures))                             |
| Tests    | `backend/tests/unittests/conversations/test_ui_message_stream*.py`, `src/lib/chat/contract.test.ts`, `src/lib/chat/transport.test.ts` |

## Pinned SDK versions

`frontend/apps/web-next/package.json` pins exact versions (no caret):

- `ai` **6.0.291**
- `@ai-sdk/react` **3.0.294**

Every statement below about client behaviour ("the SDK throws…", "status
becomes…") was verified against these versions. See
[Bumping the SDK](#bumping-the-sdk) before changing them.

## Transport

- Client → `POST /api/v1/conversations/?version=3` (`CHAT_API` in
  `lib/api/base.ts`), same origin, straight to the backend that serves the
  app: no proxy. The request goes through `apiFetch` like every other API
  request, so it carries the browser session cookie and the
  `Eneo-Session-Generation` header, and a refused response is handled once by
  the session owner (`handleRefusal`, `lib/api/refusal.ts`). Aborting the
  answer aborts that fetch.
- Response: `200`, `content-type: text/event-stream`, marker header
  `x-vercel-ai-ui-message-stream: v1`. **Data-only SSE**: every event is one
  `data: <json>` line; the last event is `data: [DONE]`. The server sends a
  comment line (`: ping - …`) every 15 s while idle (for example while an
  approval is pending); the SDK parser ignores comments.
- A non-2xx response carries the backend's JSON error body
  (`{"message": …, "code": …, "eneo_error_code": …}`). The transport turns it
  into an `EneoApiError` (status, code, reason, trace id) before the SDK sees
  it, so the chat can say what happened in a sentence (`chat-error.ts`); no
  stream is opened.

### Request body (`ConversationBody`, `types.ts`)

The backend owns the history: only the **latest question** is sent, never
the message array. `transport.ts` builds the body from the last user
message's text parts (joined with `\n`) and the per-send options
`sendMessage(…, { body })` provides.

| Field                     | Type                                       | Notes                                                                                       |
| ------------------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------- |
| `question`                | `string`                                   | The user's text.                                                                            |
| `stream`                  | `true`                                     | Always `true` on this path.                                                                 |
| `files`                   | `{ id: string }[]`                         | Uploaded attachment ids (defaults to `[]`).                                                 |
| `session_id`              | `string \| null`                           | Continue a conversation.                                                                    |
| `assistant_id`            | `string \| null`                           | Start one with an assistant (also the personal/default assistant).                          |
| `group_chat_id`           | `string \| null`                           | Start one with a group chat.                                                                |
| `tools`                   | `{ assistants: { id, handle }[] } \| null` | @mention of a group-chat member.                                                            |
| `disabled_capabilities`   | `CapabilityPurpose[]`                      | Capabilities the user turned off for this message.                                          |
| `disabled_mcp_server_ids` | `string[]`                                 | MCP servers the user turned off; can never enable one.                                      |
| `require_tool_approval`   | `boolean`                                  | Ask before running MCP tools. Requires `stream: true`; rejected with `400` for group chats. |

Exactly one of `session_id`, `assistant_id`, `group_chat_id` identifies the
target (backend `ConversationRequest`). The partner is the space's default
assistant (`type=default-assistant`, the personal assistant in the personal
space), a named assistant (`type=assistant`) or a group chat
(`type=group-chat`). A group chat that was converted to an assistant keeps
its id, so a `type=group-chat` link whose id names no group chat but an
assistant in the space opens that assistant (`space-chat.client.tsx` rewrites
the URL).

## Stream parts

All parts are JSON objects with a `type` discriminator. Fields marked
_eneo_ are Eneo-specific payloads carried inside the SDK's extension points
(`providerMetadata.eneo` or custom `data-*` parts). Every part the backend
emits is listed; the SDK rejects anything else (see
[Failures](#what-the-client-treats-as-failure)).

### Lifecycle

| Part     | Fields      | Notes                                                                                                                                                                                                                                         |
| -------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `start`  | `messageId` | First part. `messageId` is the **question id** (the persisted `Message.id`), so the live assistant message gets the id history will use. Falls back to a random uuid only if the backend has no question id (it always has one on this path). |
| `finish` | —           | Last part before `[DONE]`. No `finishReason` is sent.                                                                                                                                                                                         |
| `error`  | `errorText` | Provider/stream failure. Always preceded by `data-error`; see [Terminal states](#terminal-states). `errorText` may be empty; the UI then shows its generic message.                                                                           |

### `data-session` (eneo)

Emitted once, right after `start`; replaces the v2 `first_chunk`. Not
transient, so it lands in `message.parts` (first part of every live answer).

```json
{
  "type": "data-session",
  "data": {
    "session_id": "<uuid>",
    "completion_model": {/* CompletionModelPublic (OpenAPI), or null */},
    "files": [/* FilePublic[] — the question's uploaded attachments */],
    "web_search_references": [],
    "mcp_tool_references": [/* McpToolReferencePublic[] known at start (usually []) */],
    "answering_assistant": { "id": "<uuid>", "handle": "…" } /* group chat member; else null */,
    "stated_context": {
      "at": "2026-11-27T14:32:10+01:00",
      "date": "2026-11-27",
      "time": "14:32",
      "iso_week": 48,
      "time_zone": "Europe/Stockholm",
      "utc_offset": "UTC+01:00"
    } /* key absent when the turn stated nothing */
  }
}
```

The client reads `session_id` (to continue the conversation and to enable
title generation), `answering_assistant`, and `completion_model.{id,name,nickname,token_limit}`.

`stated_context` is what the turn told the model about the present, value for
value: the date, the local time (`null` for a turn told the date alone), the
ISO week and the zone, all in the deployment's time zone. The Aktivitet panel
shows it above the steps. The same object is saved with the answer and
returned as `stated_context` on each message of the conversation history
(`null` for turns from before it was recorded).

### Text and reasoning

| Part              | Fields        | Notes                                                      |
| ----------------- | ------------- | ---------------------------------------------------------- |
| `reasoning-start` | `id`          | `id` = `reasoning-N`, N counting from 0 per answer.        |
| `reasoning-delta` | `id`, `delta` |                                                            |
| `reasoning-end`   | `id`          |                                                            |
| `text-start`      | `id`          | `id` = `text-N`.                                           |
| `text-delta`      | `id`, `delta` | One delta per provider token (the UI throttles rendering). |
| `text-end`        | `id`          |                                                            |

A **part** is one contiguous block. Reasoning precedes the answer within a
model round; opening text closes an open reasoning part and vice versa. A
later round (after a tool call) that starts with text or reasoning opens a
new part (`text-1`, `reasoning-1`, …); the paragraph break the adapter puts
in front of a later round is dropped when it would start a new part and kept
when it continues the current one. The SDK projects each part to
`{ type: "text", text, state }` / `{ type: "reasoning", id, text, state }`
with `state: "streaming"` until the matching `-end` sets `"done"`.

### `source-document` (citations)

```json
{
  "type": "source-document",
  "sourceId": "<info blob id>",
  "mediaType": "text/plain",
  "title": "…",
  "providerMetadata": { "eneo": {/* InfoBlobAskAssistantPublic */} }
}
```

Emitted for references retrieved **before** generation (right after
`data-session`) and for references found while answering (right after the
`text-delta` that carried them). Each `sourceId` is emitted **once** per
stream. The SDK keeps it as a `source-document` part in stream order
(`filename` is absent).

### `file` (generated files)

```json
{
  "type": "file",
  "url": "<base>/api/v1/files/<id>/download/?token=<signed>",
  "mediaType": "image/png",
  "filename": "generated.png",
  "providerMetadata": { "eneo": {/* FilePublic */, "tool_call_id": "call-1" } }
}
```

`url` is a signed inline-download link valid for 24 h. The pinned SDK keeps
only `mediaType`, `url` and `providerMetadata` on the part — **`filename` is
dropped**, so read the name from `providerMetadata.eneo.name`. The file part
may arrive while a text part is still open.

`providerMetadata.eneo` is the `FilePublic` dump followed by `tool_call_id`:
the tool call that produced the file (an image, a generated document), or
`null` when unknown. A client places the file with that call (for example a
Markdown document in the document workspace). Typed as `EneoFileMetadata`
(`types.ts`). In history the link runs the other way: the persisted call
lists its files in `generated_file_ids`.

### Tool calls (`dynamic-tool` parts)

The backend streams **status snapshots** of MCP tool calls, never tool
results. All tool parts carry `dynamic: true`, `toolCallId` and
`providerMetadata.eneo`:

```json
"providerMetadata": { "eneo": {
  "server_name": "files", "title": "Read a file", "purpose": null,
  "is_internal": true, "is_bundled": null, "app_view": null,
  "approved": null, "result_status": "succeeded"
} }
```

The keys always come in this order (typed as `EneoToolMetadata` in
`types.ts`); each chunk carries the values of the snapshot it came from.

- `purpose` names the capability a provider serves (`"web_search"`,
  `"image_generation"`) or is null.
- `is_internal` (`true`/`false`/`null`) says whether the call ran on one of
  Eneo's own servers, stamped by the server the call was **routed** to —
  never inferred from `server_name`, which an admin may set to "files" or
  "knowledge" on an external server. `null` means the backend did not know
  (older rows).
- `is_bundled` says whether the call ran on a server built into Eneo (the
  bundled tool runtime), decided by the server's auth type.
- `app_view` is the tool's approved MCP App view,
  `{ "view_id", "mcp_server_id", "ui" }` (`ui` is the view's render policy,
  e.g. `{ "prefersBorder": true }`), or `null`. It is known from the
  announcement on, so a client can open the view while the arguments are
  still being written.
- `approved` (`true`/`false`/`null`) and `result_status` are the snapshot's
  approval and execution status (`pending`, `approved`, `succeeded`,
  `failed`, `denied`, `timeout_denied`, or `null`).

| Part                    | Extra fields                        | Emitted when                                                                                                            |
| ----------------------- | ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `tool-input-start`      | `toolName`                          | The call is announced before its arguments are written (`arguments` null, not finished). At most once, and only first.  |
| `tool-input-delta`      | `inputTextDelta` (no metadata)      | The next piece of the argument JSON of a started call whose input is not yet available.                                 |
| `tool-input-available`  | `toolName`, `input` (arguments)     | The first snapshot with arguments, or any first snapshot that is already finished. Once, always before the output part. |
| `tool-output-available` | `output: { "status": "succeeded" }` | `result_status` is `succeeded`                                                                                          |
| `tool-output-error`     | `errorText: <result_status>`        | `result_status` is `failed`, `denied`, `timeout_denied`                                                                 |

A streamed call therefore reads, for example:

```text
tool-input-start      { toolCallId: "call-doc", toolName: "create_document", eneo: { app_view: {…}, result_status: "pending" } }
tool-input-delta      { toolCallId: "call-doc", inputTextDelta: "{\"title\": \"Pl" }
tool-input-delta      { toolCallId: "call-doc", inputTextDelta: "an\"}" }
tool-input-available  { toolCallId: "call-doc", input: { title: "Plan" }, … }
tool-output-available { toolCallId: "call-doc", output: { status: "succeeded" }, … }
```

Rules:

- `toolCallId` is the provider's tool call id. A snapshot entry without one
  gets a generated uuid that stays stable for its position in the list.
- Each `(toolCallId, part type)` pair is emitted **once**; repeated
  snapshots add nothing. A `tool-input-start` is never sent after the
  call's `tool-input-available` (it would put a known input back into
  streaming).
- `tool-input-delta` is sent only between a call's `tool-input-start` and
  its `tool-input-available`. Deltas for a call that was never started (the
  SDK throws on those) and deltas after the input is available (the
  complete arguments supersede them) are dropped. A call whose first
  snapshot already has its arguments has no start and no deltas.
- `tool-input-available` **always precedes** an output part for the same
  id. The SDK throws (`No tool invocation found…`) for an output it has not
  seen the input of; before this contract a denied approval produced exactly
  that, because a denied call's first snapshot is already terminal. The
  encoder now announces the input first (**backend change**).
- `result_status: "approved"` (the call was approved and is about to run) is
  an input-phase status: only `tool-input-available` is emitted for it.
- The SDK projects the call to one `dynamic-tool` part updated in place:
  `state` is `input-streaming` (after `tool-input-start`; `input` is
  `undefined`, then the partially parsed argument JSON after each delta) →
  `input-available` → `output-available` | `output-error`;
  `callProviderMetadata` holds the metadata from the latest input part
  (`tool-input-start`, then `tool-input-available`; deltas carry none),
  `resultProviderMetadata` the one from the output part.

The client never executes tools: `useChat` has no `onToolCall`, and the
transport never adds tool outputs (`addToolOutput`,
`addToolApprovalResponse`) or resubmits (`sendAutomaticallyWhen` is unset).
The SDK's own `tool-approval-request` part is **not used**.

### `data-mcp-tool-references` (eneo)

```json
{
  "type": "data-mcp-tool-references",
  "data": {
    "mcp_tool_references": [
      {
        "id": "<uuid>",
        "uri": "mcp://…",
        "mime_type": "text/markdown",
        "content": "…",
        "meta": {},
        "tool_call_id": "call-1",
        "mcp_tool_name": "files__read_file"
      }
    ]
  }
}
```

MCP resource citations produced by a tool call; emitted with the snapshot
that carries them, before that snapshot's tool parts. Not transient (one
part per batch, no id).

### `data-consultation` (eneo)

The part carries a public `ConsultationInfo` snapshot. Its ID is the consultation
ID. Updates replace the same part as the specialist works. A specialist's
pending approval carries the approval ID and the tool call IDs awaiting a decision.
The parent's final answer continues on the ordinary text stream. View steps renders
the specialist's question, answer, sources and tool calls from this part. History
maps persisted consultations back to the same parts. An interrupted consultation
reopens as incomplete, with no actionable approval.

### `data-tool-approval` (eneo) — see [Tool approval](#tool-approval)

```json
{ "type": "data-tool-approval", "id": "<approval_id>", "data": {
  "approval_id": "<approval_id>",
  "status": "pending" | "approved" | "denied" | "timeout_denied",
  "tools": [ { "server_name", "tool_name", "arguments", "tool_call_id",
               "approved": true | false | null, "result_status": …, "is_internal": … } ] } }
```

`id` = `approval_id`, so every update **replaces the same part in place**.

### `data-token-usage` (eneo, transient)

```json
{
  "type": "data-token-usage",
  "transient": true,
  "data": { "prompt_tokens": 12, "completion_tokens": 3, "turn_tokens": 15 }
}
```

Delivered to `onData` only; never stored in `message.parts`. Arrives after
the answer text (the text part may still be open).

### `data-error` (eneo, transient)

```json
{
  "type": "data-error",
  "transient": true,
  "data": { "code": 503, "reason": "provider_unavailable" }
}
```

The numeric completion error code may be an HTTP status or an Eneo code.
Optional `reason` preserves the public provider failure identifier already used
by v2, such as `provider_timeout` or `stream_error`. The UI localizes a known
reason before falling back to its numeric-code mapping; it never guesses the
reason from provider text. Older frames without a reason remain valid. Always
immediately followed by `error`.

## Ids

| Id                     | Live stream                                                 | Persisted turn (`map-session.ts`)                                                          |
| ---------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Assistant message      | `start.messageId` = question id                             | `Message.id` (same value)                                                                  |
| User message           | Generated by the SDK (`generateId`)                         | `${Message.id}-q`                                                                          |
| Text / reasoning parts | `text-N` / `reasoning-N` (reasoning keeps `id` on its part) | No ids (one `reasoning` part, one `text` part)                                             |
| Tool call              | `toolCallId` = provider id or generated uuid                | `tool_call_id`, else `${Message.id}-tool-<part index>`                                     |
| Source                 | `sourceId` = info blob id                                   | `reference.id`                                                                             |
| Approval               | `data-tool-approval.id` = `approval_id`                     | Not reconstructed (`providerMetadata.eneo.approved` on the tool part records the decision) |

Consequences: after a reload the assistant message keeps its id; the user
message id changes (random → `-q`); `data-session`, `data-mcp-tool-references`
and `data-tool-approval` parts do not exist in history (the equivalent data
is on `message.metadata`: `mcpToolReferences`, `generatedFiles`,
`answeringAssistant`, `tokens`, `completionModel`); generated files are
`file` parts live but `metadata.generatedFiles` in history.

Persisted tool parts map `result_status` to `state: "output-available"`
(`succeeded` or missing) or `"output-error"` with `errorText = result_status`,
`output: { status }`, and carry the same keys as a streamed call in
`providerMetadata.eneo` (`server_name`, `title`, `purpose`, `is_internal`,
`is_bundled`, `app_view`, `approved`, `result_status`), plus
`generated_file_ids` (the files the call produced). A key the row lacks is
`null`.

## Ordering guarantees

1. `start`, then `data-session`.
2. Pre-retrieved `source-document` parts (deduplicated).
3. The body, in completion order:
   - text and reasoning as described above; a `source-document` follows the
     delta that cited it;
   - for a tool-call snapshot: approval decisions (`data-tool-approval`
     updates), then `data-mcp-tool-references`, then the tool parts (input
     before output per call);
   - `tool-input-delta` parts where the model writes a started call's
     arguments;
   - `data-tool-approval` (`pending`, `timeout_denied`) at the moment the
     backend pauses / gives up;
   - `file` parts where the adapter produced them;
   - `data-token-usage` after the final text of the turn.
4. Open reasoning/text parts are closed (`reasoning-end`, `text-end`).
5. `finish`, then `[DONE]`.

On an `ERROR` completion the encoder emits `data-error`, `error`, then still
closes open parts and sends `finish` + `[DONE]` so the SSE stream is
well-formed for any consumer; the SDK **stops at `error`** and never applies
what follows.

## Terminal states

What `useChat` ends in, verified against the pinned versions:

| Stream ends with                                                | `status` | `error`                     | `onFinish`                                            | Message                                                                                                                                                                             |
| --------------------------------------------------------------- | -------- | --------------------------- | ----------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `finish` (+ `[DONE]`)                                           | `ready`  | `undefined`                 | `isError: false, isAbort: false`                      | Complete; parts `done`.                                                                                                                                                             |
| `error` part                                                    | `error`  | `Error(errorText)`          | `isError: true` (after `onError`)                     | Kept as far as it got; open text parts stay `state: "streaming"`. `data-error.code` reached `onData` just before.                                                                   |
| User `stop()` (fetch aborted)                                   | `ready`  | `undefined`                 | `isAbort: true, isError: false`; `onError` not called | Partial answer stays on screen. The backend sees the disconnect, stops generating and persists the partial answer/reasoning in the background.                                      |
| Connection closed without a terminal part                       | `error`  | `StreamContractError`       | `isError: true`                                       | Partial, never shown as finished. **Client change**: the SDK alone would report `ready`; `transport.ts` wraps the stream and fails it when it closes without `finish`/`error`.      |
| `[DONE]` without `finish`                                       | `error`  | `StreamContractError`       | `isError: true`                                       | `[DONE]` is framing, not a terminal part.                                                                                                                                           |
| Invalid JSON event, unknown part type, part for an unstarted id | `error`  | SDK parse/validation error  | `isError: true`                                       | Partial.                                                                                                                                                                            |
| Unknown `data-*` part                                           | `error`  | `StreamContractError`       | `isError: true`                                       | **Client change**: the SDK would append it silently; the transport allows only the five `data-*` types above (`DATA_PART_TYPES`). Add a part type on both sides, fixtures included. |
| Non-2xx response                                                | `error`  | `Error(response body text)` | `isError: true`                                       | No assistant message.                                                                                                                                                               |

Cancel semantics decided here: **a cancel is only ever initiated by the
client** (`stop()`); the backend has no "abort" part and a server-side
interruption is a failure. The SDK never retries or resubmits on any of
these outcomes (`sendAutomaticallyWhen` unset; `onFinish` is informational).
"Försök igen" is an explicit new `sendMessage` by the user.

`onData` receives the live chunk object. For a part reconciled by id the
first chunk becomes the part and its `data` is overwritten on each update,
so read what you need synchronously (as `chat-view.tsx` does).

## Tool approval

Approval is an Eneo flow over the open stream; the SDK's tool-approval
machinery is not involved. `useChat` sees only `data-tool-approval` parts
and ordinary tool parts.

1. The request carries `require_tool_approval: true` (and `stream: true`;
   group chats are rejected with `400`). A tool of Eneo's own servers that
   declares the MCP annotation `destructiveHint: true` (the flow chat's run,
   review and publish tools) is asked about in the person's own streamed
   conversation even without the flag. Where nobody can be asked (no stream,
   a group chat, a visitor) such a call is not run: its tool part ends in
   `tool-output-error "denied"` and the model is told why
   (`reason: "confirmation_unavailable"`). A call also ends that way, with
   `reason: "shared_call_id"`, when the model gave its call id to more than
   one call and a call under that id needs a decision, which names a call
   only by its id.
2. When the model calls MCP tools that need approval the backend registers
   an `approval_id` (uuid, Redis, TTL `mcp_tool_approval_ttl_seconds`, 305 s
   by default) and emits `data-tool-approval` with `status: "pending"`,
   `approved: null` per tool. The stream **stays open**, kept alive by the
   15 s ping comments, while the backend waits up to
   `mcp_tool_approval_timeout_seconds` (300 s by default).
3. The UI decides through the existing endpoint — never through the SDK:
   `POST /api/v1/conversations/approve-tools/?approval_id=<id>` with body
   `[{ "tool_call_id": "…", "approved": true|false }, …]`. Partial lists are
   accepted (`decisions_remaining` in the response); the wait ends once
   every call has a decision; omitted calls count as rejected when the
   request is finalized. Responses: `200` `ToolApprovalResponse`, `404`
   unknown/expired, `403` not the owner, `409` already decided differently,
   `429` more than 20 submissions per minute.
4. The backend resumes on the same stream with the decision snapshot, which
   the encoder turns into (**backend change**: the decision used to be
   visible only through the tool parts):

   | Outcome                           | `data-tool-approval.status` | Per tool                                                     | Then                                                                                                                                                             |
   | --------------------------------- | --------------------------- | ------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
   | Pending                           | `pending`                   | `approved: null`, `result_status: null`                      | Stream idle (pings).                                                                                                                                             |
   | At least one call approved        | `approved`                  | `approved: true/false`, `result_status: "approved"/"denied"` | `tool-input-available` for every call; approved ones run (`tool-output-available` / `tool-output-error "failed"`), denied ones get `tool-output-error "denied"`. |
   | Every call denied                 | `denied`                    | `approved: false`, `result_status: "denied"`                 | `tool-input-available` + `tool-output-error "denied"` per call; the model continues without the tools.                                                           |
   | Nobody decided within the timeout | `timeout_denied`            | `approved: false`, `result_status: "timeout_denied"`         | `tool-input-available` + `tool-output-error "timeout_denied"` per call; the approval is deleted server-side (`404` on a late decision).                          |

   The approval-level status summarizes; the per-tool `approved` flags are
   authoritative for mixed decisions.

5. The turn then finishes normally (`finish`). An approval never fails the
   request by itself.

Several approvals can occur in one turn (one part each, distinct ids).

## Questions to the person

An assistant may end a turn by asking the person one question (the
backend's built-in `eneo_ask_user` function tool, offered when the request
carries `allow_questions: true`; ignored for group chats and without
streaming). The question is an ordinary tool part, so no new part type is
involved:

- `toolName: "ask_user"`, `providerMetadata.eneo.server_name: "questions"`,
  `is_internal: true`, `result_status: "succeeded"` and
  `structured_content: { question, header, options: [{ label, description }],
multi_select }`. A question the backend refused (fewer than two options,
  a second question in the same round) has `result_status: "failed"` and no
  structured content.
- The turn then finishes normally (`finish`); the backend does not wait.
- The client shows the question above its composer while the last message
  is that answer. Any message the person sends next is the answer (the
  client sends the picked labels as plain text); the backend replays the
  call and its result before it, so the model reads the answer in context.
- In history the part keeps the same metadata (`structured_content` is
  persisted for internal calls), so a reload shows an unanswered question
  again and an answered one as the message that answered it.

## What the client treats as failure

Never shown as a finished answer (`status: "error"`, `onFinish.isError`):

- the stream closes (EOF) before a `finish` or `error` part — including a
  `[DONE]` line without `finish`;
- an event whose `data:` is not valid JSON;
- a part whose `type` the SDK schema does not know, or a known type with
  missing required fields;
- a `data-*` part not in `DATA_PART_TYPES`;
- a delta/end for a text or reasoning id that was never started, or an
  output for a tool call that was never announced;
- an `error` part, even when `finish` follows it;
- a non-2xx response.

Only the user's own `stop()` ends a stream early without failure.

## Fixtures

`backend/tests/fixtures/ui_message_stream/<name>.json`, one representative
turn each:

| Fixture                  | Ends with | Shows                                                                |
| ------------------------ | --------- | -------------------------------------------------------------------- |
| `plain-text`             | `finish`  | Text + token usage (transient part).                                 |
| `reasoning-and-text`     | `finish`  | Reasoning part before the text part.                                 |
| `tool-call-with-output`  | `finish`  | Tool input → MCP references → output.                                |
| `tool-failure`           | `finish`  | `tool-output-error "failed"`; the turn still finishes.               |
| `tool-approval-approved` | `finish`  | `pending` → `approved` (same part id) → call runs.                   |
| `tool-approval-denied`   | `finish`  | `pending` → `denied` → input + `tool-output-error "denied"`.         |
| `tool-approval-timeout`  | `finish`  | `pending` → `timeout_denied` → `tool-output-error "timeout_denied"`. |
| `file-part`              | `finish`  | Generated image with a signed url (token pinned to `fixture-token`). |
| `generated-document`     | `finish`  | A bundled call's Markdown `file` part, `tool_call_id` set.           |
| `tool-input-streaming`   | `finish`  | View-bearing bundled call: start → two deltas → input → output.      |
| `sources`                | `finish`  | Pre-retrieved and in-stream citations, deduplicated.                 |
| `cancelled-mid-stream`   | truncated | The prefix a cancelled client saw: no `finish`, no `[DONE]`.         |
| `backend-error`          | `error`   | Partial text, `data-error` + `error`, then the trailing close.       |

File format:

```json
{
  "name": "plain-text",
  "description": "…",
  "terminal": "finish" | "error" | "truncated",
  "events": [ /* the exact JSON payloads, in order; [DONE] is implied unless truncated */ ],
  "ui": {
    "status": "ready" | "error",
    "error": { "message": "…", "code": 503 },      // error fixtures only
    "message": { "id": "<question id>", "role": "assistant", "parts": [ /* SDK projection */ ] }
  }
}
```

`events` is asserted by the backend
(`test_ui_message_stream_fixtures.py`: the scripted `Completion` stream for
each scenario must encode to exactly these events; a truncated fixture must
be a strict prefix). `ui` is asserted by web-next (`contract.test.ts`: the
events, framed as SSE and fetched through `createChatTransport()` into the
SDK's `Chat`, must settle with that status and exactly those parts;
`cancelled-mid-stream` is additionally driven as a user abort).
`transport.test.ts` covers the malformed/interrupted cases.

The `data-session.completion_model` in the fixtures is the complete
`CompletionModelPublic` dump: adding a field to that model changes every
fixture (regenerate, below).

## Bumping the SDK

1. Change both pins in `frontend/apps/web-next/package.json` to the new
   exact versions (keep `ai` and `@ai-sdk/react` compatible: `@ai-sdk/react`
   depends on an exact `ai` version — check `bun.lock` after install).
2. `cd frontend && bun install`, then `bun install --frozen-lockfile` must pass.
3. Run the client suite: `cd frontend/apps/web-next && bun run check && bun run test src/lib/chat`.
   A changed projection (new or renamed part fields, different
   `state`/metadata handling, new terminal behaviour) shows up as a
   `contract.test.ts` diff against a fixture's `ui.message.parts` or
   `ui.status`. Read the SDK change, then update this document and the
   fixture's `ui` section by hand — never by copying the new output blindly.
   `transport.test.ts` failures mean the failure semantics changed; fix
   `transport.ts` so every case in [Failures](#what-the-client-treats-as-failure) still fails.
4. Run the backend suite (unchanged by an SDK bump, but it proves the
   fixtures still match the encoder):
   `cd backend && <export the env: block of .github/workflows/ci.yml> && .venv/bin/python -m pytest -q tests/unittests/conversations -p no:cacheprovider`.
5. If a part the backend emits is no longer accepted by the SDK, change the
   encoder, regenerate the fixtures' `events` with
   `UPDATE_STREAM_FIXTURES=1` in front of the pytest command (it rewrites
   `events` in place and keeps the truncated fixture's cut point), update
   the `ui` sections, rerun both suites and update this document.

Changing the contract from the backend side follows the same path from
step 4: encoder → `UPDATE_STREAM_FIXTURES=1` → `ui` sections and
`types.ts`/`transport.ts` (`DATA_PART_TYPES` for a new `data-*` part) →
both suites → this document.
