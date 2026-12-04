import { citationMarker } from "@eneo/eneo-js/chat/citation-markers";
import { describe, expect, it } from "vitest";
import { loadFixtures } from "./contract-fixtures";
import { displayMessage, mapSessionMessages } from "./map-session";
import type { Schema } from "@/lib/api/models";
import type { EneoUIMessage } from "./types";

type PersistedMessage = Schema<"Message">;

const baseMessage: PersistedMessage = {
  id: "m1",
  question: "What is Eneo?",
  answer: "An AI platform.",
  references: [],
  files: [],
  generated_files: [],
  tools: { assistants: [] }
};

describe("mapSessionMessages", () => {
  it("maps a question/answer pair to user + assistant messages", () => {
    const messages = mapSessionMessages([baseMessage]);

    expect(messages).toHaveLength(2);
    expect(messages[0]).toMatchObject({
      id: "m1-q",
      role: "user",
      parts: [{ type: "text", text: "What is Eneo?" }]
    });
    expect(messages[1]).toMatchObject({ id: "m1", role: "assistant" });
    expect(messages[1]!.parts.at(-1)).toEqual({ type: "text", text: "An AI platform." });
  });

  it("restores each answer's stored rating, and none where it was not rated", () => {
    const messages = mapSessionMessages([
      { ...baseMessage, id: "m1", feedback: { value: -1, text: "Fel paragraf" } },
      { ...baseMessage, id: "m2", feedback: null },
      { ...baseMessage, id: "m3" }
    ]);

    const answers = messages.filter((message) => message.role === "assistant");
    expect(answers.map((message) => message.metadata?.feedback)).toEqual([-1, null, null]);
    // Ratings belong to answers; the user's messages carry none.
    expect(messages[0]!.metadata).not.toHaveProperty("feedback");
  });

  it("maps references to source-document parts before the answer text", () => {
    const messages = mapSessionMessages([
      {
        ...baseMessage,
        references: [
          {
            id: "blob-1",
            metadata: { title: "Doc title", embedding_model_id: "e", size: 1 }
          } as PersistedMessage["references"][number]
        ]
      }
    ]);

    const parts = messages[1]!.parts;
    expect(parts[0]).toMatchObject({
      type: "source-document",
      sourceId: "blob-1",
      title: "Doc title"
    });
  });

  it("maps persisted tool calls to dynamic-tool parts with error states", () => {
    const messages = mapSessionMessages([
      {
        ...baseMessage,
        tool_calls: [
          {
            server_name: "files",
            tool_name: "read_file",
            tool_call_id: "call-1",
            arguments: { path: "a.txt" },
            result_status: "succeeded"
          },
          {
            server_name: "files",
            tool_name: "write_file",
            tool_call_id: "call-2",
            result_status: "failed"
          },
          {
            server_name: "Image Inc",
            tool_name: "draw",
            title: "Draw an image",
            purpose: "image_generation",
            tool_call_id: "call-3",
            result_status: "succeeded"
          }
        ]
      }
    ]);

    const parts = messages[1]!.parts;
    expect(parts[0]).toMatchObject({
      type: "dynamic-tool",
      toolName: "read_file",
      toolCallId: "call-1",
      providerMetadata: { eneo: { server_name: "files" } },
      state: "output-available"
    });
    expect(parts[1]).toMatchObject({
      type: "dynamic-tool",
      toolCallId: "call-2",
      state: "output-error",
      errorText: "failed"
    });
    expect(parts[2]).toMatchObject({
      type: "dynamic-tool",
      providerMetadata: {
        eneo: { server_name: "Image Inc", title: "Draw an image", purpose: "image_generation" }
      }
    });
  });

  it("gives a persisted call the same eneo metadata as the streamed one", () => {
    const fixture = loadFixtures().find((candidate) => candidate.name === "generated-document")!;
    const output = fixture.events.find((event) => event.type === "tool-output-available")!;
    const streamed = (output.providerMetadata as { eneo: Record<string, unknown> }).eneo;

    const messages = mapSessionMessages([
      {
        ...baseMessage,
        tool_calls: [
          {
            server_name: "documents",
            tool_name: "create_document",
            title: "Create a document",
            arguments: { title: "Plan" },
            tool_call_id: "call-doc",
            result_status: "succeeded",
            is_internal: true,
            is_bundled: true,
            app_view: streamed.app_view as Record<string, unknown>,
            generated_file_ids: ["bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"]
          }
        ]
      }
    ]);

    expect(messages[1]!.parts[0]).toMatchObject({
      type: "dynamic-tool",
      providerMetadata: {
        eneo: { ...streamed, generated_file_ids: ["bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"] }
      }
    });
  });

  it("fills the tool metadata a row predating it lacks with null", () => {
    const messages = mapSessionMessages([
      { ...baseMessage, tool_calls: [{ server_name: "files", tool_name: "read_file" }] }
    ]);

    expect(messages[1]!.parts[0]).toMatchObject({
      providerMetadata: {
        eneo: {
          is_internal: null,
          is_bundled: null,
          app_view: null,
          approved: null,
          result_status: null,
          generated_file_ids: null
        }
      }
    });
  });

  it("carries attachments, generated files and tokens in metadata", () => {
    const file = { id: "f1", name: "a.pdf", mimetype: "application/pdf", size: 5 };
    const messages = mapSessionMessages([
      {
        ...baseMessage,
        files: [file as PersistedMessage["files"][number]],
        generated_files: [file as PersistedMessage["files"][number]],
        num_tokens_question: 12,
        num_tokens_answer: 34
      }
    ]);

    expect(messages[0]!.metadata?.files?.[0]?.name).toBe("a.pdf");
    expect(messages[1]!.metadata?.generatedFiles?.[0]?.name).toBe("a.pdf");
    expect(messages[1]!.metadata?.tokens).toEqual({ prompt: 12, completion: 34 });
  });

  it("carries persisted MCP resource references in assistant metadata", () => {
    const mcpReference = {
      id: "abcd1234-0000-0000-0000-000000000000",
      uri: "mcp://files/a.md",
      mime_type: "text/markdown",
      content: "snippet",
      meta: { title: "A file" },
      tool_call_id: "call-1",
      mcp_tool_name: "files__read_file"
    } as NonNullable<PersistedMessage["mcp_tool_references"]>[number];

    const messages = mapSessionMessages([
      {
        ...baseMessage,
        mcp_tool_references: [mcpReference]
      }
    ]);

    expect(messages[1]!.metadata?.mcpToolReferences).toEqual([mcpReference]);
  });

  it("is lenient about missing ids and unknown data", () => {
    const messages = mapSessionMessages([
      { ...baseMessage, id: null, references: [{} as never] },
      { ...baseMessage, id: undefined as never }
    ]);

    expect(messages).toHaveLength(4);
    expect(messages[0]!.id).toBe("history-0-q");
    // The empty reference is skipped, not thrown on.
    expect(messages[1]!.parts).toHaveLength(1);
  });
});

it("keeps a Markdown span and repeated citations together in the negotiated v3 stream", () => {
  const id = "33333333-3333-3333-3333-333333333333";
  const displayed = displayMessage({
    id: "message",
    role: "assistant",
    parts: [
      {
        type: "data-session",
        data: {
          session_id: "s",
          answer_format: "parts-v1",
          files: [],
          web_search_references: [],
          completion_model: null
        }
      },
      { type: "text", text: "**A" },
      { type: "data-citation", data: { source_id: id, source: { id, kind: "knowledge" } } },
      { type: "source-document", sourceId: id, title: "Policy", mediaType: "text/plain" },
      { type: "text", text: "B**" },
      { type: "data-citation", data: { source_id: id } }
    ]
  });
  expect(displayed.parts.filter((part) => part.type === "text")).toEqual([
    { type: "text", text: "**A" + citationMarker(id) + "B**" + citationMarker(id) }
  ]);
});

it("keeps the explanation before an approval and its follow-up after the card", () => {
  const parts: EneoUIMessage["parts"] = [
    {
      type: "data-session",
      data: {
        session_id: "s",
        answer_format: "parts-v1",
        files: [],
        web_search_references: [],
        completion_model: null
      }
    },
    { type: "text", text: "Jag behöver ditt godkännande." },
    { type: "data-tool-approval", data: { approval_id: "a", status: "pending", tools: [] } },
    { type: "text", text: "Klart." }
  ];
  expect(displayMessage({ id: "m", role: "assistant", parts }).parts).toEqual(parts);
});
